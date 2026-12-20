> **Legacy runtime removed (E9.8d, 2026-11-11):** the firmware is the fixed-memory engine only. Guides, plans and
> `.cursor` rules about the legacy owners (Track, Loop, LoopEventStore, the playback views, HITL `#CAP` capture) are
> historical; use them only for the musical rules the engine kept (DEC disposition, plan § 12.2).

> **Engine routing (2026-11-08):** for fixed-memory engine work, first read [FIXED_MEMORY_ENGINE.md](Guides/FIXED_MEMORY_ENGINE.md), the active [fixed-memory engine tasks](../openspec/changes/fixed-memory-engine/tasks.md), and the applicable scope in [CURRENT_WORK](Runtime/CURRENT_WORK.md). Source entry points are `src/main.cpp`, `OledScreen.h`, and `include/ContentEngine/`. The domain-to-manager mappings below describe the retained legacy runtime; they are not the engine ownership map. Browser work follows its separately declared current scope.

# Agent context map

Deterministic documentation loading per domain. **Before implementation:** detect domain → load required docs → write a short context summary → proceed.

Authority order: [Authority/README.md](Authority/README.md).

Load runtime context in bounded form; these files are long journals and must not be full-read by default:

- [Runtime/PROJECT_STATE.md](Runtime/PROJECT_STATE.md) — read the newest status entry at the top; deeper branch/OpenSpec/blocker sections are historical and may be stale. Verify branch from Git; identify active OpenSpec from the user-approved task and its current `tasks.md`.
- [Runtime/CURRENT_WORK.md](Runtime/CURRENT_WORK.md) — inspect scope declarations under `## Now implementing`; reconcile against the user-approved task and its active OpenSpec `tasks.md`. Do not implement outside applicable scope; clarify conflicts. Search older history only for specific evidence.
- [Runtime/ROADMAP.md](Runtime/ROADMAP.md) — optional; never sole authority for implementation.
- [DECISION_LOG.md](DECISION_LOG.md) — search relevant decisions; never full-read.
- [Authority/PROJECT_INTENT.md](Authority/PROJECT_INTENT.md) and [Authority/ARCHITECTURE_RULES.md](Authority/ARCHITECTURE_RULES.md) — load for coding.
- [Plans/runtime_process_building_blocks_overview.md](Plans/runtime_process_building_blocks_overview.md) — firmware orientation to skim early; not authority.

Older runtime journal entries remain searchable in place; extracted historical scope records live under [Runtime/archive/](Runtime/archive/). Search/open history only for a specific question.
Historical plans and domain journals elsewhere remain searchable; open them only to answer a specific question. “Required” means authoritative when relevant, not “read every listed file in full”; use headings, targeted search, and bounded windows.

---

## OpenSpec / timeline governance

**Required**

- [Authority/DELIVERY_RULES.md](Authority/DELIVERY_RULES.md) — commands, locked milestone order, hard guards, verification matrix
- [Runtime/PROJECT_STATE.md](Runtime/PROJECT_STATE.md) — bounded newest-entry read only; use Git for branch and the approved task/current OpenSpec for active scope.
- [Runtime/CURRENT_WORK.md](Runtime/CURRENT_WORK.md) — **implementation scope**
- `openspec/changes/<active-name>/tasks.md` for the change you implement

**Optional**

- [plans/openspec_integration_overview.md](Plans/openspec_integration_overview.md)
- `openspec/specs/` for archived normative behavior
- `.cursor/rules/OpenSpec-Workflow.mdc`

**Avoid**

- Treating `OpenSpec-Workflow.mdc` archive laundry lists as the active work queue — use PROJECT_STATE
- Starting D13 / `jam-recording` without JamRecorder + M10 (parked: `archive/20260617-parked-jam-recording-d13/`)
- Copying [LOOP_MIDI_STORAGE_AND_VALIDATION.md](Guides/LOOP_MIDI_STORAGE_AND_VALIDATION.md) into new proposal text — cite and link

---

## Recording (capture / record pass)

**Required**

- [Guides/LOOP_MIDI_STORAGE_AND_VALIDATION.md](Guides/LOOP_MIDI_STORAGE_AND_VALIDATION.md) — capture/stop/undo; published `LoopSnapshot` membership hand-off (`handoffLiveRecordProgressToCommittedPass`)
- [Guides/OVERDUB_OVERLAP_RESOLVE_NOTE_EVALUATIONS.md](Guides/OVERDUB_OVERLAP_RESOLVE_NOTE_EVALUATIONS.md) — overdub overlap candidate / classify / resolve / seal; `from=snapshot` source-view trusts published membership (no consumer omit heal)
- [Guides/OVERDUB_LEDGER_NOTE_EVALUATIONS.md](Guides/OVERDUB_LEDGER_NOTE_EVALUATIONS.md) — open ledger identities vs source-view covering identities
- [plans/record_overdub_memory_display_timeline_enhancement.md](Plans/record_overdub_memory_display_timeline_enhancement.md)
- [plans/overdub_lifecycle_representation_authority.md](Plans/overdub_lifecycle_representation_authority.md) — overdub wrap consume/seal/rebuild authority
- [plans/overdub_wrap_crossing_hold_head_consume_bugfix.md](Plans/overdub_wrap_crossing_hold_head_consume_bugfix.md) — wrap-shaped off consumes `[S, L) ∪ [0, E)` as one hold (shipped; HITL [`155450`](../../captures/session_20260817_155450.log))
- `openspec/specs/timeline-epochs/` (if present)
- `Track`, `Loop`, `LoopEventStore` headers
- [plans/loop_event_sourced_resolution_architecture.md](Plans/loop_event_sourced_resolution_architecture.md) — DEC-037 `LoopContentResolution` (native prototype; materialize stays until gates)

**Optional**

- [Guides/HOST_MIDI_AUTOMATION_BASELINE.md](Guides/HOST_MIDI_AUTOMATION_BASELINE.md)
- `.cursor/rules/HITL-Test-Flow.mdc`

**Avoid (unless bisecting history)**

- Pre-passes migration plans in `Plans/archive/refinements/`
- Phase 3 jam capture specs (not implemented)

---

## Playback

**Required**

- [Authority/Architecture/RuntimeArchitecture.md](Authority/Architecture/RuntimeArchitecture.md) — layers and revision chain
- [Authority/Architecture/Playback.md](Authority/Architecture/Playback.md)
- [Authority/Architecture/Snapshots.md](Authority/Architecture/Snapshots.md) — `LoopSnapshot` source: representation, construction, publication, consumers
- [Authority/Architecture/DerivedViews.md](Authority/Architecture/DerivedViews.md) — derived-representation owner table (playback + display + analyze + LEDs)
- [Guides/LOOP_MIDI_STORAGE_AND_VALIDATION.md](Guides/LOOP_MIDI_STORAGE_AND_VALIDATION.md) — materialize / merge paths
- [Guides/OVERDUB_LEDGER_NOTE_EVALUATIONS.md](Guides/OVERDUB_LEDGER_NOTE_EVALUATIONS.md) — open ledger identities, catch-up vs clock, wrap exclusion
- `TrackManager`, `LoopPasses` materialize APIs
- [plans/loop_event_sourced_resolution_architecture.md](Plans/loop_event_sourced_resolution_architecture.md) — DEC-037; do not treat `materializeToEventVector` as the long-term playback owner
- [plans/consumer_window_budget_ownership_architecture.md](Plans/consumer_window_budget_ownership_architecture.md) — per-consumer horizon/budget; `kMaxDetailedWindowBars` must not govern overdub source/hold; no WindowManager
- [plans/overdub_participant_loop_content_architecture.md](Plans/overdub_participant_loop_content_architecture.md) — overdub participants from notes present at tick `S`; `PresentNote` C++ type; NOTE_EDIT overlap sibling (selected/mover LinearSpan); not MIDI send / mute; Phase 1–2a HITL; Phase 3 note-on occupy from present-at-S (device HITL open); hydrate firmware not authorized
- [plans/playback_gather_lcr_consume_enhancement.md](Plans/playback_gather_lcr_consume_enhancement.md) — Stage 1 hooks on device; 2-bar gather not the 64-bar overdub stall
- [Authority/Architecture/ExecutionBounds.md](Authority/Architecture/ExecutionBounds.md) — interval-path bound class inventory (DEC-043)
- [plans/runtime_scheduling_admission_model_architecture.md](Plans/runtime_scheduling_admission_model_architecture.md) — MIDI Input Gap is interval/contention; per-event lateness is product correctness when hooked

**Optional**

- `openspec/specs/timeline-passes/`
- [Guides/NOTE_WRAPPING_LOGIC.md](Guides/NOTE_WRAPPING_LOGIC.md)

**Avoid**

- Display-only wrap docs as sole source for playback timing

---

## Persistence (Current workspace / Sets / SD)

**Required**

- [Authority/ARCHITECTURE_RULES.md](Authority/ARCHITECTURE_RULES.md) — StorageManager ownership
- [Authority/Architecture/ExecutionBounds.md](Authority/Architecture/ExecutionBounds.md) — deferred-save bound class (DEC-043)
- [Guides/RUNTIME_STORAGE_AND_PERSISTENCE.md](Guides/RUNTIME_STORAGE_AND_PERSISTENCE.md) — unified RAM + SD model; continuous persistence proposal
- [Guides/DEFERRED_RUNTIME_PERSISTENCE.md](Guides/DEFERRED_RUNTIME_PERSISTENCE.md)
- Active OpenSpec: `set-revision-persistence/`, `workspace-session-persistence/` (check `tasks.md`). Archived: `loop-content-history-persistence` (DEC-035 Layer A, 2026-08-14)
- [plans/loop_layer_history_persistence_architecture.md](Plans/loop_layer_history_persistence_architecture.md)
- [plans/set_revision_persistence_handoff.md](Plans/set_revision_persistence_handoff.md)

**Optional**

- [plans/workspace_session_persistence_handoff.md](Plans/workspace_session_persistence_handoff.md)
- `StorageManager.h`, `SetBrowserOverlayPolicy.h`

**Avoid**

- Legacy SavedSet-only plans superseded by revision model
- UI mock plans without storage spec cross-check

---

## Display

**Required**

- [Authority/Architecture/RuntimeArchitecture.md](Authority/Architecture/RuntimeArchitecture.md)
- [Authority/Architecture/Display.md](Authority/Architecture/Display.md)
- [Authority/Architecture/DerivedViews.md](Authority/Architecture/DerivedViews.md) — representation vs interval
- [Authority/Architecture/ExecutionBounds.md](Authority/Architecture/ExecutionBounds.md) — display resolve/draw bound class (DEC-043)
- [Guides/control-surface/Display.md](Guides/control-surface/Display.md)
- [Guides/ENGINE_UI_UX_GUIDE.md](Guides/ENGINE_UI_UX_GUIDE.md) — the engine's screen, windows, hints, button roles and the mockup-first workflow
- [Guides/ENGINE_TIMING.md](Guides/ENGINE_TIMING.md) — the engine's timing budgets (g = 810 µs grain), device measurements and the `!ENGINE take` timing rows
- [Authority/ARCHITECTURE_RULES.md](Authority/ARCHITECTURE_RULES.md) — DisplayManager ownership
- `DisplayManager` for draw entry points

**Optional**

- `openspec/changes/archive/2026-12-20-long-loop-piano-roll-window/`
- `openspec/changes/archive/2026-12-20-save-status-display/`
- [plans/record_overdub_memory_display_timeline_enhancement.md](Plans/record_overdub_memory_display_timeline_enhancement.md) (display section)

**Avoid**

- Using `docs/Plans/*display*.plan.md` from 2025 as authority over current `DisplayManager` behavior

---

## Storage schema (loop slots / passes / chunks)

**Required**

- [Guides/LOOP_MIDI_STORAGE_AND_VALIDATION.md](Guides/LOOP_MIDI_STORAGE_AND_VALIDATION.md)
- `StorageLoopIo`, `LoopEventStore`
- `openspec/specs/timeline-passes/` when touching edit passes

**Optional**

- [Guides/DEFERRED_RUNTIME_PERSISTENCE.md](Guides/DEFERRED_RUNTIME_PERSISTENCE.md)
- Archived `pool-budget`, `loop-ownership-hardening` specs

**Avoid**

- v2/v3 migration summaries in `Plans/archive/refinements/` (historical; verify against code)

---

## Undo

**Required**

- [Guides/LOOP_MIDI_STORAGE_AND_VALIDATION.md](Guides/LOOP_MIDI_STORAGE_AND_VALIDATION.md) — undo routing
- `TrackUndo.cpp`, `EditManager` session undo
- `openspec/specs/note-edit-session-undo/` (if touching edit undo)

**Optional**

- [plans/reduce_undo_and_lazy_loop_b89758a6.plan.md](Plans/reduce_undo_and_lazy_loop_b89758a6.plan.md) (historical)

**Avoid**

- Assuming global undo depth without reading `PREFERRED_UNDO_DEPTH` / `trimGlobalUndoStackForMemory`

---

## Input (MIDI buttons / GPIO / faders)

**Required**

- [Guides/CODE_STRUCTURE.md](Guides/CODE_STRUCTURE.md)
- [Guides/MIDI_CONFIG_GUIDE.md](Guides/MIDI_CONFIG_GUIDE.md)
- Relevant control-surface row guide under [Guides/control-surface/](Guides/control-surface/)
- NOTE_EDIT motorized faders: [Guides/DROID_MOTORFADER_PITCHBEND.md](Guides/DROID_MOTORFADER_PITCHBEND.md)

**Optional**

- `MidiButtonActions.cpp`, `GpioButtonManager.cpp`
- Row-specific OpenSpec (e.g. `loop-slot-buttons`)

**Avoid**

- Duplicating gesture tables from README without checking `MidiButtonConfig.cpp`

---

## Timing / clock

**Required**

- `ClockManager`
- [Authority/ARCHITECTURE_RULES.md](Authority/ARCHITECTURE_RULES.md)
- [Authority/Architecture/ExecutionBounds.md](Authority/Architecture/ExecutionBounds.md) — clock dispatch is on the interval path (DEC-043)

**Optional**

- [Guides/jam-bar-step-phases.md](Guides/jam-bar-step-phases.md)
- BPM display plans (display-only)

**Avoid**

- DAW sync compensation notes in README as firmware clock bug hypotheses

---

## Note edit

**Required**

- [Guides/MOVE_NOTE_LOGIC.md](Guides/MOVE_NOTE_LOGIC.md) — current geometry / participation / leave-restore / commit workflow (exit persists parked Visible `currentSpan` ≠ `committedSpan`; apply-owned is fallback when that build is empty)
- [Guides/OVERDUB_OVERLAP_RESOLVE_NOTE_EVALUATIONS.md](Guides/OVERDUB_OVERLAP_RESOLVE_NOTE_EVALUATIONS.md) — `resolveConstrainedGeometry` / classify / pending (shared with overdub)
- [Guides/LOOP_MIDI_STORAGE_AND_VALIDATION.md](Guides/LOOP_MIDI_STORAGE_AND_VALIDATION.md)
- `EditManager`, `NoteGeometryResolver`, `NoteEditCurrentState`, `ControlSurfaceManager`, `EditStates/`
- [NAMING.md](Authority/NAMING.md)
- `.cursor/rules/HITL-Edit-Test-Flow.mdc`
- DEC-029 / DEC-030 in [DECISION_LOG.md](DECISION_LOG.md)

**Optional**

- [plans/note_edit_resolver_authority_contracts_refinement.md](Plans/note_edit_resolver_authority_contracts_refinement.md) — **complete** (DEC-029/030; §12 R1–R5)
- `openspec/specs/edit-session-action-geometry/`
- `openspec/specs/note-edit-modification-session/`
- `openspec/specs/note-edit-current-state/` — archived change [`2026-08-08-note-edit-current-state`](../../openspec/changes/archive/2026-08-08-note-edit-current-state/)
- Overlap BUG archives under `openspec/changes/archive/`

**Avoid**

- Treating Focus `changedOverlapNoteIds` as authority (removed — DEC-030 / §11 step 5.5)
- Pre-`NoteEditCurrentState` overlap docs that infer session semantics from live store alone
- Imperative `findOverlaps` / restore-first chains as the live geometry engine
- Treating NOTE_EDIT exit as display-only, or treating `applyOwnedEditPassRows` as unused on close — when current-state/focus built no rows, those rows are committed (not discarded)

---

## Loop edit (start / length / jam region)

**Required**

- [Guides/LOOP_START_EDITING.md](Guides/LOOP_START_EDITING.md)
- [Guides/jam-bar-step-phases.md](Guides/jam-bar-step-phases.md)
- `LoopEditManager`, jam fields on `Track`

**Optional**

- [Guides/control-surface/Bars-and-16ths.md](Guides/control-surface/Bars-and-16ths.md)

---

## Clip / slot management (multi-loop)

**Required**

- [Guides/control-surface/Loops.md](Guides/control-surface/Loops.md)
- `SlotStateMachine`, `TrackManager` slot APIs
- `openspec/specs/multi-loop-slots/` (if present)

**Optional**

- [plans/phase-3-multi-loop.md](Plans/phase-3-multi-loop.md) — roadmap only

**Avoid**

- Treating Phase 3 jam **capture** as shipped

---

## Export / import (Set revision / workspace)

**Required**

- Active OpenSpec under `set-revision-persistence`, `workspace-session-persistence`
- [plans/set_revision_persistence_handoff.md](Plans/set_revision_persistence_handoff.md)
- `RevisionLoadPolicy`, catalog types in `include/`

**Optional**

- [plans/set_revision_persistence_architecture_enhancement.md](Plans/set_revision_persistence_architecture_enhancement.md)

---

## HITL (hardware-in-the-loop verification)

**Required**

- [Authority/Architecture/HITL_ARCHITECTURE.md](Authority/Architecture/HITL_ARCHITECTURE.md) — layering, single-owner rules, execution layers (managed capture, legacy baseline, wrappers)
- [Guides/HITL_TEST_SCENARIOS.md](Guides/HITL_TEST_SCENARIOS.md) — presets, scenarios, stimuli, interruption fixture, content parity
- [Guides/HITL_CONTENT_VERIFICATION.md](Guides/HITL_CONTENT_VERIFICATION.md) — what content verification proves; `content-review.json`; expected residuals
- [Guides/HOST_MIDI_AUTOMATION_BASELINE.md](Guides/HOST_MIDI_AUTOMATION_BASELINE.md) — legacy baseline invocation
- `.cursor/rules/HITL-Test-Flow.mdc`, `.cursor/rules/HITL-Edit-Test-Flow.mdc` — authoritative entry points and pass criteria
- Skill `hitl-content-verification` — executable recipe (device prep, capture, evidence, recovery)

**Avoid**

- Executing a captured `command.json` as an entry point (it is the interruption wrapper's inner argv)
- Mixing capture owners (`--serial-port` together with the managed capture default)

---

## Agent procedure

1. **Detect domain** from user request and touched file paths (`rg` / semantic search).
2. Run [decision ladder](Authority/ARCHITECTURE_RULES.md#progress-bias-and-decision-ladder) — default **implement** unless [formal trigger](ARCHITECTURE_REASSESSMENT.md#formal-triggers).
3. **Load required docs** for that domain (+ PROJECT_STATE, CURRENT_WORK).
4. **Brief context summary** (owner, change, tests) — full [PREFLIGHT](Templates/PREFLIGHT.md) only if triggered.
5. **Implement** — propose path and confidence when alternatives exist; do not stop on vagueness alone.
