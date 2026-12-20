"""Unit tests for the independent review controller (.claude/hooks/architecture_review.py)."""

from __future__ import annotations

import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / ".claude" / "hooks" / "architecture_review.py"
_spec = importlib.util.spec_from_file_location("architecture_review", _SCRIPT)
ar = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
sys.modules[_spec.name] = ar  # dataclasses resolve annotations through sys.modules
_spec.loader.exec_module(ar)

GOOD_REVIEW = {
    "verdict": "CONTINUE",
    "confidence": 0.8,
    "finding": "Retirement is shown; adoption of the ready successor is not.",
    "observed_facts": ["diff touches rolling view owner"],
    "inferences": ["frame retires before successor adoption"],
    "hypotheses": ["successor survives stop unadopted"],
    "missing_evidence": ["device trace across restart"],
    "next_task": "Stop while the ready successor exists and trace roles through restart.",
    "constraints": ["Do not change publication/adoption semantics."],
    "human_gate_reason": None,
}


def _response(text: str) -> dict:
    return {
        "status": "completed",
        "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}],
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout


class TempRepo:
    def __enter__(self) -> Path:
        self._tmp = tempfile.TemporaryDirectory()
        repo = Path(self._tmp.name)
        _git(repo, "init", "-q")
        _git(repo, "config", "user.email", "t@example.com")
        _git(repo, "config", "user.name", "t")
        (repo / "a.txt").write_text("one\n")
        (repo / ".ai").mkdir()
        (repo / ".ai" / "invariants.md").write_text("- invariant X\n")
        (repo / ".ai" / "reviewer-contract.md").write_text("contract\n")
        (repo / ".ai" / "state.json").write_text(json.dumps({"task": "T", "acceptance_criteria": ["C1"]}))
        _git(repo, "add", ".")
        _git(repo, "commit", "-qm", "base")
        return repo

    def __exit__(self, *exc) -> None:
        self._tmp.cleanup()


class ValidateReviewTest(unittest.TestCase):
    def test_accepts_good_review(self) -> None:
        self.assertEqual("CONTINUE", ar.validate_review(copy.deepcopy(GOOD_REVIEW))["verdict"])

    def test_rejects_unknown_verdict(self) -> None:
        bad = dict(GOOD_REVIEW, verdict="MAYBE")
        with self.assertRaises(ar.ReviewError):
            ar.validate_review(bad)

    def test_rejects_extra_and_missing_fields(self) -> None:
        with self.assertRaises(ar.ReviewError):
            ar.validate_review(dict(GOOD_REVIEW, extra=1))
        missing = dict(GOOD_REVIEW)
        del missing["hypotheses"]
        with self.assertRaises(ar.ReviewError):
            ar.validate_review(missing)

    def test_confidence_bounds(self) -> None:
        for conf in (-0.1, 1.5, True, "0.5"):
            with self.subTest(conf=conf), self.assertRaises(ar.ReviewError):
                ar.validate_review(dict(GOOD_REVIEW, confidence=conf))

    def test_continue_requires_next_task(self) -> None:
        with self.assertRaises(ar.ReviewError):
            ar.validate_review(dict(GOOD_REVIEW, next_task="  "))

    def test_gate_reason_matches_verdict(self) -> None:
        with self.assertRaises(ar.ReviewError):
            ar.validate_review(dict(GOOD_REVIEW, verdict="HUMAN_GATE", human_gate_reason=None))
        with self.assertRaises(ar.ReviewError):
            ar.validate_review(dict(GOOD_REVIEW, human_gate_reason="x"))
        ar.validate_review(dict(GOOD_REVIEW, verdict="HUMAN_GATE", human_gate_reason="RAM1 increase"))

    def test_schema_is_strict_compatible(self) -> None:
        schema = ar.REVIEW_SCHEMA
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(set(schema["properties"]), set(schema["required"]))


class RequestReviewTest(unittest.TestCase):
    def _call(self, transport, api_key="k"):
        return ar.request_review("pkg", "contract", api_key=api_key, model="m", timeout_s=1, transport=transport)

    def test_valid_first_attempt(self) -> None:
        sent = []

        def transport(body, key, timeout):
            sent.append(body)
            return _response(json.dumps(GOOD_REVIEW))

        out = self._call(transport)
        self.assertEqual(("reviewer", 1, "CONTINUE"), (out.source, out.attempts, out.review["verdict"]))
        fmt = sent[0]["text"]["format"]
        self.assertEqual(("json_schema", True), (fmt["type"], fmt["strict"]))
        self.assertEqual("contract", sent[0]["input"][0]["content"])

    def test_retries_invalid_then_succeeds(self) -> None:
        replies = iter([_response("not json"), _response(json.dumps(dict(GOOD_REVIEW, verdict="X"))),
                        _response(json.dumps(GOOD_REVIEW))])
        out = self._call(lambda *a: next(replies))
        self.assertEqual(("reviewer", 3), (out.source, out.attempts))
        self.assertEqual(2, len(out.errors))

    def test_persistent_failure_is_human_gate_never_pass(self) -> None:
        def transport(*a):
            raise ar.ReviewError("transport error: down")

        out = self._call(transport)
        self.assertEqual(("controller", "HUMAN_GATE"), (out.source, out.review["verdict"]))
        self.assertEqual(ar.MAX_REVIEW_ATTEMPTS, len(out.errors))
        ar.validate_review(out.review)

    def test_auth_failure_is_not_retried(self) -> None:
        calls = []

        def transport(*a):
            calls.append(1)
            raise ar.ReviewError("HTTP 401 invalid_api_key", retryable=False)

        out = self._call(transport)
        self.assertEqual((1, 1, "HUMAN_GATE"), (len(calls), out.attempts, out.review["verdict"]))

    def test_http_error_classification(self) -> None:
        import io
        import urllib.error
        from unittest import mock

        cases = [
            (401, "invalid_api_key", False),
            (429, "credit_balance_exhausted", False),
            (429, "insufficient_quota", False),
            (429, "rate_limit_exceeded", True),
            (503, "server_error", True),
        ]
        for status, code, retryable in cases:
            body = json.dumps({"error": {"code": code, "message": "m"}}).encode()
            exc = urllib.error.HTTPError("u", status, "x", {}, io.BytesIO(body))
            with self.subTest(code=code), mock.patch.object(ar.urllib.request, "urlopen", side_effect=exc):
                with self.assertRaises(ar.ReviewError) as ctx:
                    ar.http_transport({}, "k", 1)
                self.assertEqual(retryable, ctx.exception.retryable)
                self.assertIn(code, str(ctx.exception))

    def test_missing_key_makes_no_call(self) -> None:
        def transport(*a):
            raise AssertionError("must not call without a key")

        out = self._call(transport, api_key=None)
        self.assertEqual(("controller", 0, "HUMAN_GATE"), (out.source, out.attempts, out.review["verdict"]))

    def test_refusal_and_incomplete_are_errors(self) -> None:
        refusal = {"output": [{"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}]}
        incomplete = {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}
        replies = iter([refusal, incomplete, refusal])
        out = self._call(lambda *a: next(replies))
        self.assertEqual("controller", out.source)
        self.assertIn("refused", out.errors[0])
        self.assertIn("incomplete", out.errors[1])


class SelectDiffTest(unittest.TestCase):
    def test_small_diff_passes_through(self) -> None:
        self.assertEqual(("d", False), ar.select_diff("d"))

    def test_large_diff_states_omissions(self) -> None:
        diff = "".join(f"diff --git a/f{i} b/f{i}\n" + "+x\n" * 2000 for i in range(5))
        out, cut = ar.select_diff(diff, budget=10_000, per_file=3_000)
        self.assertTrue(cut)
        self.assertLessEqual(len(out), 10_500)
        self.assertIn("[OMITTED: full diff is", out)
        self.assertIn("[OMITTED: rest of f0", out)
        self.assertIn("no hunks shown for:", out)


class EvidenceAndPersistenceTest(unittest.TestCase):
    def test_collects_committed_and_uncommitted_changes_since_base(self) -> None:
        with TempRepo() as repo:
            base = _git(repo, "rev-parse", "HEAD").strip()
            (repo / "a.txt").write_text("two\n")
            _git(repo, "commit", "-qam", "change")
            (repo / "b.txt").write_text("new\n")
            (repo / "a.txt").write_text("three\n")
            paths = ar.AiPaths(repo)
            (repo / ".ai" / "latest-test-summary.txt").write_text("Native: 10/10\n")

            ev = ar.collect_evidence(paths, "fixed it", base=base)
            pkg = ar.render_package(ev)

            self.assertEqual(base, ev.start_sha)
            self.assertNotEqual(ev.start_sha, ev.current_sha)
            self.assertEqual(["a.txt"], ev.changed_files)
            self.assertIn("b.txt", ev.untracked_files)
            self.assertIn("-one", ev.diff)
            self.assertIn("+three", ev.diff)
            for heading in ("OBJECTIVE", "STARTING GIT SHA", "CURRENT GIT SHA", "GIT STATUS",
                            "RELEVANT DIFF", "TEST RESULTS", "PROJECT INVARIANTS", "PREVIOUS REVIEWER DIRECTIVE"):
                self.assertIn(f"## {heading}", pkg)
            self.assertIn("- C1", pkg)
            self.assertIn("Native: 10/10", pkg)
            self.assertIn("invariant X", pkg)

    def test_persist_numbers_iterations_and_feeds_prior_directive(self) -> None:
        with TempRepo() as repo:
            paths = ar.AiPaths(repo)
            outcome = ar.ReviewOutcome(copy.deepcopy(GOOD_REVIEW), "reviewer", 1, [], None, "m")
            ev1 = ar.collect_evidence(paths, "claim 1")
            p1 = ar.persist_review(paths, ev1, ar.render_package(ev1), outcome, mode="dry-run")
            ev2 = ar.collect_evidence(paths, "claim 2")
            p2 = ar.persist_review(paths, ev2, ar.render_package(ev2), outcome, mode="dry-run")

            self.assertEqual(["0001.json", "0002.json"], [p1.name, p2.name])
            record = json.loads(p1.read_text())
            self.assertEqual(("CONTINUE", "reviewer", "claim 1"),
                             (record["result"], record["reviewer"]["source"], record["claude_claim"]))
            self.assertIn("INDEPENDENT REVIEW — ITERATION 1", ev2.prior_directive)
            # Only .ai/reviews/ was written; tracked tree untouched.
            self.assertEqual("?? .ai/reviews/", _git(repo, "status", "--porcelain").strip())

    def test_main_dry_run_without_key_persists_human_gate(self) -> None:
        import os
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest import mock

        with TempRepo() as repo, mock.patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            buf = StringIO()
            with redirect_stdout(buf):
                rc = ar.main(["--dry-run", "--repo", str(repo), "--claim", "done"])
            self.assertEqual(0, rc)
            record = json.loads((repo / ".ai" / "reviews" / "0001.json").read_text())
            self.assertEqual(("HUMAN_GATE", "controller"), (record["result"], record["reviewer"]["source"]))
            self.assertIn("Reviewer unavailable", buf.getvalue())


class DirectiveTest(unittest.TestCase):
    def test_continue_directive_shape(self) -> None:
        text = ar.format_directive(4, GOOD_REVIEW)
        self.assertTrue(text.startswith("INDEPENDENT REVIEW — ITERATION 4"))
        self.assertIn("Verdict: CONTINUE", text)
        self.assertIn("Next task:", text)
        self.assertIn("- Do not change publication/adoption semantics.", text)
        self.assertIn("Return with evidence", text)


if __name__ == "__main__":
    unittest.main()
