> **Runtime applicability (2026-11-08):** the fixed-memory content ownership transfer was accepted in [DEC-252 — fixed pages, immutable runs and versioned manifests](../DECISION_LOG.md#dec-252--one-bounded-content-engine-direct-cutover-to-fixed-pages-immutable-runs-and-versioned-manifests), with subsequent storage and loop-window amendments in the decision log and [engine OpenSpec](../../openspec/changes/fixed-memory-engine/design.md). The manager ownership table and legacy API examples below apply to the retained legacy runtime. Use the [engine guide](../Guides/FIXED_MEMORY_ENGINE.md#engine-structure-and-limits) to navigate the engine's implemented owners; general intent, ownership discipline and execution-bound rules still apply. This note records the accepted transfer, without authorizing another architecture change.

# Architecture rules

Contract for agents and humans: who owns what, how modules are named, what is forbidden, and when a new abstraction is justified.

Authority: subordinate to [PROJECT_INTENT.md](PROJECT_INTENT.md); overrides guides, plans, and ad-hoc code patterns.

Module naming reference: [Guides/CODE_STRUCTURE.md](../Guides/CODE_STRUCTURE.md). Domain vocabulary: [NAMING.md](NAMING.md).

**Runtime data flow** (storage → representations → interval → consumers): [Architecture/RuntimeArchitecture.md](Architecture/RuntimeArchitecture.md).

**Runtime execution bounds** (interval path, bound class, owner inventory): [Architecture/ExecutionBounds.md](Architecture/ExecutionBounds.md).

**Default:** [continue implementation](#progress-bias-and-decision-ladder). Governance detects **structural** change — not approval for normal extension work.

---

## Progress bias and decision ladder

### Principle

**Continue implementation** unless a [formal reassessment trigger](../ARCHITECTURE_REASSESSMENT.md#formal-triggers) fires. Assume **extension before redesign**.

Do **not** stop merely because architecture feels unclear, multiple solutions exist, code seems old, or helper duplication is *suspected*. Instead: propose the preferred path, state confidence, implement.

### Decision ladder (every task)

| Step | Question | Action |
|------|----------|--------|
| 1 | **Existing owner?** | **Extend** — add method/state on owner |
| 2 | **Existing extension point?** | **Reuse** — Actions, EditState, policy, spec’d API |
| 3 | **Historical decision applies?** | **Follow** — [DECISION_LOG.md](../DECISION_LOG.md); supersede only via reassessment |
| 4 | **[Formal trigger](../ARCHITECTURE_REASSESSMENT.md#formal-triggers) fired?** | **Reassess** — pause; max [one reassessment per session](../ARCHITECTURE_REASSESSMENT.md#session-limit) |
| 5 | Otherwise | **Implement** |

Lightweight checks (PROJECT_STATE, CURRENT_WORK, skim DECISION_LOG) are **not** stops — they inform the ladder.

---

## Ownership rules

### Runtime working sets are role-owned, and memory scales with active roles

Derived runtime views, capture companion storage and bounded canonical working content are owned by an
**active runtime role**, not permanently by a loop slot. Inactive slots retain descriptors, bounded metadata
and a capped envelope only. Working sets are **window-sized** (a slot's resident cost must not depend on its
loop length), leased on activation or admission under a generation-qualified identity, reused across slots,
and released when no live owner remains. Capacity is derived from measurement, never asserted.

The whole-setup term is **Playhead-scheduled MVCC** ([NAMING.md](../NAMING.md)); the stage shape is a
**Pipeline of role-owned stages** with declared cost and deadline. The binding invariants and the staged plan
live in `openspec/changes/archive/2026-12-20-runtime-working-set-ownership/`.

**Epoch lease, structurally.** A working set's identity is `owner + generation + role`; release is by
identity, and a release whose generation does not match is a **rejected, reported no-op**, so a late
cleanup cannot touch recycled storage. Every resident store declares its class, cardinality, cap and
eviction policy.

**Readiness, structurally.** After a recording, overdub or edit changes content at a tick, an updated
immutable state must be ready by the time the playhead moves over that tick again, and a missed deadline
keeps the **previous** version authoritative for that pass. Contract and deadline semantics:
[Architecture/IntervalProjection.md](Architecture/IntervalProjection.md) § Readiness deadline; construction
and publication: [Architecture/Snapshots.md](Architecture/Snapshots.md).

Corollary: a capacity claim that scales with recorded-slot count is a defect, not a tuning problem. A second
authority for "which slot is active" is a defect (`activeLoopIndex` owns it).

Each row is the **single owner** for lifecycle and mutation of that scope. Callers request operations through the owner; they do not reach into peer internals.

| Scope | Owner | Owns | Does not own |
|-------|-------|------|--------------|
| **Track** | `Track` | 8 loop slots, per-slot MIDI (`Loop`, `LoopPasses`, `LoopEventStore`), jam region ticks, slot playback/record state, note cache invalidation | Global transport mode, SD I/O, display pixels, button gesture detection |
| **TrackManager** | `TrackManager` | Track array, selected track, record/play/overdub orchestration, quantized slot switching, `updateAllTracks(currentTick)` | Loop MIDI storage schema, undo snapshot format, overlay UI layout |
| **StorageManager** | `StorageManager` | SD serialization, deferred save FSM, Current workspace, Set revision catalog, load/save overlay **policy hooks** (`SetBrowserOverlayPolicy`) | Live loop mutation during capture, transport timing, piano-roll rendering |
| **ClockManager** | `ClockManager` | 192 PPQN tick, MIDI clock in/out, internal fallback, bar/beat derivation | Track record arm logic, edit session state |
| **Display** | `DisplayManager` | OLED/LCD draw calls, piano roll layout, track strip, load/save overlay **presentation** | Business decisions (what to save, when to commit a pass); reads state via getters |
| **UI state (global mode)** | `LooperStateManager` | `LooperState` enum (idle/record/play/overdub/edit/settings), edit overlay context, load/save overlay active flag, quantized transition queue | Per-track slot data, MIDI event storage |
| **Note edit session** | `EditManager` + `ControlSurfaceManager` | Live `EditSession`, `NoteEditSession.store`, focus/overlap notes, `EditStates/*` FSM; hardware Input/Outbound on `ControlSurfaceManager` | Committed `editPass` rows (owned by `Loop` until `saveNoteEditPass` / `closeNoteEditPass`) |
| **Undo (global)** | `TrackUndo` on each `Track` | Capture-pass undo, note-edit-pass undo, clear/loop-start snapshots | In-session edit undo stack inside `EditManager` |
| **Persistence admission** | `StorageManager::requestDeferredSaveState` + idle drain in `main.cpp` | When and how Current workspace hits SD | Hot-path record/overdub stop (no full validate on stop) |
| **Input (MIDI buttons)** | `MidiButtonManager` → `MidiButtonProcessor` + `MidiButtonActions` | Gesture detection and action dispatch | Direct `Track` field mutation outside action paths |
| **Input (GPIO)** | `GpioButtonManager` (when wired) | Same action vocabulary as MIDI buttons | Parallel duplicate action implementations |
| **LED feedback** | `MidiLedManager` | Controller LED updates from track/slot/transport state | Display rendering |

**Cross-cutting:** `MidiHandler` routes MIDI I/O; it does not own domain state. `main.cpp` wires update order (clock → tracks → display → deferred save).

Ownership is **not frozen** — it may evolve via the [Ownership transfer protocol](#ownership-transfer-protocol) below. Adapters and shadow owners are not a shortcut around that protocol.

---

## Execution bound rules

Ownership answers *who* mutates state. **Bound class** answers *how much work* an owner may do on the **interval path** (work between consecutive `handleMidiInput()` entries).

Maintained inventory and class definitions: [Architecture/ExecutionBounds.md](Architecture/ExecutionBounds.md). Vocabulary: [NAMING.md](NAMING.md) § Timing-critical MIDI Input. Decision: [DEC-043](../DECISION_LOG.md#dec-043-execution-bound-class-is-a-gated-architectural-property).

| Rule | Meaning |
|------|---------|
| **Declare** | An owner that executes on the interval path must have a declared bound class in [ExecutionBounds.md](Architecture/ExecutionBounds.md). |
| **Structural or empirical+policy** | Only **structurally bounded** units, or **empirically bounded** units with an explicit overrun guard and failure policy, may be treated as timing guarantees. |
| **No new unbounded owners** | Adding or extending an **unbounded** owner on the interval path is a design session — same weight as an ownership or state-transition change. |
| **Local budget ≠ structural bound** | A µs budget checked *between* steps does not bound an indivisible step. |
| **No scheduling class** | Do not introduce `RuntimeWorkBudget::admit(WorkClass)` or a new Manager for scheduling. `DeferredJobScheduler` remains the non-realtime load-frame owner (DEC-027). |

Bound class is **not frozen**. Reclassify a row in the same commit as the firmware that enforces the new class. Interval reservation is **not authorized** by these rules.

---

## Ownership transfer protocol

Strict ownership prevents drift; **controlled transfer** prevents freeze-by-workaround (permanent adapters, duplicated state, shadow Managers).

### When transfer is allowed

Ownership changes **only** through all of:

| Gate | Artifact |
|------|----------|
| **Architecture reassessment** | [ARCHITECTURE_REASSESSMENT.md](../ARCHITECTURE_REASSESSMENT.md) — problem, alternatives, migration, recommendation |
| **Migration plan** | OpenSpec `design.md` and/or `tasks.md` slice, or handoff section with explicit steps |
| **Compatibility layer** | Documented temporary delegation or adapter (see [Compatibility rules](#compatibility-rules)) |
| **Removal schedule** | Defined removal trigger — date, milestone, or task ID when compat code goes away |
| **User approval** | Human confirms before production implementation |
| **DECISION_LOG** | Structured entry (`DEC-###`); supersede old owner row in prose if scope moved |

**No transfer** from: OpenSpec `tasks.md` alone, chat agreement, or “temporary” stubs without removal trigger.

### Required proposal

When changing ownership, complete [OWNERSHIP_TRANSFER.md](../Templates/OWNERSHIP_TRANSFER.md) or include in reassessment output:

| Field | Content |
|-------|---------|
| **Current owner** | Module/class today |
| **Target owner** | Module/class after transfer |
| **Reason** | Why extension on current owner failed |
| **Migration strategy** | Phased steps; callers updated in which order |
| **Temporary compatibility** | Adapter/delegation/shim — or “none” |
| **Removal trigger** | When compat is deleted (task, milestone, max lifetime) |
| **Validation approach** | Native tests, HITL, overlay manual — per slice |

### Migration rules

| Allowed | Forbidden |
|---------|-----------|
| Temporary delegation (target calls owner until callers migrated) | Parallel **permanent** ownership of same mutable state |
| Temporary adapters at module boundaries | Duplicated state (second dirty flag, second overlay index, second pass timeline) |
| Versioned migration (SD format bump with read-old/write-new) | Silent reassignment (code moves without doc + log) |
| Feature flag or compat API with **removal trigger** | “Temporary” Manager that becomes de facto owner |

### Compatibility rules

Any temporary compatibility layer **must** document:

| Field | Example |
|-------|---------|
| **Creation date** | 2026-06-29 |
| **Removal condition** | “Delete when `set-revision-persistence` task 4.2 ships” |
| **Maximum lifetime** | “2 sessions” or “one OpenSpec archive” — not open-ended |

Compat code lives in the **target owner** or a single named `*Compat` type in the same PR scope — not scattered helpers.

### Agent rule (before introducing ownership)

1. **Search existing owner** — [ownership table](#ownership-rules), `rg` for mutations on the scope  
2. **Search extension points** — Actions, policy, EditState, public method on owner  
3. **Search migration options** — delegation vs move vs versioned SD  
4. If transfer needed → reassessment + [OWNERSHIP_TRANSFER.md](../Templates/OWNERSHIP_TRANSFER.md) → approval → implement  
5. If extending current owner suffices → document in PREFLIGHT; no transfer proposal  

Do **not** add permanent adapters, shadow Managers, or duplicate fields to avoid reassessment.

---

## Naming as architecture

Naming is a **first-class architectural concern** — not a coding-style preference. Vocabulary communicates responsibilities and prevents drift across modules, docs, and OpenSpec.

**Canonical vocabulary:** [NAMING.md](NAMING.md) — concept boundaries, domain terms, verb conventions, migration policy, and review checklist.

**Suffix rules** below are summarized; full table lives in NAMING.md § Module suffix vocabulary.

---

## Naming rules (suffix meaning)

Use these suffixes consistently. Do not invent parallel nouns (`Service`, `Facade`, `Helper`) without architecture review.

| Suffix | Meaning in this repo | Examples |
|--------|----------------------|----------|
| **Manager** | Owns a domain or coordinates subcomponents over a lifecycle | `TrackManager`, `ClockManager`, `DisplayManager`, `StorageManager` |
| **Controller** | *Not used as a class suffix today.* Prefer **Manager** or **Handler**. | — |
| **Handler** | Receives events and routes or processes them (often single-purpose) | `MidiHandler`, `BarStepButtonHandler` |
| **Processor** | Transforms raw input into detected events (stateless or thin state) | `MidiButtonProcessor`, `MidiFaderProcessor` |
| **Action** / **Actions** | Executes a domain operation in response to a detected gesture or fader move | `MidiButtonActions`, `MidiFaderActions` |
| **State** | FSM state object or small state machine (UI/edit), not global app mode | `EditNoteState`, `SlotStateMachine`, `ClockSourceStateMachine` |
| **Repository** | *Not used.* Persistence is `StorageManager` + `StorageLoopIo`; in-memory timeline is `Loop` / `LoopPasses`. | Do not introduce `*Repository` without review. |

Global app mode uses the enum name **`LooperState`**; the manager class is **`LooperStateManager`** — do not conflate them.

---

## Forbidden patterns

| Pattern | Why forbidden | Instead |
|---------|---------------|---------|
| **Duplicated ownership** | Two modules mutating the same slot/loop/pass field | Route through owner, or [ownership transfer protocol](#ownership-transfer-protocol) |
| **Permanent adapter / shadow owner** | “Temporary” layer that never leaves | Transfer protocol + removal trigger, or extend existing owner |
| **Helper extraction without justification** | Sprawl of `*Utils` that hide ownership moves | Extend the owner or use an existing util (`NoteUtils`, `LoopStopFinalize`) |
| **Persistence side effects on hot paths** | Record/overdub stop must stay bounded | `requestDeferredSaveState`; drain in idle — see [LOOP_MIDI_STORAGE_AND_VALIDATION.md](../Guides/LOOP_MIDI_STORAGE_AND_VALIDATION.md) |
| **Display writes from business logic** | Couples timing to SSD1322 | Set flags/getters; `DisplayManager` reads in `update()` |
| **Direct cross-manager mutation** | e.g. `MidiButtonActions` writing `StorageManager` private statics without API | Call public `StorageManager` / policy methods |
| **Full flatten on stop** | Breaks pool-budget and stop-path latency | `finalizeLoopAtStop`, `mergeActiveCapturePasses`, `LoopPasses::materialize` for read paths |
| **Shallow undo snapshots** | Corrupts chunk-backed storage | `shareForSnapshot()` + `restoreFromSnapshot` always `cloneShared()` |
| **New top-level domain nouns** | Naming drift | Reuse vocabulary in [NAMING.md](NAMING.md); ask user if no fit |
| **New unbounded owner on the interval path** | Hidden stalls between `handleMidiInput()` entries | Bound or convert to a resumable unit first; design session if the work stays unbounded — [ExecutionBounds.md](Architecture/ExecutionBounds.md) |

---

## New abstraction checklist

Before adding a class, module, or free function file, answer:

| Question | Pass criteria |
|----------|---------------|
| **Existing owner?** | Identified; change is a method or nested type on that owner |
| **Extension point available?** | `Actions`, `EditStates`, policy class, or OpenSpec spec delta — not a parallel pipeline |
| **State duplicated?** | No second copy of tick, slot index, overlay mode, or pass timeline |
| **Lifecycle impact?** | Entry/exit documented; no hidden transition on unrelated call paths |
| **Test impact?** | Native test or HITL scenario identified; `pio test -e native` for logic |

If answers are clear and **no** [formal trigger](../ARCHITECTURE_REASSESSMENT.md#formal-triggers) fired → implement (brief preflight inline is enough).

If a formal trigger fired or ownership is ambiguous → [PREFLIGHT.md](../Templates/PREFLIGHT.md), [DECISION_REVIEW.md](../Templates/DECISION_REVIEW.md), [ARCHITECTURE_REASSESSMENT.md](../ARCHITECTURE_REASSESSMENT.md).

New architecture decisions **must** be recorded in [DECISION_LOG.md](../DECISION_LOG.md) (append; supersede — never delete).

---

## Storage and undo (non-negotiable)

Read before touching loop storage, stop paths, or undo: [Guides/LOOP_MIDI_STORAGE_AND_VALIDATION.md](../Guides/LOOP_MIDI_STORAGE_AND_VALIDATION.md).

Summary:

- **Stop path:** `finalizeLoopAtStop` + wrap window only — not full `validateAndCleanupMidiEvents`.
- **Undo routing:** While NOTE_EDIT active, `handleUndo` is session-gated (**E:** only — no **U:** fallthrough). While OVERDUBBING, the same gate uses the overdub session stack (no **U:** fallthrough). After exit, **U:** via global stack (`RecordPassAdded` / `OverdubPassAdded` / `NoteEditPassClosed` / `LoopBoundaryChange` / `ClearSlot` at cursor). One `OverdubPassAdded` after stop carries session wrap `passIds` (DEC-038 038.2). After reboot, `deriveContentUndoUnits` rebuilds that same unit from `overdubSessionIndex`. `NoteEditPassClosed` from `markCurrentEditBatchDurable` is **U:**-reachable only after NOTE_EDIT ends. Clear-slot undo uses `handleUndoClearTrack` when top entry is **ClearSlot**.
- **After flat edits:** `invalidateCaches()` on the owning `Track`.
