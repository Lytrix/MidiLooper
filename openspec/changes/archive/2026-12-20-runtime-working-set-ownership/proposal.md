> **Implementation handoff corrected 2026-09-23 (DEC-079).**
> [IMPLEMENTATION_CONTRACT.md](IMPLEMENTATION_CONTRACT.md) defines executable slices and dependencies.
> The first gate proves boot reservation removal, not the final memory law. Playback decoupling is owned
> by `windowed-playback-generation` (planning contract recorded, not implemented); S7/archive waits for
> that gate, S6 and the combined continuity acceptance below.

## Why

The target is **~60 recorded slots at up to 64 bars** (envelope: 8 tracks x 8 slots = 64). The
architecture cannot get there, and the recent arm failure is a symptom rather than the problem.

**The scaling law is wrong.** Runtime working state and whole-loop derived state are owned **per recorded
slot, for the slot's lifetime**, so the ~8 MB pool supports on the order of **four** resident slot
bundles while the library target is sixty:

| Per-slot resident | Where | Measured |
|---|---|---|
| `LoopPlaybackRuntime` working set (views, capture staging, companion owners, prepared pair) | `TrackPlaybackRuntime::runtimeBySlot_`, one per slot | **~845 KB** in one all-or-nothing `prewarmViews` chain; tagged total for one admitted slot ~1.47 MB |
| Whole-loop `VisualCache` + published snapshot root | per `Loop` (`publishedSnapshotBox_`) | ~2.6 MB of snapshot slabs for a loaded workspace, i.e. ~325 KB per loop |
| Capture/stop capacity (staging roles, stop jobs, transfer horizon) | per slot runtime | ~500 KB of the tagged total |

Direct evidence from this session: after a few arm attempts the pool held **two** `TagViewPrewarm`
bundles (1,430 KB) and the next arm could not fit its ~845 KB chain, so it exited arm entirely
(`#MEM_DENIED,op=record_start,reason=prewarm_failed`,
`#MEM_EXT_REFUSED,bytes=65536,tag=12`); and a loaded workspace already carried 83 snapshot slabs
(~2.6 MB) before any recording.

**The law must change from `recorded slots x whole-loop state` to `active roles x bounded window`.**

**The envelope has to be pinned, and this revision pins it.** The requirement is:

| Envelope | Value |
|---|---|
| Tracks | **8** today (`NUM_TRACKS = 8`), shown as banks of 8; the target is **bank switching to 16 MIDI channels** (F4) |
| Slots sounding per track | **1** today. The target is that slots behave as **virtual tracks** (16 MIDI channels x 8 slots) and can sound together whenever set active; a typical scenario may be 2 per track, but that is a working number, not a limit (F1) |
| Slots sounding simultaneously | **N, derived** -- the memory law must compute the largest N the budget supports and must **not preclude 16 / 32 / 48 / 64** sounding slots |
| Slots holding a **playback window lease** | up to **N sounding, derived from the budget** (8 today at one per track) |
| Slots holding the **live capture** role (record / overdub, resumable small-packet logic inside MIDI boundaries) | **1 per track** |
| Slots holding **deferred finalization** | **1 per interval** -- one *finalizing predecessor* alongside one *live successor*, concurrent holders on different tracks are budgeted independently; pinned to the interval's track+slot across a switch, and a second stop there is **accepted and scheduled** (DEC-078) |
| Slots holding the **interactive edit / undo / display** role | **1**, unless evidence requires more |
| **Transfer overlap** | measured and explicitly budgeted |
| Slots that may be selected or browsed | the whole library (~60 recorded) |
| Transport continuity | the looper **never stops playing** across track/slot switching, record/overdub start, or undo/redo, with no MIDI timing degradation |

So the resident set is **N playback-window leases plus each specialized role multiplied by its holder bound**, where N today is 8 (8 tracks x 1 slot) and the design must not bound it artificially. While the specialized roles may stay large, the lease that gets multiplied by N is what matters, and at today's cost:

```
32 x  845 KB  ~=  27 MB
32 x 1.47 MB  ~=  47 MB
```

against ~8 MB PSRAM if every one of those 32 were a full complex working set -- which is precisely why the
budget is **not** `32 x worst-case complex lease`. **Window sizing is a prerequisite, not a safeguard**: it
must make the *playback* lease both length-independent (a 64-bar slot costs what a 4-bar slot costs, with
playback crossing window boundaries seamlessly) and small enough that 32 of them fit, while specialized
roles are budgeted at their simultaneous holder counts. That is the difference between a feasible envelope and
pathological micro-optimization of every operation.

Three distinct quantities are still designed separately:

| Quantity | Value | Backed by |
|---|---|---|
| **Library residency** | ~60+ recorded slots | canonical metadata + persisted content |
| **Logical active slots** | **N playback** (derived; 8 today, must not preclude 16/32/48/64) + live capture per track + deferred finalization per admitted interval + interactive 1 | composable leases, one per role class |
| **Resident working-set leases** | must fit PSRAM | bounded, window-sized |

The third quantity is **per class**, and the constraint is:

```
fixed + N*P + Cmax*C + Dmax*D + Imax*I + Omax*O
      + canonical + roots + undo + visual + standby + reserve <= PSRAM budget
```

P/C/D/I are per-holder costs. Cmax/Dmax/Imax/Omax and current whole-root costs are explicit in the
[handoff budget](IMPLEMENTATION_CONTRACT.md#2-budget-cardinalities-and-transfer-overlap); a single-track
measurement cannot establish the device-wide envelope. **The plan's output is N** -- the largest sounding-slot count the budget supports, stated as a
capability (today 8 at one slot per track; the target is that 16 / 32 / 48 / 64 are reachable by policy
rather than blocked by memory).

Brownfield context:
[`docs/Runtime/CURRENT_WORK.md`](../../../../docs/Runtime/CURRENT_WORK.md),
[`docs/Authority/ARCHITECTURE_RULES.md`](../../../../docs/Authority/ARCHITECTURE_RULES.md) (ownership
transfer), `openspec/specs/playback-runtime-prewarm/spec.md` (the prewarm contract this re-scopes),
`openspec/specs/lazy-slot-hydration/spec.md` (closest precedent),
`openspec/specs/loop-event-pool-admission/spec.md` (canonical capacity).

## Name and scope

**The change id names the thesis, not the whole architecture.** `runtime-working-set-ownership` is the law whose
violation justifies the change -- recorded working state must not scale with recorded-slot count -- and it is
where the plan starts. The change also carries the stages that law forces: window-derived sizing (S2), the
work-item contract (S0.6), role transfer (S4b), immutable readiness at re-entry (S4c), the standby tier (S4d),
the visual tier (S4e) and persistence-backed canonical residency (S6). The architecture they collectively build
is **Playhead-scheduled MVCC** ([`docs/Authority/NAMING.md`](../../../../docs/Authority/NAMING.md)); the DEC is
[DEC-076](../../../../docs/DECISION_LOG.md).

This split is deliberate (decided 2026-09-18): a change id that named the architecture noun would have to be
re-derived whenever a stage is added, whereas the thesis is stable. Read the stage list in `tasks.md` for scope.

## The product requirement this exists for

> **Every user interaction is accepted.** A stop, a record/overdub start, a slot or track switch, an undo -- each
> is accepted the moment it is made. **When** it executes is the pipeline's decision: the playhead-scheduled MVCC
> pipeline resolves it against the playhead deadline and the earliest valid interval boundary. A busy owner may
> *delay* execution; it must never *reject* the interaction, and the user must never re-issue it.

Today a busy owner rejects. `TrackOverdubLifecycle.cpp` denies a stop when the finalization resources are busy
(`successor_stop_denied_capacity`, `reentryDecision("deny", ...)`), keeps the interval recording, and its own
comment states the consequence: *"A later stop request is admitted once the predecessor retires."* The re-press is
the defect this change removes (see `FALSIFICATION.md` F3). The architectural work below is what makes acceptance
unconditional: role-owned, window-sized, pre-provisioned working sets are what let an *accepted* interaction be
scheduled and executed instead of refused.

### End-to-end continuity acceptance

This change owns [Continuous runtime operation has one end-to-end acceptance contract](specs/runtime-working-set-ownership/spec.md#requirement-continuous-runtime-operation-has-one-end-to-end-acceptance-contract):
continuous play/record/overdub/undo/redo within a declared, verified workload, with explicit MIDI input/output
deadlines and no involuntary stop or unintended note interruption. Immediate interaction acceptance, audible-action
latency and publication freshness are separate claims. Physical MIDI serialization is accounted, not promised away.
The windowed sibling owns its publication and undo/redo handoff obligations and supplies evidence; this runtime
change owns capture/finalization and output-path dependency closure plus combined acceptance. Admission refusal
and fault recovery are not successful continuity outcomes. The envelope and numeric timing limits remain owed;
neither existing sequence/content passes nor completing the sibling alone proves the full goal.

## What Changes

- **Ownership rule.** Derived playback/capture working sets become **active-runtime-role owned**, not
  slot-lifetime owned. Inactive slots retain only canonical descriptors, loop/pass summary, persistence
  identity and location, and tiny browser metadata.
- **One uniform contract for resumable work items, and the new stages conform to it.** The tree already
  contains many small owners doing the same thing -- display cache rebuild, overlap/companion resolution,
  snapshot publication, persistence drain, session close, store rewrite, read cursors, the LCR device gate --
  and they have **independently converged on the same shape**: a `{Pending, Complete, Denied}` terminal trio
  (three headers already declare it), a `Phase` state machine, and a `required*GrainsUpperBound(...)` cost
  declaration. What they lack is a shared **identity** (`owner + generation + role`), a declared **deadline**,
  and one vocabulary, which is why the scheduler needs per-module glue. This change formalises the contract as
  header-only vocabulary and a convention, and requires **new** work items (windowed readiness, standby, visual
  envelope) to conform -- so the plan does not add a sixth variant. Retrofit of existing modules is
  opportunistic and explicitly out of scope here.
- **A two-level visual tier, reusing the display machinery already present.** Visual switching has the same
  problem as MIDI switching, and most of the answer exists: a **compact per-bar envelope** for *every* slot
  (the analogue of a pre-rendered waveform file -- ~64 B/slot, so all 64-128 slots cost ~8-16 KB, affordable
  unconditionally) plus a **capped rendered window** for slots that may be shown or switched to, reusing the
  existing bar-sliced resumable renderer (`rebuildVisualCacheIdleSlice`), the existing validity identity
  (`builtFromSnapshotIdentity` / `builtFromRevision`), the draw-source reuse keys, and the disconnected
  `TrackManager::prewarmSelectedDisplayVisualCache` hook as the entry point.
- **A bounded standby tier, scheduled against a deadline you already know.** When a recording stops, the
  loop's start tick is known, so the playhead's next arrival at every tick of that loop is known -- and the
  same is true after any mutation. Preparation can therefore be scheduled against a **known deadline** (up to a
  full loop away) instead of being urgent at the switch, and the existing deferred idle machinery is what runs
  it. The reusable artefact is a **small per-slot standby excerpt**: a pre-resolved, immutable window held for
  slots that may be switched to, so activation and queued switching need no preparation at the boundary.
  Sizing is real but not free: at the observed density (~72 events/bar, ~35 B/event) a 1-bar standby costs
  ~2.5 KB/slot (~148 KB for 60 slots), while at the representable ceiling (4,096 refs/bar) the same 1-bar
  window costs ~140 KB/slot (~8.4 MB for 60) -- so the tier is **byte-capped with eviction**, never
  "all slots unconditionally", and the window sweep decides how much of the library can be on standby.
- **Window size becomes configurable and must be swept.** Windows are bar-based today (2-bar merged playback
  window = 1,536 ticks), but **queued slot switching quantised at 1/16 or 1/32 beat for jamming** needs the
  inbound slot's immutable state ready at a ~16-31 ms boundary (12 and 6 ticks at 192 PPQN). Window size
  therefore trades resident bytes (how many slots can sound) against switch granularity against publication
  load -- the third is the one that can fail, so the size must be measured, not assumed.
- **The immutable-readiness guarantee becomes per-tick, not per-loop (F2, refined).** The invariant is:
  *after a recording, overdub or edit changes content at a tick, an updated **immutable** state must be ready
  by the time the current tick moves over that tick again.* Playback stays stable precisely because it is
  **only ever allowed to consume immutable events**. Today that immutable state is forced to be a whole loop,
  which conflicts with available memory -- and the codebase already carries a lot of machinery that bridges
  the gap as **resumable small deferred work inside MIDI boundaries**, which this change **reuses** rather
  than replaces. So a published root narrows to the **checkpoint authority for undo and save**, while the
  *playback* authority becomes the resident window/interval set, bounded by the lookahead and the affected
  intervals rather than by N whole loops. Removing the `N x whole-root` term is therefore a change of
  **unit and deadline**, not a new streaming subsystem.
- **Role tiers, not one "active".** `COLD` / `SELECTED` / `PREPARED-ACTIVE` / `CAPTURE-ACTIVE` /
  `DEFERRED`. **Plain UI selection must stay cheap**: it acquires cold metadata plus a bounded index or
  preview, never the playback/capture working set, so browsing 60 slots causes no allocation churn and
  selection latency does not depend on memory. "About to sound", arm, or an explicit preload is the cold
  admission boundary.
- **Window-derived lease sizing is on the critical path.** Capacities are derived from the resolved
  window instead of the 2048-event ceiling so a slot's cost is **independent of its loop length**, and the
  feasible resident cap is computed from PSRAM arithmetic rather than chosen as a policy guess.
- **Role classes with explicit cardinalities, and they are transferable.** Playback window leases scale with
  the envelope (N, derived from the budget); live capture is one **per track**; deferred finalization is one
  **per interval** and a second stop on the same track and slot is **accepted and scheduled**, never refused;
  interactive edit/undo/display is one per selected track+slot unless evidence requires more. A slot may hold
  several classes at once, and selecting another slot or track **transfers the relevant role quickly** without a
  transport stop. Classes are composable rather than one monolithic lease, so 32 playback slots do not each
  carry fields only one live operation uses.
- **Finalization is per interval; a second stop is accepted and scheduled (DEC-078).** Its sufficiency does
  **not** rest on the Teensy having one core -- the finalization job is resumable and retains ownership across
  many service turns, so another capture runs while it is alive. The rotation is: `STOP A` -> A's interval takes
  the finalization occupancy; switch to B and `START B` -> B takes the live-capture lease and records normally
  while A finalizes; A finishes -> releases; `STOP B` -> B takes that same occupancy. For a shared per-track finalization resource the overlap
  is **one finalizing predecessor + one live successor**, and a `STOP B` that arrives before A releases is
  **accepted at the edge**: B keeps recording/overdubbing with its interval intact, and the accepted stop
  executes exactly once after A releases, from **one** user request -- never a re-press. The bound is that
  track+slot's own single-instance resources (other track+slot pairs are independent), and the occupancy is
  pinned to the interval across an active-slot change. Only the pathological case (very short captures, or rapid
  punch-stop/start/stop) is constrained, and it costs a wait, not a refusal. The initial envelope prices independent tracks separately (handoff §2), but does
  **not** pre-provision a second simultaneous finalizer on one track; instead it counts `accepted_stop_finalizer_wait` as a
  **wait/retry** counter, so a second occupancy can be justified by evidence if real use shows frequent waits.
- **The looper never stops playing.** Track/slot switching, record/overdub start and undo/redo all happen
  while playback continues, so the pool must **pre-provision the inbound role before releasing the
  outbound one**, the switch itself must be allocation-free, and it must land on a MIDI boundary. The
  transfer overlap is what the transient headroom in the budget exists for.
- **Generation-qualified leases.** The unit is a `WorkingSetLease` whose identity is
  `slot + generation + role`; leases transfer and release by identity, and a late cleanup from a previous
  generation cannot release or mutate storage now owned by a newer generation. This is a first-class
  invariant, not an implementation detail.
- **Undo gets a two-tier cold policy.** Hot slots may retain snapshot-backed undo roots; cold slots retain only
  **compact logical undo descriptors** -- no `shared_ptr<LoopSnapshot>`, no slab ownership -- under a per-slot
  depth and a **device-wide cold-undo byte budget**, evicting the oldest cold entries first. Reactivation does
  not rebuild the stack: only the current musical state is prepared, and a historical state is reconstructed
  off-clock when an Undo/Redo actually asks for one, committing only after successful preparation
  (`undo_resource_denied` records the wait otherwise, with the descriptor left intact). Redo is preserved compactly and
  invalidated only by a new committed edit/capture, never by demotion. A descriptor says *which canonical state
  to select or reconstruct*, never which runtime root to resurrect.
- **Undo history gets an explicit cold policy (superseded by the two-tier policy above).** Undo/redo roots can hold snapshot residency alive after
  the runtime is released, so the plan cannot claim flat cold-slot memory until this is pinned. Candidate
  policies (see `design.md`): bounded global history budget, compaction to pass identities on demotion,
  sealing/dropping runtime undo on demotion, or evict-and-reconstruct. **This is a product-behaviour
  decision and is left open** rather than smuggled into memory cleanup.
- **Canonical residency is a separate gated phase.** Unloading cold canonical events and rehydrating from
  SD is a different authority boundary from derived/runtime ownership, and it changes the cold contract:
  before it a cold slot keeps its canonical events resident; after it persistence is the backing
  authority and only descriptors are resident. It stays in this change because the 60-slot target needs
  it, but behind its own architecture gate and `DEC` amendment.
- **Cold identity is a descriptor, not a resident chunk reference.** An inactive slot holds canonical
  pass identities/descriptors sufficient to locate or rehydrate persisted content -- not raw chunk
  references into a resident event store that may no longer hold them.
- **Reactivation derives only what the active consumer needs.** Demotion drops the whole-loop derived
  state, and reactivation derives the **bounded runtime representation the active consumer requires**; a
  full published root is reconstructed only if some authority actually requires one. "Drop whole root,
  then rebuild whole root on activation" must not become a permanent requirement.

**Non-goals:**

- Shrinking individual buffers *as the strategy* -- except window-derived sizing, which is promoted to a
  prerequisite (S2).
- More denial behaviour around an over-resident model.
- Changing the canonical/persistence format or SD layout.
- **A generic framework, service layer, or virtual dispatch.** The contract is a vocabulary and a convention
  with concrete types and preallocated state; indirection costs ITCM/RAM1 on this target, where a single
  non-trivial constructor has already cost a 32 KB FlexRAM bank. "Reusable building blocks" here means *uniform
  contract with explicit ownership*, not message passing.
- **A big-bang refactor of the existing owners.** They keep their concrete types; they are aligned when touched.
- Re-opening the snapshot representation itself (`immutable-loop-snapshot-passes` owns that).

## Capabilities

### New Capabilities

- `runtime-working-set-ownership`: window-sized runtime working sets are leased to active runtime roles
  under generation-qualified identity, reused across slots, released when no live owner remains, so
  working RAM scales with bounded active roles rather than with the recorded library.

### Related Capabilities (referenced, not redefined)

- `lazy-slot-hydration`: the existing precedent for cold slots and on-use hydration.
- `playback-runtime-prewarm`: its before-transport guarantee is preserved, scoped to active roles.
- `loop-event-pool-admission`: canonical capacity; this change makes the resident set bounded.

## Impact

| Area | Primary files |
|------|---------------|
| Lease identity and pool | `include/TrackPlaybackRuntime.h`, `src/Track/TrackPlaybackRuntime.cpp` |
| Role tiers / activation | `src/Track/TrackPlaybackWindowBuild.cpp`, `src/Track/TrackManager.cpp`, `src/Track/TrackCaptureInput.cpp`, `src/DisplayManager/*` (selection) |
| Window-derived sizing | `src/Track/RuntimeCompanion*.cpp`, `src/Track/RuntimeCanonicalPassInputs.cpp`, `include/RuntimePlaybackView.h` |
| Inactive derived state | `include/Loop.h`, `src/Loop/LoopSnapshotLifetime.cpp`, `src/Loop/LoopVisualCache.cpp` |
| Canonical residency (gated) | `src/StorageManager/*`, `src/StorageLoopIo.cpp`, `src/LoopEventStore.cpp` |
| Undo cold policy | `src/TrackUndo.cpp`, `src/PassReclaim.cpp` |
| Tests | new `test_runtime_working_set_ownership`; extending `test_playback_prewarm` |
| Docs | `docs/Authority/ARCHITECTURE_RULES.md`, `docs/DECISION_LOG.md` |

**Apply order.** The ownership move needs the transfer protocol in `ARCHITECTURE_RULES.md` plus a
`DEC-###`; the canonical phase needs its own `DEC` amendment. This change supersedes
`immutable-loop-snapshot-passes` RC-MEM-2's strategy framing, absorbs its outstanding sizing item as
prerequisite S2, and reclassifies §5.13 as a symptom.

**Read the RAM1 line on every task** (~870 B of padding before `code + padding` crosses a FlexRAM bank).

## Invariants

The change is bound by the invariants listed in [`design.md`](design.md) § Invariants (30, each with its
enforcement point). They are the frame the tasks are judged against, not a summary: a task that violates one is
not complete, and an invariant with no enforcement point is recorded as a gap.

## Falsification review (open)

[`FALSIFICATION.md`](FALSIFICATION.md) attacks this plan against the current tree. **The thesis survives; the
envelope and the budget do not, as written.** Four items gate S0/S2:

- **F1 (critical)** -- "2 sounding slots per track" is a **missing capability**, not a memory question: a
  track has exactly one active/sounding slot (`activeLoopIndex`; only it may be RECORDING/OVERDUBBING), and
  no task here creates multi-slot playback. The 32x budget multiplier is therefore unearned until the
  envelope is restated (1 per track) or the capability is added as work.
- **F2 (major)** -- the budget omits a **mandatory per-sounding-slot published root**: windowed playback is
  gathered *out of* the whole-loop root (`tryGatherPublishedSnapshotEventsInWindow` returns false without
  it), ~325 KB per loop, so 32 sounding slots carry ~10 MB that no term accounts for.
- **F3 (major)** -- the finalization cardinality of 1 is asserted without citing the existing admission
  guard (`CaptureStopJobs::kCapacity = 4`, "additional admission stays guarded"): it must be verified as
  equal to today's behaviour, not assumed, since pinning one lease may be a *reduction*.
- **F4 (major, resolved below)** -- the spec *then* required "up to sixteen tracks" while `NUM_TRACKS = 8`
  and no task changed it:
  a requirement the change cannot satisfy.

F5 (the role tiers create a second authority for "active" alongside `activeLoopIndex`/`CapturePhase`/
`TrackState`) and F6 (the scaling acceptance is non-diagnostic until F1/F2 are resolved) follow.

## Open decisions (TBD)

1. **The cold-undo descriptor field set.** The policy is decided (two-tier: hot roots, cold logical
   descriptors, device-wide byte budget, oldest-cold-first eviction). Open is only the *audit* of `TrackUndo`
   to pin exactly which fields constitute a reconstructible descriptor (S5.2a).
2. **Bank switching to 16 MIDI channels (F4).** The UI shows 8 tracks today; the target switches between
   8-track banks. Confirm whether that UI/bank work lands here or as its own change, while this one only
   guarantees the memory law does not preclude it.
3. **How deep the transfer overlap must be**, including whether a specialized role overlaps the playing set
   (its holder may also be one of the sounding slots). Finalization occupancy is decided at **1 per interval**
   (pinned to the track+slot across a switch) with a `accepted_stop_finalizer_wait` wait counter as the
   evidence path to a second occupancy; live capture is 1 per track and interactive 1 per selected track+slot.
3a. **Finalization concurrency is settled, not open.** One finalizer **per interval** (not a device-wide
   singleton); a second stop on the same track and slot is **accepted and scheduled**, never refused (DEC-078,
   with DEC-067's capacity model preserved). `CaptureStopJobs::kCapacity = 4` is a descriptor ring, not a proven
   multi-finalizer store, so a queue model would be its own capacity/ownership change.
4. **Whether a second finalization lease is ever warranted**, decided from `accepted_stop_finalizer_wait`
   evidence rather than reserved preemptively (the pathological shapes are very short captures and rapid
   punch-stop/start/stop).
5. **The SELECTED tier's content.** What bounded index/preview is cheap enough to keep for browsing.
5. **Canonical residency policy** (fixed cap, LRU over the active set, or derived from loop length) and
   whether it needs a length cap at capture admission.
5a. **Window size default and the achievable switch quantisation.** Sweep from bar-based down toward 1/32
   beat and record the smallest window that still meets the readiness deadline under load; that number also
   bounds how fine queued slot switching can be.
5b. **Retrofit scope and sequencing.** Which existing owners get the uniform identity/deadline first, and
   whether the retrofit is its own change (recommended) rather than riding on the memory work.
6. **Whether any authority genuinely requires a full published root** for an active long loop, or whether
   the bounded runtime representation suffices everywhere.
7. **DEFERRED: progress presentation for a long-running accepted action.** Per-action execution budgets differ by
   orders of magnitude (stop overdub ~microseconds, cold undo/redo ~1-2 s, load loop ~seconds; design Revision 17).
   If an accepted interaction cannot execute within its expected time and the delay cannot be mitigated, the UI
   should show the action is **being executed**. Not in this change's scope: gated on measured latency (S4f.6)
   plus a mitigation review (S4f.7). When taken it must present an *accepted* action -- never a denial, never a cue
   to press again -- and must not justify a widened budget.
