# G2 execution packet — response-driven-hitl-acceptance (task 1.1)
> **2026-10-02 evidence-repair slice:** A record-retirement release-marker arming, device-time mixed-route ordering, bounded fresh-boot recognition, and the slot-scoped mixed content-report owner are implemented. Host mixed oracle **7/7** and full native **2,664/2,671 with 7 skipped** pass; strict OpenSpec validation passes. The capture firmware build is blocked by the existing RAM1 guard (`code 407,448`, `padding 18,536`, free locals `-26,560`), so upload/device evidence and any 6.3/S4.5 checkoff remain blocked.

Authority: [IMPLEMENTATION_READINESS.md §G2](../../../../docs/Authority/IMPLEMENTATION_READINESS.md) and its
[template](../../../../docs/Templates/EXECUTION_PACKET.md). This is the change-level packet: it pins the fields
every slice shares (dependency closure, observation vocabulary, budgets, oracles, baseline gates), audits each
required field for an authoritative owner, and carries one compact section per **remaining** slice. Slices that
already landed keep their own artifacts, which this packet links rather than restates:

| Landed slice | Its own packet/artifact |
|---|---|
| 2.1–2.2 bounded identity observations, latch rows | [S22-LATCH-EVIDENCE-PACKET.md](S22-LATCH-EVIDENCE-PACKET.md) |
| 2.3 command forwarding / protocol decode | [COMMAND-FORWARDING-EXECUTION.md](COMMAND-FORWARDING-EXECUTION.md) |
| 3.1 correlated gesture stages | [CORRELATED-ACTIONS-EXECUTION.md](CORRELATED-ACTIONS-EXECUTION.md) |
| 3.2 bounded cancellation | [CANCELLATION-EXECUTION.md](CANCELLATION-EXECUTION.md) |
| 3.3 sealed bundles, replay, observation-wait facade | [REPORT-BUNDLE-EXECUTION.md](REPORT-BUNDLE-EXECUTION.md) |

G0 discovery and the G2 design review live in [design.md](design.md); the whole-change dependency statement is
its first section. This packet adds no contract: where a field already has an owner it links to it, and the
audit below is the only place that judges ownership.

## Identity and scope

- **Packet/task IDs**: this change (`response-driven-hitl-acceptance`), slices 4.1–4.4, 5.1–5.3 and 6.1–6.4.
  Approved contract: this change's `specs/hitl-automation/spec.md`; design + G2 review in [design.md](design.md);
  runtime dependency [SHARED-CAPTURE-FINALIZATION.md](../2026-12-20-runtime-working-set-ownership/SHARED-CAPTURE-FINALIZATION.md).
- **Status**: specified (this packet) — no slice below is fixture-implemented, native-verified or device-verified
  by *this* document. Per-slice status is recorded in each slice's completion record.
- **Owner and production entry → deferred worker → commit/retirement**: the *HITL* side has no deferred worker;
  its production path is the real MIDI control surface (`slots.press_*` → `hitl.midi_io` pulses → the device's
  `MidiButtonProcessor`), and the firmware side of every identity it reads is owned by the runtime change's
  admission/bind/publish/retire chain (S4f.16–S4f.22). The packet's job is to keep the two apart: **no slice
  here may invent firmware behaviour**.
- **Primary files and existing harness**: `scripts/hitl_accepted_sequence.py`, `scripts/hitl_retention_handoff.py`,
  `scripts/hitl_accepted_sequence_probe.py`, `scripts/hitl/flows/*`, `scripts/hitl/actions/*`,
  `scripts/hitl/{managed_capture,reporting,run_metadata,library_observation,device_shutdown}.py`,
  `scripts/hitl/stimuli/*`, `scripts/hitl/layered_cli.py`; host suites `pio test -e native` plus the Python suites
  named per slice.
- **Preconditions present**: bounded read-only observations (2.1/2.2), one protocol decoder (2.3), the action
  layer with stages, cancellation and a sealed bundle (3.1–3.3), the oracle with phase-scoped links, the driver
  with slot-scoped receipts, registered stimuli with a discovery CLI.
- **External blockers**: device access (upload, `--boot-reset`, scratch-slot content) is *user-authorized per
  session*; the runtime change's firmware gates (S4f.17–S4f.22) are the dependency for any device acceptance.
- **Explicit non-goals**: no new firmware row, no new Manager/authority, no sleep-based pass, no
  reboot-to-clean, no quarantine, no automatic retry-until-pass, no re-grading of old bundles with guessed
  identities.
- **Commit boundary**: one slice per commit on the working branch (`feature/runtime-working-set-ownership`);
  each slice is independently buildable and its docs close with it.

## Observation vocabulary (fields and events, with their owners)

A predicate may read only these, and each has an owner; a slice that needs something else records the decision
in its own section rather than inventing a field.

| Vocabulary | Owner (authority) | Where it is decoded/read |
|---|---|---|
| `#CAP,<us>,DISP,<slot0>,<STATE>,…` (focus/arm/record display) | firmware `DebugSessionCapture` (display rows) | `hitl_accepted_sequence._slot_disp_state`, `_slot_disp_rows` |
| `Loop N: …` human rows (`Start Recording`, `Stop Recording`, `Queued/Reaffirmed playback switch`, `Switch gesture from slot M`, `Stop Overdub`) | `MidiButtonActions` / `MidiButtonManager` (directly printed) | driver + oracle regexes; `hitl.device_time.human_line_device_us` |
| `Button press: <desc> (<kind>)` | `MidiButtonManager` classification | recognition stage in `hitl.actions.correlation` |
| `RECA,<slot0>,<tick>` / `RECS,<kind>,<slot0>,…` / `RID,` | firmware record receipts (`CaptureLineTier` one-shots) | `hitl/serial/protocol.py`, oracle |
| `DIAG,reentry,{admit|bound|deny},…`, `DIAG,reentry_window_open,…`, `DIAG,canonical_release,…`, `DIAG,stop_state,…` | runtime S4f.16–S4f.22 owners (admission, binding, window, retirement) | oracle links L2–L4 + `overdub_interval_identity` |
| `DIAG,latch,<…>` (accepted-stop latch) | `Track::latchAcceptedStop` / `consumeAcceptedStopObligation` / S2b.6 park | [S22 packet §3](S22-LATCH-EVIDENCE-PACKET.md) |
| `ST,Track,<from>,<to>`, `PERS,…`, `SAVE,idle,…` | firmware state/persistence owners | oracle + `stopped_preparation`, `device_shutdown` |
| `LIBOBS,B…E` census family, `RING,record_stats,…` read-back | capture-gated request/reply owner (2.1/2.3) | `hitl/serial/protocol.py`, `managed_capture.py` |
| Identity of a row's *age* (`#CAP` stamp, human prefix) | `hitl/device_time` (the one owner of "is this news?") | every wait and the oracle |

## Budgets and gates (fixed before behaviour work)

| Budget/gate | Value | Owner |
|---|---|---|
| Managed run ceiling | 360 s default, `HITL_MANAGED_RUN_TIMEOUT_S` override | `hitl/managed_capture.resolve_managed_run_timeout` |
| Cancellation grace after the ceiling | 30 s default, `HITL_CANCEL_GRACE_S` override | `hitl/managed_capture.resolve_cancel_grace` |
| Every action's own deadline | finite per action (waits take explicit `timeout_s`; the CLI exposes them) | action layer (`correlation.wait_for`, `observation.await_markers`, drivers' flags) |
| RAM1 free-for-locals floor | approved floor **840 bytes** of ITCM padding; the mechanism (bank arithmetic) is the rule | floor recorded here and in [S22 packet](S22-LATCH-EVIDENCE-PACKET.md); mechanism: `.cursor/rules/Teensy-RAM1-Bank-Overflow.mdc` |
| Capture ring / buffer ceiling | fixed-buffer design; "loss is detectable" is a gate (counters + read-back) | [S22 packet §7](S22-LATCH-EVIDENCE-PACKET.md), `CaptureLineTier` tiers |
| Observation work per turn | **numeric budget GAP by design** — the *mechanism* owner is the capture-gated bounded service; the *number* is measured in 6.2 | 6.2 (measurement), design decision 7 (gate: observations must not perturb the required behaviour) |
| Native suite | `pio test -e native` (2,643 cases at the 3.3 revision) | [DELIVERY_RULES.md](../../../../docs/Authority/DELIVERY_RULES.md) |
| Firmware build + upload | `pio run -e teensy41-capture-serial`; upload only on explicit approval | DELIVERY_RULES.md, AGENTS.md |
| Host-side acceptance entry points | baseline preset, or the `scripts/hitl_stop_interruption.py` wrapper; never a captured `command.json` | AGENTS.md, `.agents/skills/hitl-content-verification` |

## Ownership audit (every required field, and the one open decision)

| Required field | Authoritative owner | Verdict |
|---|---|---|
| Dependency closure | [design.md](design.md) §Dependency resolved + runtime `SHARED-CAPTURE-FINALIZATION.md` | **owned** |
| Observation fields/events | table above (firmware emitters + one decoder) | **owned** |
| Memory budget | RAM1 floor + rule for the mechanism | **owned** |
| Work budget | managed ceiling/grace owned; per-turn observation number deliberately unset until 6.2 | **owned** (measurement gate is 6.2 itself) |
| Transition oracles | per slice: oracle links (5.x), recipe transitions (design decision 5), latch transitions (S22 §3), bundle rule (3.3) | **owned** |
| Baseline linker/timing gates | DELIVERY_RULES.md + the RAM1 floor + the mandated HITL entry points | **owned** |
| Stimulus selection and promotion | `scripts/hitl/stimuli/` registry, `host_midi_hitl.py stimulus list`, AGENTS.md promotion rule | **owned** |
| **Run-scoped authorization manifest** | `hitl/stimuli/spec.py` (`Authorization`), declared per profile in `registry.py`, surfaced by `stimulus list`, enforced by `hitl/stimuli/authorization.py`; CLI targets remain the compatibility path | **owned** (host half landed 2026-09-30; 4.1's device legs open) |
| Target identity for acceptance | driver CLI + `--prepare-only`; the report records the targets it was given | **owned** |
| Report/bundle schema | `hitl/reporting.py` (`BUNDLE_SCHEMA_VERSION`, `derive_verdict`) | **owned** |

**Decision — where the run-scoped authorization manifest lives (2026-09-30, confidence medium-high).** The
manifest is the stimulus registry's: a stimulus already declares the recipe it drives (`base_bars`,
`overdubs`, `interactions`, `must_prove`, tempo, clock) and `stimulus list` is the mandated discovery path, so
the *authorized targets and limits* belong beside them, declared once per profile and read by the scenario. The
drivers' explicit CLI targets stay as the compatibility path and as the record of what a run was actually
given, and the report keeps them. Primary evidence: task 4's own precondition line names the manifest as a
required run input, design decision 4 names it run-scoped, and the registry is the only owner that already
carries per-run declarations. This is a *shape* decision inside the approved contract, not a new contract; 4.1
implements it, and the alternative (CLI-only authorization) remains acceptable if the registry grows an
authorization block without breaking `stimulus list`. **Landed 2026-09-30** as 4.1's host half: the
declaration (`spec.py`), the per-profile scope (`registry.py`), the resolution and refusal
(`hitl/stimuli/authorization.py`), the drivers' pre-reset guard and the bundle's `authorization` section.

## Slice 4.1 — scoped stopped preparation

- **Scope**: clear only explicitly authorized track/slot targets through the production mapped long press;
  require the firmware's own recognized press, a matching clear completion, an independent emptiness read and a
  *successful persistence* result; then re-observe the SD-aware census. Non-goals: reboot, blind retry,
  quarantine, substitute slot, clear of an unauthorized target.
- **Oracle fixed before edits** (all four already exist and are tested): `stopped_preparation.clear_slot`
  returning `CLEARED | ALREADY_EMPTY | REFUSED | ABORTED | NOT_SELECTED | WRONG_TARGET | UNCONFIRMED`;
  `library_observation.occupied_slots` (incomplete window = unknown, never empty); `device_shutdown`'s verified
  idle; the driver's `PreparationFailure` (fail-closed *before* any further gesture).
- **Controls/coverage**: injected `now`/`sleep`/`lines_reader`/`emptiness_reader`; the long-press
  discriminator; a short press refused by name; a filled non-selected target → `NOT_SELECTED`; SD residue →
  `SETUP_INCOMPLETE`; persistence failure → retry-bounded `ABORTED`/`REFUSED` then abort.
- **Verification recipe**: `PYTHONPATH=scripts .venv/bin/python -m unittest scripts.test_accepted_sequence
  scripts.test_hitl_capture_integrity scripts.test_device_shutdown scripts.test_library_observation_classifier`
  (counts recorded per run); device leg only after the user authorizes targets in the session.
- **Completion record**: the **host half landed 2026-09-30** — the run-scoped authorization manifest is
  declared (`Authorization` in `hitl/stimuli/spec.py`, declared per profile in `registry.py`, shown by
  `stimulus list`), resolved into the run's record (`hitl/stimuli/authorization.py`) and enforced by both
  drivers *before* the reset, the census and any gesture (`result=UNAUTHORIZED_TARGET`, naming target and
  scope), and the record reaches the sealed bundle. Evidence: `test_hitl_stimulus_authorization` 24/24,
  `test_accepted_sequence` 98/98, 6 mutations red-proved, `pio test -e native` 2,643 (7 skipped). Firmware
  untouched. The **device legs remain open** (`[~]` in `tasks.md`): target selection, the RAM/SD census and
  persistence-completion proof on a repeat run without a reset, each needing per-session authorization.
  Record: [AUTHORIZATION-MANIFEST-EXECUTION.md](AUTHORIZATION-MANIFEST-EXECUTION.md).

## Slice 4.2 — record recipe

- **Scope**: SD-aware empty A/B; real record mode observed before notes; one B slot gesture carries A's stop
  *and* B's record start; one legal stop per interval; production dispatch and host scheduling only.
- **Oracle fixed before edits**: the transition sequence of design decision 5 (record), the oracle's links
  L1–L7, `family_accounting`, and `derive_verdict` for the sealed result. A *populated-A* variant must FAIL
  (the mutation).
- **Controls/coverage**: delayed observations, premature retirement, wrong-mode route (playback/overdub instead
  of record) must stop the leg as SETUP/route failure; continuous transport is a window invariant.
- **Verification recipe**: `test_accepted_sequence` + `test_accepted_sequence_corpus`, then the registered
  scenario through the layered runner once 4.4 lands.
- **Completion record (4.2, 2026-09-30 — the recipe and its route check)**: the recipe is switch-carried and
  nothing in it touches the transport. `leg_gestures("rec")` is `select_track → a_record_start → b_switch_start →
  b_stop`; preparation is split so that `prepare_empty` (4.1's census + scoped clear) prepares **both** targets
  and `require_idle` refuses one the clear left armed or recording (`handleArmedRecordPress` *cancels* an arm
  under a running transport); the recipe's waits observe the device's own rows through
  `_await_record_route` (A's record start incl. its `RECORDING` execution, the switch's carrier or retained
  twin, B's single stop) and name a wrong route (`WRONG_MODE_ROUTE`, `SWITCH_NOT_CARRIED`,
  `B_RECORD_START_UNCONFIRMED`, `A_RECORD_START_UNCONFIRMED`, `B_STOP_UNCONFIRMED`) instead of substituting; the
  oracle's `L5b_b_start_route` reads the same vocabulary over the route decision span. **Checks run**:
  `test_accepted_sequence` **126/126** (15 new), corpus **3/3**, neighbours green together, host sweep **1,053
  tests / 75 suites** (only the seven pre-existing unrelated failures plus the zero-test fader script),
  **8 mutations** red-proved with byte-identical restores. **NOT RUN / NOT APPLICABLE**: `pio test -e native`,
  build, RAM1 and device — host tooling only, no firmware file touched. **Fixture implemented**: yes — the route
  waits are pinned over synthetic device-row logs, and the oracle's route check over
  `chain_log()`-derived record chains. **Task IDs eligible for checkoff**: none on its own — **4.2** stays `[~]`
  for its device leg (6.3), where the accept vocabulary read from the firmware's emitters is confirmed on real
  rows.

## Slice 4.3 — overdub recipe

- **Scope**: confirmed seeds for A and B, one switch gesture, B's recognized overdub start, one B stop; no
  separate A stop, no playback re-affirmation, no wait for predecessor retirement inside the critical window.
- **Oracle fixed before edits**: the overdub chain already graded by the oracle (`DIAG,reentry,admit|bound`,
  `stop_state` 6→7 / 7→5|1, `canonical_release`, the `Loop N:` request rows) and `overdub_interval_identity`.
- **Controls/coverage**: a late successor start reads NOT_EXERCISED, never a violation; a second acceptance or
  execution is a FAIL; seeds must not count as acceptance actions.
- **Verification recipe**: as 4.2, plus `test_hitl_retention_handoff_plan` for the seed receipts.
- **Completion record (4.3, 2026-09-30 — the three clauses checked on both sides)**: the recipe was already the
  retention prefix, so this slice is the *checking*. The switch step is a **route wait** (`_await_route`, shared
  with 4.2): the production route is the capture-switch's own row (`Loop B: Switch gesture from slot A`), and a
  playback-queue answer (`Queued`/`Reaffirmed playback switch`) is `CONTRADICTED` → the leg stops at the press
  with `PLAYBACK_REAFFIRMED_INSTEAD_OF_SWITCH` and no second press (the old wait *accepted* the playback row and
  left the refusal to the next gesture's `_switch_pending` guard). "No separate A stop" is read on both sides
  (the plan carries no A stop or A slot note before B's; the oracle counts A's own stop as a second request and
  fails `L7_one_press_per_stop`). "No wait for predecessor retirement" is pinned behaviourally: a capture that
  retires A nowhere still drives to `DROVE_LEG`. `L5b_b_start_route` now covers both legs: for the overdub leg
  the *first* route-family press row decides (capture-switch ⇒ `ok`; playback with B started ⇒ `fail`;
  playback with no start ⇒ `unknown`, which is why the pinned `s4f13-od4-*` fixture keeps `SETUP_INCOMPLETE`),
  and on `s4f22-dec096-od-13` it reads `ok`, naming the row. **Checks run**: `test_accepted_sequence` **132/132**
  (6 new), corpus **3/3**, neighbours green together, host sweep **1,059 tests / 75 suites** (only the seven
  pre-existing failures plus the zero-test fader script), **4 mutations** red-proved with byte-identical
  restores — and one attempted mutation recorded as an *equivalence* (the accept set cannot override the conflict
  stage). **NOT RUN / NOT APPLICABLE**: native, build, RAM1, device — host tooling only, no firmware file
  touched. **Fixture implemented**: yes (synthetic device-row logs for the flow, od chains for the oracle).
  **Task IDs eligible for checkoff**: none on its own — **4.3** stays `[~]` for its device leg (6.3), as 4.2.

## Slice 4.4 — registration and the standalone CLI

- **Scope**: register both recipes as scenarios, route the standalone CLI through the same runner, translate
  legacy arguments, refuse unsupported combinations by name, list scenarios.
- **Oracle fixed before edits**: identical verdicts through both entry points; unchanged base/edit_full
  behaviour; the import gate (flows may import `hitl.actions`, `hitl.context`, `hitl.config`, `hitl.flows`
  only).
- **Controls/coverage**: legacy translation table, unknown/unsupported combination, scenario listing,
  verify-only (no ports) path.
- **Verification recipe**: `test_hitl_import_gate`, the layered suites, and a `--list-scenarios` smoke.
- **Completion record**: **closed 2026-09-30.** Registration, translation, refusals, listing, verdict identity
  and unchanged classic behaviour landed first (4.4a), then the **flow extraction** (4.4b): the leg sequence
  is `hitl/flows/accepted_sequence.drive_leg`, the session/authorization/report are
  `hitl.accepted_sequence_run`, and `scripts/hitl_accepted_sequence.py` is an argument-compatible wrapper —
  so both entry points (the runner's registered scenario and the standalone CLI) reach one implementation.
  The named ownership question is answered: the counter read-back is the session's
  (`ManagedCaptureSession.identity_stat_lines`). Evidence: `test_accepted_sequence` 100/100,
  `test_accepted_sequence_scenario` 38/38, `test_hitl_stimulus_authorization` 24/24, 1,025 host tests with
  only the seven pre-existing failures, native 2,643, 7 mutations red-proved (two survived the first run and
  are now pinned by tests). Record:
  [SCENARIO-REGISTRATION-EXECUTION.md](SCENARIO-REGISTRATION-EXECUTION.md).

## Slice 5.1–5.3 — oracle and gates

- **Scope**: 5.1 phase-scoped predicates for **both** modes (input → recognition → accepted obligation →
  execution → retirement) with every missing/reordered/duplicate/wrong-identity edge, legacy
  deny-plus-latch versus true refusal, overlap miss, transport stop and clock change producing the specified
  non-PASS; 5.2 content-parity + timing verifiers + independent shutdown result vetoing otherwise complete
  acceptance, with the preserved corpus replayed; 5.3 focused + gate suites, full `pio test -e native`, and
  mutation results for the former queue/timing/attribution bugs.
- **Oracle fixed before edits**: the verdict vocabulary and the link names are already fixed by the oracle
  module and its corpus; each new predicate is added with its own failing case first.
- **Verification recipe**: `test_accepted_sequence` + corpus, the new bundle suite, `test_hitl_import_gate`,
  `pio test -e native`.
- **Completion record (5.1, 2026-09-30 — the window invariants)**: the last two named edges are predicates.
  The window is the **driver's own mark pair** — `leg_start_row` (before the leg's first gesture) and
  `leg_window_end_row` (when the plan returned, before the settle and the run's final stopped-only stop, which
  is what the requirement puts outside the window) — and the oracle reads the invariants over exactly that
  `[start, end)` span. Both predicates come from the device's own rows: `ClockManager`'s `Transport stopped`
  human row and `DebugSessionCapture::clockSource`'s `#CAP,<us>,CS,<from>,<to>` one-shot. **Checks run**: the
  oracle CLI over the real `captures/s4f22-dec096-od-13` capture with the run's marks
  (`ACCEPTED_SEQUENCE_PASS`) and with the run's own end as the window end (`ACCEPTED_SEQUENCE_FAIL` on the
  driver's final stop); `test_accepted_sequence` **112/112**, corpus **3/3**, neighbours green together, host
  sweep **1,039 tests / 75 suites** (only the seven pre-existing unrelated failures), **7 mutations** red-proved
  with byte-identical restores. **NOT RUN / NOT APPLICABLE**: `pio test -e native`, build, RAM1 and device —
  host tooling only, no firmware file touched, no board action. **Fixture implemented**: yes — the window
  predicates are pinned in `test_accepted_sequence.py`, over the retained `s4f22-dec096-od-13` excerpt and
  synthetic variants of it, and the run report carries both marks. **Task IDs eligible for checkoff**: none on
  its own — **5.1** stays `[~]` until 4.2 makes the record leg switch-carried (its plan's `a_stop` is now a
  named `continuous_transport` failure) and 4.3 lands the mixed leg.

- **Completion record (5.2, 2026-09-30 — the conjunction's external halves)**: content parity, the timing gates
  and the run's own teardown are now requirements of the verdict, each able to veto an otherwise complete
  acceptance, and the *evidence* for each comes from its existing owner through the new reader layer
  (`hitl/acceptance_evidence.py`): `compare_manifests`' report, `midi_boundary_timing_issues(summary)`, and the
  shutdown record. `analyse(..., inputs=…)` grades them as `content_parity` / `timing_gates` / `teardown`
  (failing verifier ⇒ `ACCEPTED_SEQUENCE_FAIL`; incomplete drain ⇒ setup failure; not supplied ⇒ `UNKNOWN`, never
  a pass). **Checks run**: `test_accepted_sequence` **140/140** (8 new `VetoTests`), corpus **3/3** with every
  retained fixture keeping its verdict, scenario **38/38** (the retained excerpt pinned three ways through both
  entry points), the full host sweep **1,067 tests / 75 suites** (only the seven pre-existing failures), and a
  CLI check on the excerpt (supplied ⇒ PASS; a failing content report ⇒ FAIL quoting the owner's difference).
  **Two real defects found and fixed**: the shutdown record omitted `ok` (so a real run's bundle could never
  pass on teardown) and a directly-run oracle shadowed pyserial with its own directory. **NOT RUN / NOT
  APPLICABLE**: `pio test -e native`, build, RAM1, device — host tooling only, no firmware file touched.
  **Fixture implemented**: yes (`VetoTests` per veto, plus the adapters' own reading of each owner's report).
  **Task IDs eligible for checkoff**: **5.2**. **Owed to 6.3**: a live run whose bundle carries all three
  reports (and, for content, the per-interval inventory rather than the library-level manifest comparison).

## Slice 6.1–6.4 — hardware qualification

- **Scope**: 6.1 stimulus selection (registered first; temporary variants only with a declared reason);
  6.2 bounded response-latency and instrumentation-overhead measurement against the packet budget (this is
  where the per-turn number above gets its value); 6.3 three consecutive PASS attempts per leg on one boot plus
  the mixed record-A → overdub-B sequence, all attempts retained; 6.4 link the sealed bundles to S4f.13 and
  close the docs.
- **Precondition**: explicit user authorization for targets, upload and `--boot-reset` in the session.
- **Device-only claim**: everything in this section; nothing here may be inferred from host evidence.
- **Verification recipe**: `.venv/bin/python scripts/host_midi_hitl.py stimulus list`, the mandated entry point,
  then `scripts/hitl_report_replay.py --bundle <path>` on each sealed verdict.
- **Completion record**: to be filled; a missed natural window stays NOT_EXERCISED.

## Completion record (this packet's own)

- **Checks run for this document**: none required — it is a specification, not a slice. `openspec validate
  response-driven-hitl-acceptance --strict` is run with the commit that adds it, and `git diff --check` is
  clean. **NOT RUN / NOT APPLICABLE**: native tests, build, RAM1, device (no behaviour changed).
- **Oracle/contract unchanged**: yes — no file outside this change's artifacts is touched by 1.1.
- **Fixture implemented**: NOT APPLICABLE (documentation slice).
- **Task IDs eligible for checkoff**: **1.1** (this packet exists with every required field audited and the one
  open ownership decision recorded and routed to 4.1).
- **Stage gates still open**: 6.1–6.4 (hardware qualification), the `[~]` device legs of 2.1/2.2 and of
  4.1/4.2/4.3, and 5.1's *mixed record-predecessor/overdub-successor* leg, which **landed** 2026-09-30 (flow and
  grading: `leg_gestures("mixed")`, its own preparation branch, the composed record + overdub steps, and a
  grading mode that reads A with the record vocabulary beside B with the overdub families; see
  [MIXED-LEG-EXECUTION.md](MIXED-LEG-EXECUTION.md)) and whose **registration and stimulus profile landed
  2026-10-01** (the scenario `accepted_sequence_mixed` — runner route, preset order `(rec, od, mixed)`,
  capture-owning — and its own `STIM-BASE-2-MIXED-01` profile declaring the bench scope; see
  [MIXED-LEG-REGISTRATION-EXECUTION.md](MIXED-LEG-REGISTRATION-EXECUTION.md)). Only its **device leg** remains.
  Everything else in 1.x–5.3 is `[x]`; the host record for the whole change is the sweep
  **1,068 tests / 75 suites** (re-measured 2026-10-01: single-process `unittest discover` over
  `scripts/test_*.py`, identical per-module) plus `pio test -e native` **2,643 cases / 7 skipped /
  2,636 succeeded**, with the pre-existing failing suites unchanged (six under this method; two further
  modules are direct-run harnesses that collect no `unittest` tests).
