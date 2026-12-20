# Tasks — edit-session-action-geometry

> **Active** — UIP Phases 1–5 code shipped ([`unified-interval-projection`](../unified-interval-projection/)); Phase 6 doc sync complete (2026-08-04). Pre-analysis (D20) uses shipped **Edit projection** (`buildEditProjectionContext`, `projectEditIntervalsForAnalysis`) — not a new `normalizeWrapToLinear` module.

## 0. OpenSpec and docs

- [x] 0.1 `proposal.md`, `design.md`, delta specs, `tasks.md` (this change)
- [x] 0.2 Handoff [`docs/Plans/note_edit_session_action_geometry_enhancement.md`](../../docs/Plans/note_edit_session_action_geometry_enhancement.md)
- [x] 0.3 Mark [`note_edit_overlap_invariant_matrix_enhancement.md`](../../docs/Plans/note_edit_overlap_invariant_matrix_enhancement.md) superseded
- [x] 0.4 User approval of D1–D22 + **`EditSessionAction`** / **`InteractionType`** vocabulary (2026-08-04)
- [x] 0.5 Append DECISION_LOG when implementation starts
- [x] 0.7 Prior art decisions → [`edit_session_action_geometry_prior_art_refinement.md`](../../docs/Plans/edit_session_action_geometry_prior_art_refinement.md)
- [x] 0.8 LOOP_MIDI guide NOTE_EDIT pairing paragraph (Q10)
- [x] 0.9 Park follow-on OpenSpec **`capture-pass-boundary-materialization`** (Q9 + Q16 NoteMinLength hot stop) — [`PARKED.md`](../../openspec/changes/archive/2026-12-20-capture-pass-boundary-materialization/PARKED.md)
- [x] 0.10 Brownfield interim fixes documented in `design.md` § Brownfield interim (NOTELEN fader block, empty-step F2–F4, playback audition, `edit_minimal` HITL smoke) — preserve on pipeline wire

## 1. Types + relationship analysis (Phase 1)

- [x] 1.1 Add `include/EditSessionAction.h` — **`InteractionType`** (no **None**), **`EditSessionInteraction`**, **`TargetNoteInteractionGroup`**, **`EditSessionInteractionsByTarget`**, **`ConstrainedNoteGeometry`**, action types
- [x] 1.2 Add D17 **orchestrator** helpers: **`isSelectedNote`**, **`isIntraSelectionPair`**, **`geometryChangedThisTick`**, **`determineChangedCausingNotes`**, **`determineEligiblePairs`** — NOT inside analyze
- [x] 1.2a Wire **Edit projection** (D20) — **`buildEditProjectionContext`** + **`projectEditIntervalsForAnalysis`** ([`IntervalProjection`](../../../include/Utils/IntervalProjection.h)) for linear causing/target spans before analyze; no new `normalizeWrapToLinear` module
- [x] 1.3 Add `analyzeEditSessionInteractions(changedCausingNotes, …)` — pure geometry; one **`InteractionType`** per eligible **(causing, target)** pair; positive graph only
- [x] 1.4 Add `groupEditSessionInteractionsByTarget()` in `EditSessionInteraction.cpp` — ephemeral; full regroup each tick (D15)
- [x] 1.5 Add `determineConstrainedGeometryTargetNoteIds()` + `resolveConstrainedGeometry(..., noteMinLengthTicks, noteMinLengthRemoveEnabled)` — **constrained geometry target notes** scope + **combine precedence**; no action types
- [x] 1.6 Native `test/test_edit_session_interaction/` — D17; D20; D21 pitch-lane scope; Add=Move logic; geometry parity fixtures; same-tick boundary; no **None** enum
- [x] 1.7 Native `test/test_resolve_constrained_geometry/` — B+C then B gone (rebuild, not remove)
- [x] 1.8 No storage mutation in analyze / group-by-target / resolver

## 2. Action builder (Phase 2)

- [x] 2.1 Add `buildEditSessionActions(constrainedGeometry, editedGeometry, transactionBaseline, liveStore)` — **edit session action builder** + **omit actions that would not change live store**; **Invariant — Constrained Geometry Authority**
- [x] 2.2 Deterministic **edit session action apply** order: **RestoreNote** → **ShortenNote** → **HideNote** → causing note geometry actions
- [x] 2.3 Native `test/test_edit_session_action_builder/`
- [x] 2.4 Log hook (debug): relationship → action mapping when `SESSION_CAPTURE`

## 3. Apply (Phase 3)

- [x] 3.1 Add `applyEditSessionActions()` — **edit session action apply**; sole **live store** writer for geometry; includes **boundary split** sub-step (D10)
- [x] 3.2 Reuse pair helpers from `NoteEditFocus` / movement utils (extract, do not duplicate LIFO)
- [x] 3.3 Wire existing invariant gates after apply (micro closure + macro if test harness commits)
- [x] 3.4 Native `test/test_apply_edit_session_actions/` — 144458, 152335, hide+shorten+restore combinations
- [x] 3.5 **`EditorSelection`** sync after apply (replace index-only **`finalReconstructAndSelect`** paths incrementally)
- [x] 3.6 After **`applyEditSessionActions`**, call **`track.invalidateCaches()`** so **`sessionPreviewRevision_`** refreshes NOTE_EDIT playback audition (loop-wrap-projection Tier 2). **Brownfield today:** `NoteMovementUtils` geometry paths already call this; pipeline must not drop it

## 4. Wire NOTE_EDIT geometry (Phase 4)

- [x] 4.1 Replace `moveNoteWithOverlapHandling` body with pipeline
- [x] 4.2 Replace `changeLengthWithOverlapHandling` body with pipeline
- [x] 4.3 Replace pitch overlap path in `applyPitchChange` with pipeline
- [x] 4.3a Wire Add/Delete geometry through pipeline (selected new note → causing; delete causing → restore via rebuild)
- [x] 4.4 Retire restore-first calls, adjacent merge, **`allowSharedEndCoexistence`**, **`movingNoteRange`** (restore-first + findOverlaps on move/length/pitch overlap; adjacent merge retained on pitch until follow-up)
- [x] 4.5 Remove **`overlapNotes`** as commit/filter authority; no persistent constraint store for geometry (D5, D15). Scratch member retained for legacy pitch-lane restore until pitch path is fully pipeline-only.
- [x] 4.5a Replace **`buildPreCommitEditPasses`** / **`buildPreCommitOverlapEditPasses`** with **transaction baseline compared to final live store** → one **`noteEditPass` batch**
- [x] 4.5b Update **`filterSelectableDisplayNotes`** / edit closure to derive hidden from live store compared to baseline, not **`overlapNotes`**
- [x] 4.6 `pio test -e native` full suite

## 4.7 Commit corruption + evaluation scope (Phases 7-9)

- [x] 4.7a Add **`changedOverlapNoteIds`** (`NoteIdList`) to **`NoteEditFocus`** with
      **`recordChangedOverlapNote`** / **`forgetChangedOverlapNote`** / **`hasChangedOverlapNote`**;
      written only by geometry actions in **`applyEditSessionActions`**; cleared by `focus.clear()`
      at the D19 driver boundary and session end
- [x] 4.7b Gate the `Delete` row in **`buildPreCommitBaselineLiveDiffOverlapPasses`** and
      **`noteEditFocusHasPendingBaselineMapDiff`** on **`changedOverlapNoteIds`**; preserve and warn
      on an unresolved baseline entry (was: silently deleted 12 notes per commit)
- [x] 4.7c Pair note-on to its own note-off in **`checkLinearNoteOff`** (noteId, else LIFO nearest
      preceding on, else leftover open vs leftover off) — removes the false `check=2` on any loop
      with two notes on one pitch
- [x] 4.7d Add **`collectEvaluationScopeNoteIds`** and
      **`projectTransactionBaselineForEvaluationScope`** to **`EditSessionInteraction`**; one scope
      list feeds both **`determineEligiblePairs`** and baseline projection
- [x] 4.7e Honour **`overlapPitchLane`** in **`runEditSessionGeometryPipeline`**; pass
      **`movingNotePitch`** from the move call site in **`NoteMovementUtils`** (pitch and length
      call sites already passed a lane)
- [x] 4.7f `pio test -e native` — 752/752; `teensy41-capture-serial` build SUCCESS
- [x] 4.7g Move **`checkLinearNoteOff`** to flash via **`LOOP_VALIDATION_MEM`**
      (`include/Utils/LoopValidationMem.h`) — ITCM headroom back to 964 bytes
- [x] 4.7h HITL re-run with a take that has **two notes on one pitch** so the pitch-lane gate can
      produce `Hide` / `Shorten`; confirm no `non-canonical store`. Note: `missing in recon` is a
      **home start tick** probe from `logChangeLengthCommitTrace` and is expected after a move — it
      is not a corruption signal. **Manual PASS** (2026-08-05)

## 4.8 Note edit identity is `NoteId`, not the track MIDI channel (Phase 10)

- [x] 4.8a Try the track channel first, then fall back to a channel-independent **`NoteId`** match in
      **`findLinearNoteSpanForNoteId`** — materialized passes carry the channel played at record
      time, so an output-channel gate left `baselineMap=1`
- [x] 4.8b Pair within **each event's own** channel in **`stampNoteIdsOntoPairedNoteOffs`** instead of
      only the track channel; drop the now-dead `channel` parameter
- [x] 4.8c Drop the channel filter from **`collectEvaluationScopeNoteIds`** (was `candidates=0` with a
      same-pitch overlap present); drop the dead `channel` parameter
- [x] 4.8d Extract **`validateCanonicalNotePairs`** and route **`checkNoWrappedPairStorage`** through
      it — `check=4` had the same unpaired all-pairs flaw as `check=2`
- [x] 4.8e Drop the channel filter from the missing-noteId diagnostic; lead the pipeline line with
      **`storeNoteOns=`** so store size and scope size are distinguishable in capture
- [x] 4.8f `pio test -e native` — 763/763; `teensy41-capture-serial` build SUCCESS,
      ITCM headroom 836 bytes after remaining channel-gated baseline/live-store readers and
      simple pitch gate / mover-remap guard were fixed
- [x] 4.8g/D19a Enforce **`EditorSelection.primaryNote`** as the single edit driver identity:
      **`liveEditDisplayNoteAtSelect`** ignores stale focus, **`ensureNoteEditFocusForLiveEdit`**
      rebuilds active focus when it belongs to a prior primary note, and
      **`EditorSelection.selectedNotes`** remains the future multi-note edit domain
- [x] 4.8h/D19b Prevent pre-commit overlap diff from resolving a hidden same-pitch,
      same-start overlap target to the mover; `changedOverlapNoteIds` now emits the authorized
      `Delete` row instead of a mover-shaped `Length` row (`pio test -e native` 767/767;
      `teensy41-capture-serial` build SUCCESS)
- [x] 4.8j/D19c Gate pre-commit overlap `Update` rows on `changedOverlapNoteIds` as well as
      `Delete` rows; stale live-store overlap length after move/deselect/reselect no longer emits
      a persisted `Length` row (`test_unchanged_overlap_live_mismatch_emits_no_length_row`)
- [x] 4.8k/D19d Clear committed overlap `Delete` targets from `NoteEditFocus.baselineMap`,
      `overlapNotes`, and `changedOverlapNoteIds` after `commitEditAction` succeeds; a deleted
      overlap can no longer restore when the previous selected note moves away again
      (`test_committed_overlap_delete_clears_focus_restore_authority`)
- [x] 4.8l/D19e Promote committed overlap `Update` rows into `NoteEditFocus.baselineMap` and clear
      their `overlapNotes` / `changedOverlapNoteIds` authority after `commitEditAction` succeeds;
      committed shortened overlaps become the active baseline for later moves
      (`test_committed_overlap_update_promotes_shortened_focus_baseline`)
- [x] 4.9 Commit stream review (`docs/Plans/note_edit_commit_stream_review_refinement.md`):
      authority decision (interim `buildPreCommitEditPasses`; former target apply-owned `editPass`
      rows superseded by 4.10f canonical commit serialization);
      row-level `NOTE_EDIT pre-commit row` logging before `commitEditAction`; native regression
      `test_session_134610_shortened_overlap_commit_rows` from `session_20260805_134610.log`
- [x] 4.8i HITL re-run: same-pitch overlap must now produce `Hide` / `Shorten`; expect
      `storeNoteOns` ≈ note count and `candidates` > 0 on the mover's lane. **Manual PASS** (2026-08-05)

## 4.10 Display/commit stream refactor (Phase A/B/C)

**Plan:** [`docs/Plans/note_edit_display_commit_stream_refactor_refinement.md`](../../docs/Plans/note_edit_display_commit_stream_refactor_refinement.md)

### Phase A — single display projection (complete)

- [x] 4.10a Add `projectNoteEditDisplayNotes` as the sole active note-edit display projection producer
- [x] 4.10b Collapse duplicate display caches into `EditManager::projectedNoteEditDisplayNotes`; make `DisplayManager` paint-only
- [x] 4.10c Remove movement-side `SC_DNTE` and `drawAllNotes` `focus.last` overlay bar
- [x] 4.10d Native pitch 22/23 overlap projection tests + `pio test -e native`

### Phase B — apply-owned editPass rows (complete)

- [x] 4.10e Record apply-owned `editPass` rows in `applyEditSessionActions`; drain at `commitAllPendingNoteEditActions`
- [x] 4.10e1 `verifyEditSessionStoreInvariant` + `enforceEditSessionStoreInvariant` after apply
- [x] 4.10e2 Native pitch-71 loop-end regression (`session_20260805_144520`)

### Phase C — canonical commit serialization (complete)

- [x] 4.10f Make canonical post-apply `NoteEditSession.store` the only commit authority:
      `commitAllPendingNoteEditActions` serializes `EditPass` rows from transaction baseline
      compared with canonical session state; apply-owned rows are diagnostics / parity validation
      only and never persistence authority
- [x] 4.10f1 Add `SESSION_CAPTURE` parity diagnostics comparing canonical rows with
      apply-owned rows while migration lands; canonical output always wins
- [x] 4.10f2 Native regression from `session_20260805_171134.log`: mover `noteId=36`,
      overlap `noteId=31`, select/deselect/reselect after move; committed rows must match
      canonical state, not action coalescing history
- [x] 4.10f3 Selection resolution: empty-step deselect refreshes display/surface state as a
      first-class selection transition, without participating in commit-row generation

### Phase D — pitch change uses apply ownership (complete)

- [x] 4.10g Remove active-session `applySimplePitchChange` bypass; route pitch edits through `runEditSessionGeometryPipelineForCausingNote`
- [x] 4.10h Add pitch-change overlap regressions from `session_20260805_151910.log`
- [x] 4.10i Verify full projected `DisplayNoteVec` after pitch change has no non-overlap top-lane loop-end spans

## 5. HITL + archive (Phase 5)

- [ ] 5.1 Capture **base + 2× overdub** loop fixture; HITL per-interaction presets (D14) — **parked** [`m8_edit_note_edit_hitl_automation_refinement.md`](../../docs/Plans/m8_edit_note_edit_hitl_automation_refinement.md)
- [ ] 5.2 HITL regression matrix (move, length, pitch, wrap, 144458 home move) — **parked** (build edit HITL from scratch; `edit_minimal` interim smoke only)
- [x] 5.2 Update NOTE_WRAPPING_LOGIC / modification-session guide pointers — [`NOTE_WRAPPING_LOGIC.md`](../../docs/Guides/NOTE_WRAPPING_LOGIC.md), [`openspec/specs/note-edit-modification-session/spec.md`](../../openspec/specs/note-edit-modification-session/spec.md)
- [x] 5.3 `/opsx:archive` → `openspec/specs/edit-session-action-geometry/` (2026-08-05)

## Scenario matrix → test map

| Scenario | Interaction test | Builder test | Apply test | HITL |
|----------|------------------|--------------|---------------|------|
| Mover swallows short note | CompleteCover | Hide | pair removed | captured loop |
| Head overlap, note-on safe | OverlapNoteOff | Shorten | off → mover on − 1 | 231310 |
| Mover hits target note-on | OverlapNoteOn | Hide | pair removed | native |
| Hide wins over shorten | OverlapNoteOn + Off | complete hide precedence | — | native |
| Combined shortens below minimum length | 2× OverlapNoteOff | minimum note edit length hide | — | native |
| Move away → restore | (pair omitted) | Restore | pair reinserted | 144458 |
| Add note on overlap | OverlapNoteOn/Off | Hide/Shorten | pair removed/shortened | native |
| Delete causing note | (pair omitted) | Restore | hidden target restored | native |
| Wrap target pre-analyze | D20 Edit projection | same table | linear off | 152335 |
| Same-pitch multi-select lengthen | — | deferred (selected-to-selected overlap) | — | — |
| Selected-to-selected skip | skip all | no interaction | — | native |
| Selection derive not store | `isSelectedNote` | no extra fields | — | native |
| Multi-causing combine | Group-by-target regroup | resolve | order-independent | 144458 |
| Boundary touch | BoundaryTouch | Ignore + split | off at on−1 | native |
| Length into overlap | OverlapNoteOff / On | same table | same as move | edit preset |
| Pitch lane | OverlapNoteOn / Off / CompleteCover | same table | P0 restore | 144458 |
| Pitch change source lane restore | D21 | Restore | P0 targets | 144458 |
| Same-tick on/off boundary | BoundaryTouch | split | off → on−1 | native |
| Geometry parity fixtures | all types | — | — | native |
| Edit projection wrap parity | D20 | — | linear length | native |
| Poly shorten cross-pitch | — | deferred | — | — |

## Operator checklist (post wire)

1. Flash `teensy41-capture-serial`
2. `pio test -e native`
3. HITL note edit presets per [`HITL_TEST_SCENARIOS.md`](../../docs/Guides/HITL_TEST_SCENARIOS.md)
4. Serial: no `NOTE_EDIT macro commit: non-canonical store` during edit sweeps
