#!/usr/bin/env python3
"""Independent architecture review of Claude Code's work by an OpenAI model.

Phase 1 (dry-run): collect a bounded evidence package from the repository and
`.ai/`, ask the reviewer for a structured verdict, validate it locally and
persist it under `.ai/reviews/NNNN.json`. Nothing is sent back to Claude.

Read-only except for `.ai/reviews/`. Never runs mutating git commands.
Standard library only, so it runs from any python3 on the host.

    python3 .claude/hooks/architecture_review.py --dry-run [--claim TEXT]
    python3 .claude/hooks/architecture_review.py --print-evidence

Environment:
    OPENAI_API_KEY      required for a review; never written anywhere
    AI_REVIEW_MODEL     reviewer model (default DEFAULT_MODEL)
    AI_REVIEW_TIMEOUT_S per-request timeout (default 180)
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

DEFAULT_MODEL = "gpt-6-astra"
OPENAI_RESPONSES_URL = "https://api.openai.com/v1/responses"
MAX_REVIEW_ATTEMPTS = 3  # transport or schema failures; never more

# Evidence budget, in characters. The package says explicitly whenever a bound cuts.
DIFF_BUDGET = 40_000
PER_FILE_HUNK_BUDGET = 4_000
TEXT_FILE_BUDGET = 8_000
CLAIM_BUDGET = 8_000
STATUS_BUDGET = 4_000

VERDICTS = ("PASS", "CONTINUE", "HUMAN_GATE")

REVIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": list(VERDICTS)},
        "confidence": {"type": "number"},
        "finding": {"type": "string"},
        "observed_facts": {"type": "array", "items": {"type": "string"}},
        "inferences": {"type": "array", "items": {"type": "string"}},
        "hypotheses": {"type": "array", "items": {"type": "string"}},
        "missing_evidence": {"type": "array", "items": {"type": "string"}},
        "next_task": {"type": "string"},
        "constraints": {"type": "array", "items": {"type": "string"}},
        "human_gate_reason": {"type": ["string", "null"]},
    },
    "required": [
        "verdict",
        "confidence",
        "finding",
        "observed_facts",
        "inferences",
        "hypotheses",
        "missing_evidence",
        "next_task",
        "constraints",
        "human_gate_reason",
    ],
    "additionalProperties": False,
}

_STRING_LIST_FIELDS = ("observed_facts", "inferences", "hypotheses", "missing_evidence", "constraints")


class ReviewError(Exception):
    """The reviewer could not produce a valid review."""

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


# HTTP statuses worth another attempt; anything else (bad key, bad request) is final.
_RETRYABLE_HTTP = {408, 409, 429, 500, 502, 503, 504}
# 429 codes that mean the account cannot pay, not that it is rate limited.
_FINAL_ERROR_CODES = {"insufficient_quota", "credit_balance_exhausted"}


# --------------------------------------------------------------------------- paths


@dataclass(frozen=True)
class AiPaths:
    repo: Path

    @property
    def ai(self) -> Path:
        return self.repo / ".ai"

    @property
    def reviews(self) -> Path:
        return self.ai / "reviews"

    @property
    def invariants(self) -> Path:
        return self.ai / "invariants.md"

    @property
    def contract(self) -> Path:
        return self.ai / "reviewer-contract.md"

    @property
    def state(self) -> Path:
        return self.ai / "state.json"

    @property
    def test_summary(self) -> Path:
        return self.ai / "latest-test-summary.txt"

    @property
    def device_evidence(self) -> Path:
        return self.ai / "latest-device-evidence.txt"


# --------------------------------------------------------------------------- evidence


def _git(repo: Path, *args: str) -> str:
    # --no-optional-locks keeps even `git status` from touching the index.
    proc = subprocess.run(
        ["git", "--no-optional-locks", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def _bounded(text: str, budget: int, label: str) -> tuple[str, bool]:
    if len(text) <= budget:
        return text, False
    note = f"\n[OMITTED: {label} truncated to {budget} of {len(text)} characters]\n"
    return text[:budget] + note, True


def _read_optional(path: Path, budget: int) -> tuple[str | None, bool]:
    if not path.is_file():
        return None, False
    return _bounded(path.read_text(errors="replace"), budget, path.name)


def _split_diff_by_file(diff: str) -> list[tuple[str, str]]:
    parts: list[tuple[str, str]] = []
    for chunk in re.split(r"(?m)^(?=diff --git )", diff):
        if not chunk.strip():
            continue
        m = re.match(r"diff --git a/(\S+) b/(\S+)", chunk)
        parts.append((m.group(2) if m else "?", chunk))
    return parts


def select_diff(diff: str, budget: int = DIFF_BUDGET, per_file: int = PER_FILE_HUNK_BUDGET) -> tuple[str, bool]:
    """Full diff when it fits; otherwise per-file leading hunks, with omissions stated."""
    if len(diff) <= budget:
        return diff, False
    out: list[str] = [
        f"[OMITTED: full diff is {len(diff)} characters, over the {budget}-character review budget. "
        f"Showing at most {per_file} leading characters per file; see DIFF STAT for the full file list.]\n"
    ]
    used = len(out[0])
    omitted_files: list[str] = []
    for name, chunk in _split_diff_by_file(diff):
        piece = chunk
        if len(piece) > per_file:
            piece = piece[:per_file] + f"\n[OMITTED: rest of {name}, {len(chunk) - per_file} characters]\n"
        if used + len(piece) > budget:
            omitted_files.append(name)
            continue
        out.append(piece)
        used += len(piece)
    if omitted_files:
        out.append("[OMITTED: no hunks shown for: " + ", ".join(omitted_files) + "]\n")
    return "".join(out), True


@dataclass
class Evidence:
    objective: str
    iteration: int
    start_sha: str
    current_sha: str
    claim: str
    git_status: str
    diff_stat: str
    changed_files: list[str]
    untracked_files: list[str]
    diff: str
    last_commit: str
    test_summary: str | None
    device_evidence: str | None
    state: dict[str, Any]
    invariants: str
    prior_directive: str | None
    truncations: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        return {
            "changed_files": self.changed_files,
            "untracked_files": self.untracked_files,
            "diff_chars": len(self.diff),
            "has_test_summary": self.test_summary is not None,
            "has_device_evidence": self.device_evidence is not None,
            "truncations": self.truncations,
        }


def _load_state(paths: AiPaths) -> dict[str, Any]:
    if not paths.state.is_file():
        return {}
    try:
        return json.loads(paths.state.read_text())
    except json.JSONDecodeError as exc:
        return {"_error": f"state.json is not valid JSON: {exc}"}


def list_reviews(paths: AiPaths) -> list[Path]:
    if not paths.reviews.is_dir():
        return []
    return sorted(p for p in paths.reviews.glob("[0-9][0-9][0-9][0-9].json"))


def _prior_directive(paths: AiPaths) -> str | None:
    reviews = list_reviews(paths)
    if not reviews:
        return None
    try:
        record = json.loads(reviews[-1].read_text())
    except (OSError, json.JSONDecodeError):
        return None
    review = record.get("review") or {}
    if not review:
        return None
    return format_directive(record.get("iteration", 0), review)


def collect_evidence(paths: AiPaths, claim: str, base: str | None = None) -> Evidence:
    repo = paths.repo
    state = _load_state(paths)
    current_sha = _git(repo, "rev-parse", "HEAD").strip()
    start_ref = base or state.get("last_good_commit") or "HEAD"
    start_sha = _git(repo, "rev-parse", start_ref).strip()

    truncations: list[str] = []

    status, cut = _bounded(_git(repo, "status", "--short", "--branch"), STATUS_BUDGET, "git status")
    if cut:
        truncations.append("git status")
    # Diff of the working tree against the start commit: covers commits made
    # during the task as well as uncommitted edits.
    raw_diff = _git(repo, "diff", start_sha)
    diff, cut = select_diff(raw_diff)
    if cut:
        truncations.append("diff")
    claim_text, cut = _bounded(claim.strip() or "(no claim supplied)", CLAIM_BUDGET, "claim")
    if cut:
        truncations.append("claim")
    tests, cut = _read_optional(paths.test_summary, TEXT_FILE_BUDGET)
    if cut:
        truncations.append("test summary")
    device, cut = _read_optional(paths.device_evidence, TEXT_FILE_BUDGET)
    if cut:
        truncations.append("device evidence")

    untracked = [
        line[3:]
        for line in _git(repo, "status", "--porcelain", "--untracked-files=all").splitlines()
        if line.startswith("?? ")
    ]
    invariants = paths.invariants.read_text() if paths.invariants.is_file() else "(no .ai/invariants.md)"

    return Evidence(
        objective=state.get("task") or "(no task recorded in .ai/state.json)",
        iteration=next_iteration(paths),
        start_sha=start_sha,
        current_sha=current_sha,
        claim=claim_text,
        git_status=status,
        diff_stat=_git(repo, "diff", "--stat=200", start_sha),
        changed_files=_git(repo, "diff", "--name-only", start_sha).split(),
        untracked_files=untracked,
        diff=diff,
        last_commit=_git(repo, "log", "-1", "--oneline").strip(),
        test_summary=tests,
        device_evidence=device,
        state=state,
        invariants=invariants,
        prior_directive=_prior_directive(paths),
        truncations=truncations,
    )


def render_package(ev: Evidence) -> str:
    def section(title: str, body: str | None) -> str:
        return f"## {title}\n\n{body if body not in (None, '') else '(none)'}\n"

    criteria = ev.state.get("acceptance_criteria") or []
    objective = ev.objective + (
        "\n\nAcceptance criteria:\n" + "\n".join(f"- {c}" for c in criteria) if criteria else ""
    )
    state_view = {k: v for k, v in ev.state.items() if k not in ("task", "acceptance_criteria")}
    untracked = "\n".join(ev.untracked_files) if ev.untracked_files else None
    parts = [
        "# EVIDENCE PACKAGE",
        section("OBJECTIVE", objective),
        section("CURRENT ITERATION", str(ev.iteration)),
        section("STARTING GIT SHA", ev.start_sha),
        section("CURRENT GIT SHA", f"{ev.current_sha}\nlast commit: {ev.last_commit}"),
        section("CLAUDE'S FINAL CLAIM / SUMMARY (a claim, not evidence)", ev.claim),
        section("GIT STATUS", f"```\n{ev.git_status}```"),
        section(
            "NOTE ON PRE-EXISTING CHANGES",
            "Uncommitted or untracked changes may predate the task; do not assume every "
            "modification belongs to it.",
        ),
        section("GIT DIFF --STAT (start sha -> working tree)", f"```\n{ev.diff_stat}```" if ev.diff_stat else None),
        section("UNTRACKED FILES (content not shown)", untracked),
        section("RELEVANT DIFF", f"```diff\n{ev.diff}\n```" if ev.diff else None),
        section("TEST RESULTS (.ai/latest-test-summary.txt)", ev.test_summary),
        section("DEVICE / HARDWARE EVIDENCE (.ai/latest-device-evidence.txt)", ev.device_evidence),
        section("CURRENT INVESTIGATION STATE (.ai/state.json)", json.dumps(state_view, indent=2)),
        section("PROJECT INVARIANTS (.ai/invariants.md)", ev.invariants),
        section("PREVIOUS REVIEWER DIRECTIVE", ev.prior_directive),
    ]
    if ev.truncations:
        parts.append(section("OMISSIONS", "Bounded for size: " + ", ".join(ev.truncations)))
    return "\n".join(parts)


# --------------------------------------------------------------------------- review


def validate_review(obj: Any) -> dict[str, Any]:
    """Local schema and semantic validation; raises ReviewError on any defect."""
    if not isinstance(obj, dict):
        raise ReviewError("review is not a JSON object")
    required = set(REVIEW_SCHEMA["required"])
    missing = required - obj.keys()
    extra = obj.keys() - required
    if missing:
        raise ReviewError(f"review missing fields: {sorted(missing)}")
    if extra:
        raise ReviewError(f"review has unexpected fields: {sorted(extra)}")
    if obj["verdict"] not in VERDICTS:
        raise ReviewError(f"invalid verdict {obj['verdict']!r}")
    conf = obj["confidence"]
    if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not 0.0 <= conf <= 1.0:
        raise ReviewError(f"confidence must be a number in [0, 1], got {conf!r}")
    for key in ("finding", "next_task"):
        if not isinstance(obj[key], str):
            raise ReviewError(f"{key} must be a string")
    for key in _STRING_LIST_FIELDS:
        if not isinstance(obj[key], list) or not all(isinstance(x, str) for x in obj[key]):
            raise ReviewError(f"{key} must be a list of strings")
    gate = obj["human_gate_reason"]
    if gate is not None and not isinstance(gate, str):
        raise ReviewError("human_gate_reason must be a string or null")
    if not obj["finding"].strip():
        raise ReviewError("finding is empty")
    if obj["verdict"] == "CONTINUE" and not obj["next_task"].strip():
        raise ReviewError("CONTINUE requires a non-empty next_task")
    if obj["verdict"] == "HUMAN_GATE" and not (gate or "").strip():
        raise ReviewError("HUMAN_GATE requires human_gate_reason")
    if obj["verdict"] != "HUMAN_GATE" and gate is not None:
        raise ReviewError("human_gate_reason must be null unless verdict is HUMAN_GATE")
    return obj


Transport = Callable[[dict[str, Any], str, float], dict[str, Any]]


def http_transport(body: dict[str, Any], api_key: str, timeout_s: float) -> dict[str, Any]:
    req = urllib.request.Request(
        OPENAI_RESPONSES_URL,
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode(errors="replace")
        code = None
        try:
            err = json.loads(raw)["error"]
            code = err.get("code") or err.get("type")
            detail = f"{code}: {err.get('message', '')}"
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
            detail = raw
        retryable = exc.code in _RETRYABLE_HTTP and code not in _FINAL_ERROR_CODES
        raise ReviewError(f"HTTP {exc.code} {detail[:300]}", retryable=retryable) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ReviewError(f"transport error: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ReviewError(f"response body is not JSON: {exc}") from exc


def _extract_output_text(response: dict[str, Any]) -> str:
    if response.get("status") == "incomplete":
        raise ReviewError(f"response incomplete: {response.get('incomplete_details')}")
    for item in response.get("output") or []:
        if item.get("type") != "message":
            continue
        for part in item.get("content") or []:
            if part.get("type") == "refusal":
                raise ReviewError(f"reviewer refused: {part.get('refusal')}")
            if part.get("type") == "output_text":
                return part.get("text", "")
    if isinstance(response.get("output_text"), str):
        return response["output_text"]
    raise ReviewError("no output_text in response")


@dataclass
class ReviewOutcome:
    review: dict[str, Any]
    source: str  # "reviewer" or "controller" (reviewer unavailable; never a fabricated review)
    attempts: int
    errors: list[str]
    usage: dict[str, Any] | None
    model: str


def request_review(
    package: str,
    contract: str,
    *,
    api_key: str | None,
    model: str,
    timeout_s: float,
    transport: Transport = http_transport,
) -> ReviewOutcome:
    errors: list[str] = []
    if not api_key:
        errors.append("OPENAI_API_KEY is not set")
        return ReviewOutcome(_unavailable_review(errors), "controller", 0, errors, None, model)
    body = {
        "model": model,
        "input": [
            {"role": "system", "content": contract},
            {"role": "user", "content": package},
        ],
        "text": {
            "format": {
                "type": "json_schema",
                "name": "architecture_review",
                "schema": REVIEW_SCHEMA,
                "strict": True,
            }
        },
        "store": False,
    }
    for attempt in range(1, MAX_REVIEW_ATTEMPTS + 1):
        try:
            response = transport(body, api_key, timeout_s)
            text = _extract_output_text(response)
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ReviewError(f"output is not JSON: {exc}") from exc
            review = validate_review(parsed)
            return ReviewOutcome(review, "reviewer", attempt, errors, response.get("usage"), model)
        except ReviewError as exc:
            errors.append(f"attempt {attempt}: {exc}")
            if not exc.retryable:
                break
    return ReviewOutcome(_unavailable_review(errors), "controller", len(errors), errors, None, model)


def _unavailable_review(errors: list[str]) -> dict[str, Any]:
    """Controller-authored gate when no valid review exists. Marked source=controller."""
    return {
        "verdict": "HUMAN_GATE",
        "confidence": 0.0,
        "finding": "Reviewer unavailable. Human review required.",
        "observed_facts": [],
        "inferences": [],
        "hypotheses": [],
        "missing_evidence": ["An independent review: " + "; ".join(errors)],
        "next_task": "",
        "constraints": [],
        "human_gate_reason": "No valid independent review was obtained; a human must review the evidence.",
    }


# --------------------------------------------------------------------------- persistence


def next_iteration(paths: AiPaths) -> int:
    reviews = list_reviews(paths)
    return int(reviews[-1].stem) + 1 if reviews else 1


def persist_review(paths: AiPaths, ev: Evidence, package: str, outcome: ReviewOutcome, mode: str) -> Path:
    paths.reviews.mkdir(parents=True, exist_ok=True)
    record = {
        "iteration": ev.iteration,
        "timestamp": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "mode": mode,
        "start_sha": ev.start_sha,
        "end_sha": ev.current_sha,
        "claude_claim": ev.claim,
        "evidence_summary": {
            **ev.summary(),
            "package_chars": len(package),
            "package_sha256": hashlib.sha256(package.encode()).hexdigest(),
        },
        "reviewer": {
            "source": outcome.source,
            "model": outcome.model,
            "attempts": outcome.attempts,
            "errors": outcome.errors,
            "usage": outcome.usage,
        },
        "review": outcome.review,
        "result": outcome.review["verdict"],
    }
    path = paths.reviews / f"{ev.iteration:04d}.json"
    # Exclusive create: a concurrent run must not overwrite an iteration.
    with path.open("x") as fh:
        json.dump(record, fh, indent=2)
        fh.write("\n")
    return path


# --------------------------------------------------------------------------- directive


def format_directive(iteration: int, review: dict[str, Any]) -> str:
    def bullets(items: list[str]) -> str:
        return "\n".join(f"- {x}" for x in items) if items else "- (none)"

    lines = [
        f"INDEPENDENT REVIEW — ITERATION {iteration}",
        "",
        f"Verdict: {review['verdict']}",
        "",
        "Finding:",
        review["finding"],
        "",
        "Observed evidence:",
        bullets(review["observed_facts"]),
        "",
        "Missing evidence:",
        bullets(review["missing_evidence"]),
    ]
    if review["verdict"] == "HUMAN_GATE":
        lines += ["", "Human decision required:", review["human_gate_reason"] or ""]
    if review["next_task"]:
        lines += ["", "Next task:", review["next_task"]]
    lines += ["", "Constraints:", bullets(review["constraints"])]
    if review["verdict"] == "CONTINUE":
        lines += ["", "Return with evidence, not only an interpretation."]
    return "\n".join(lines)


# --------------------------------------------------------------------------- cli


def _repo_root(start: Path) -> Path:
    return Path(_git(start, "rev-parse", "--show-toplevel").strip())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="review and persist; no effect on Claude")
    mode.add_argument("--print-evidence", action="store_true", help="print the evidence package only")
    claim = parser.add_mutually_exclusive_group()
    claim.add_argument("--claim", default="", help="Claude's final claim / summary text")
    claim.add_argument("--claim-file", type=Path, help="read the claim from a file")
    parser.add_argument("--base", help="start commit for the diff (default: state.json last_good_commit, else HEAD)")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)

    paths = AiPaths(_repo_root(args.repo))
    claim_text = args.claim_file.read_text() if args.claim_file else args.claim
    ev = collect_evidence(paths, claim_text, base=args.base)
    package = render_package(ev)

    if args.print_evidence:
        print(package)
        return 0

    contract = paths.contract.read_text()
    outcome = request_review(
        package,
        contract,
        api_key=os.environ.get("OPENAI_API_KEY"),
        model=os.environ.get("AI_REVIEW_MODEL", DEFAULT_MODEL),
        timeout_s=float(os.environ.get("AI_REVIEW_TIMEOUT_S", "180")),
    )
    path = persist_review(paths, ev, package, outcome, mode="dry-run")
    print(f"review: {path.relative_to(paths.repo)}  source={outcome.source}  "
          f"attempts={outcome.attempts}  package_chars={len(package)}")
    for err in outcome.errors:
        print(f"reviewer error: {err}", file=sys.stderr)
    print()
    print(format_directive(ev.iteration, outcome.review))
    return 0


if __name__ == "__main__":
    sys.exit(main())
