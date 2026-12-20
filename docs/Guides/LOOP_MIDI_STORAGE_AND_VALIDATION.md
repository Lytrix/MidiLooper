> **Historical — the legacy runtime (removed in E9.8d, 2026-11-11).** This guide documents the legacy v3 runtime, its owners and its test tooling, none of which is in the firmware any more; `teensy41-capture-serial` now builds the fixed-memory engine. Kept as history: do not apply its APIs, limits, gestures or procedures to the engine. Current runtime: [FIXED_MEMORY_ENGINE.md](FIXED_MEMORY_ENGINE.md) (structure, limits, diagnostics), [ENGINE_UI_UX_GUIDE.md](ENGINE_UI_UX_GUIDE.md) (controls and screens), [ENGINE_STORAGE.md](ENGINE_STORAGE.md), [ENGINE_TIMING.md](ENGINE_TIMING.md).

# Loop MIDI storage, validation, and undo

Agent-oriented map of how loop MIDI events are stored, cleaned up, snapshotted, and persisted. Read this before changing `Loop`, `Track`, `TrackUndo`, `StorageManager`, `StorageLoopIo`, or stop-path code.

For overdub overlap candidate / classify / resolve / seal, see [`OVERDUB_OVERLAP_RESOLVE_NOTE_EVALUATIONS.md`](OVERDUB_OVERLAP_RESOLVE_NOTE_EVALUATIONS.md). For open ledger identities, catch-up vs clock, and wrap exclusion, see [`OVERDUB_LEDGER_NOTE_EVALUATIONS.md`](OVERDUB_LEDGER_NOTE_EVALUATIONS.md). For display-only note pairing (piano roll, loop shorten), see [`NOTE_WRAPPING_LOGIC.md`](NOTE_WRAPPING_LOGIC.md). For overdub undo history design rationale, see [`../Plans/overdub_undo_baseline_phase1_refinement.md`](../Plans/overdub_undo_baseline_phase1_refinement.md). For the scalability roadmap (chunk pool, deferred validate), see [`../Plans/memory_scalability_refactor_enhancement.md`](../Plans/memory_scalability_refactor_enhancement.md). For internal heap vs external memory pool routing (NOTE_EDIT cold buffers, undo admission), see [`INTERNAL_HEAP_AND_EXTERNAL_MEMORY.md`](INTERNAL_HEAP_AND_EXTERNAL_MEMORY.md). For the unified RAM + SD mental model and proposed continuous-runtime-persistence evolution, see [`RUNTIME_STORAGE_AND_PERSISTENCE.md`](RUNTIME_STORAGE_AND_PERSISTENCE.md). For central deferred SD save routing and chunk-bounded writer stages, see [`DEFERRED_RUNTIME_PERSISTENCE.md`](DEFERRED_RUNTIME_PERSISTENCE.md). For a record/overdub timeline across memory, playback, display, and SD, see [`../Plans/record_overdub_memory_display_timeline_enhancement.md`](../Plans/record_overdub_memory_display_timeline_enhancement.md).

---

## Raw-prefix source cursor prerequisite

`LoopEventStore::beginSourceCursor` freezes the current raw extent in a caller-owned
`LoopEventStoreSourceCursor`. `stepSourceCursor` returns Row (one copied event), Chunk
(one charged directory transition), End (frozen extent), or Denied (identity/resource
refusal). Only Row changes output; `extendSourceCursor` exposes a newer appended
suffix without resetting coordinates. No at() prefix scan, allocation or reference
acquisition occurs. Accepted append preserves the prefix, even with out-of-order ticks.

Destructive store writes/cuts and mutable worker grains invalidate a distinct terminal
prefix token, preserving the worker's separate legacy continuation generation. Static
ID writes and nonempty static reference-release APIs conservatively stale all cursors
through a pool-wide alias token; no-op ID filling does not. Exhausted zero tokens never
resurrect. Denial does not discard accepted content.

The caller retains the physical store/chunks, excludes concurrent mutable workers,
and discards before owner destruction/replacement. Local cursor methods never query
the owner; live store methods are the only validators. This is NOT a lifetime lease,
Capture interval/projection identity, frozen-range mutation prohibition or playback
currency. The later serialized live-source integration below names a Track borrower;
it retains strict content-generation semantics. Per-store state adds8B; target/host
cursor48/64B and actual aggregate/placement price are recorded in
[I5 — source-stability execution](../../openspec/changes/windowed-playback-generation/evidence/2026-10-13-i5-running-capture-service/SOURCE-STABILITY-EXECUTION.md)
and DEC-126 — raw-prefix source stability. Whole source-service/readiness remains unqualified.

## Semantic live-source and retained Track borrow

DEC-127 — semantic live-source retention adds assignment-qualified Capture phase
identity (same/self/copy assignments included), separate from content/Track interval
counters. Live descriptors freeze raw cursor and exact phase/projection identity at
creation; stale descriptors refuse begin. Fill uses forward Row/Chunk grants and
requires raw, semantic and strict content/count currency through completion. Append
coalescing and running requests are not installed by this prerequisite.

Both existing runtime builders name their live borrow until discard, including
completed-unpublished work. Track composite/release guards refuse it without querying
the source. Maintenance cancels stale borrows before holder selection; Track destruction
detaches before member LoopPool destruction, and runtime destruction discards builders
before destination viewSet release. Standalone callers still retain/discard explicitly.
These are retained/serialized caller guarantees, NOT ISR/main synchronization: internal
timer ticks can change Track state/reset it. Qualification of concurrent cancellation,
read/adoption and complete physical/input return bounds remains required before target
activation. Default rolling stays OFF; no physical deadline or740→768 readiness claim.
[I5 — live-source integration evidence](../../openspec/changes/windowed-playback-generation/evidence/2026-10-13-i5-running-capture-service/LIVE-SOURCE-INTEGRATION.md)
records controls, one review, full native/build and measured resource costs.

### Builder-call cancellation and short live-source reads

DEC-130 — builder-call cancellation and live-source exclusion adds an executing-call
boundary to both runtime builders. `discard` during a call is pending/idempotent;
the call resolves false/Denied and detaches afterward rather than clearing suspended
Fill/Order fields. Same-builder mutation re-entry refuses. `LoopPlaybackRuntime::reset`
requests cancellation and returns false/busy before destructive work while either
builder executes; callers must retain/retry their reset obligation, not infer success.
Published sibling views, accepted Capture and ledger are not reset by that refusal.

Live descriptor/currency reads and each raw validation+one-row/chunk-transition copy
save and restore the incoming interrupt mask. Filtering and private multirow Fill/
Order are outside these short sections. Source lifetime remains caller/Track-owned;
standalone Fill/direct external candidate writers still require serialization. This
locally verified boundary is not full Track adoption/publication synchronization or a
finite IRQ/WCET proof, and does not enable target running borrowers. See
[I5 — source concurrency evidence](../../openspec/changes/windowed-playback-generation/evidence/2026-10-13-i5-running-capture-service/SOURCE-CONCURRENCY-EXECUTION.md).


### Exact Track completion/publication authority

DEC-131 — exact Track completion authority qualifies each builder destination by its
physical storageGeneration. Reusing an address does not transfer completion or cleanup
authority: stale queries deny and stale discard preserves replacement metadata. Track
coverage completion retains role/storage/operation receipts across its final grain and
completion-clock sample, verifies before deadline judgement and publication, and rejects
a cancelled result without modifying replacement work. Short saved-mask sections cover
fixed publication/adoption metadata; Fill/Order, logging, seeks, projections and retirement
drains stay outside. Generic publication detaches the completed builder on transfer.

Ready adoption consumes only the existing ready role, never an independently complete
private build. That completion requires explicit preparation-owner publication. The
main-owned bridge worker explicitly publishes its detached same-source successor rather
than relying on generic lifecycle promotion. Current/retained coverage and ledger policy
are unchanged. DEC-131 — exact Track completion authority supplies commit authority;
DEC-132 — preparation acquisition and Record exclusion supplies the selected-owner
boundary below. Neither certifies target timing/readiness.

### Preparation acquisition and Record exclusion

Both existing builders support a scoped non-masking PreparationTurn. Track maintenance
acquires before private role/source selection; first-bar service/deferred projection also
acquire before writes. Foreign reset cancels/refuses; destructive reset reserves both
lanes atomically and retains them through cleanup. Slot retirement uses the same exact
capabilities through lease release. Only fixed metadata masks IRQs; private Fill/Order,
content-dependent seeks/projection and retirement drains remain interruptible.

Record start acquires before geometry/timeline/pre-roll mutation and reports actual
Capture acceptance. The manager retains its queued request on refusal and retries at
the existing eligible boundary. Direct return reset and retained bind refuse foreign
ownership. Required frozen release returns completion so retirement cannot drop the
source/job on busy; best-effort bind still has the existing frozen current-bar fallback.
Normal qualified ready adoption remains available. Bridge service revalidates selected
role/storage/context receipts and detaches its exact completed worker without clearing
the ready/current window an independent adopter made authoritative.

This boundary is native/build verified and its default-path Record/Stop compatibility
HITL passed on the exact uploaded default-OFF image (registered base8/4/hostUSB300BPM).
Running request/initial anchor/append coalescing/stop integration and finite owner/IRQ/
input timing remain separate gates; no full inventory or740→768 readiness claim. Evidence:
[I5 — acquisition and hardware execution](../../openspec/changes/windowed-playback-generation/evidence/2026-10-13-i5-running-capture-service/ACQUISITION-CONCURRENCY.md).


## NOTE_EDIT committed identity preparation prerequisite

Loop's `beginCommittedNoteIdPreparation` / `stepCommittedNoteIdPreparation` now expose the existing in-place missing committed NoteOn-ID policy through explicit single-chunk/pass-transition grants. The caller-owned scalar cursor retains no references and rejects stale canonical/Capture generations or Loop/revision receipt before reading coordinates. Already assigned IDs stay stable on restart; completion queries are read-only, faults do not claim readiness. Chunk/payload/reference and published-root ownership remain unchanged. This prerequisite is native/build verified but **not used by open/reopen/main**; `assignMissingNoteIdsInCommittedCapturePasses` remains the synchronous entry call. Bounds, tests and remaining integration gates: [committed-ID execution packet](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/evidence/2026-10-09-s75b8-note-edit-entry-boundary/COMMITTED-ID-PREPARATION.md).

Loop's `beginCommittedSnapshotInventoryPreparation` / `stepCommittedSnapshotInventoryPreparation` / `committedSnapshotInventoryPreparationResult` enumerate committed capture IDs and active edit companions into caller-owned existing vector headers. Acceptance is metadata-only and requires empty outputs; one metadata row, separate empty-vector reserve, or phase transition per grant. Source/generation/revision/geometry/topology and output header/size/capacity/data qualify all reads and completion; caller excludes writes/reuse/parallel cursors and keeps owners alive. Outputs preserve record→OD ordering, duplicates and active-valid edit eligibility; captured coverage is usable only with a current Complete query. Scalar discard never clears outputs. No live queue/entry/main dispatch, producer/graph retirement or allocator/device timing claim; legacy queue helpers remain synchronous. [Snapshot-inventory evidence](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/evidence/2026-10-09-s75b8-note-edit-entry-boundary/SNAPSHOT-INVENTORY-PREPARATION.md).

Construction-owned retirement is a separate prerequisite: irreversible scalar acceptance retains all private payload and blocks further construction/publication handoff. A single-use caller-owned cursor drains workspace aliases/private copy chains, vector rows/empty buffers and candidate/frozen/parent graph edges in separate grains. Keep owner/cursor alive, exclude semantic borrowers/writes/weak resurrection, and finish before destroying an admitted owner; wrong-owner or overlapping calls must preserve valid progress. Unadmitted callers retain synchronous destruction. The pending publish box and live entry/main are not yet wired to this primitive. Allocator/device timing is unqualified. [Construction-retirement contract and verification](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/evidence/2026-10-09-s75b8-note-edit-entry-boundary/CONSTRUCTION-RETIREMENT.md).

Pending-box payload retirement has a separate caller-quiescence contract: no live publisher/queue/prepared-companion writes or stale-root overlay readers may use the box during cleanup. Single-use scalar admission retains payload/metadata; construction, both retained MIDI batches, IDs and nested wrap/root edges drain in separate grains. Retain companion policy preserves exact empty reserved allocation; Release retires it after rows. Complete preserves semantic metadata and does not cancel wrap/undo/Capture/session-exit obligations or make a publisher reusable. Roots remain in their existing owner fields, not detached graph cursors. This prerequisite is not live cancellation/adoption/entry integration. [Pending-box contract and verification](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/evidence/2026-10-09-s75b8-note-edit-entry-boundary/PENDING-BOX-RETIREMENT.md).

Qualified inventory adoption is a separate Loop-owner prerequisite: prepare a genuinely fresh pending header in its own allocation grant, then consume only a currently Complete inventory receipt via two ID-header swaps and captured coverage/mode metadata. Every refusal preserves receipt/vectors/destination/generations; exchanged old empty buffers remain caller-owned. Retired or obligation-bearing boxes are ineligible; caller excludes semantic borrowers/mutation/lifetime reuse. Loaded mode requires published box absent; Republish retains the audible root. Incoming companion capacity must preserve the old destination reservation and full unchanged prepared-history headroom/limits/both exchange buffers; never reserve populated IDs or shrink the grant in adoption. Existing queue helpers and live cancellation/entry/main remain unchanged. [Inventory-adoption contract and verification](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/evidence/2026-10-09-s75b8-note-edit-entry-boundary/INVENTORY-ADOPTION.md).

The live settled-current-root gesture lane is staged separately from source cancellation: accepted Loop→Note intent remains private/inactive with null FSM until bounded payload/derived/ID/selection preparation publishes coherent Note session/Select state. Main gives one preparation grant between MIDI service; callers return rather than running immediate-use tails. Target/source/reset/exit/second-cycle cancellation prevents obsolete publication or feedback. Only the frozen admission lane migrates; cold/stale/Capture/active/non-null-FSM entry stays explicit synchronous compatibility, removable at full bounded-entry cutover before this OpenSpec archive. Preview/feedback execution remains separately unqualified, including the existing MIDI delay. [Live entry contract and verification](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/evidence/2026-10-09-s75b8-note-edit-entry-boundary/LIVE-CURRENT-ROOT-ENTRY.md).

`EditManager::beginNoteEditDerivedStateClear` / `stepNoteEditDerivedStateClear` / `noteEditDerivedStateClearResult` provide caller-owned cleanup after completed session payload retirement and FSM departure. Scalar acceptance retains four cache buffers, current/prior selection IDs and kind-boundary undo entry; grants retire one buffer/ID/nested unit or phase/shell/terminal. Every grant qualifies owner/session receipt/inactive/null FSM/selected track+slot, and legacy reset invalidates receipts before synchronous reuse. The live settled-current-root entry continuation now composes these workers; existing general cache invalidation/reopen compatibility remains synchronous. The caller excludes rebuilds/writes/live use/overlapping cursors; source admission/publication and device timing are not established by this component. [Derived-state evidence](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/evidence/2026-10-09-s75b8-note-edit-entry-boundary/DERIVED-STATE-RETIREMENT.md).

`EditSession::beginPayloadClear` / `stepPayloadClear` / `payloadClearResult` / `cancelPayloadClear` compose the store/current-state/undo/focus primitives with ID buffers and nested apply-owned rows under a same-live-owner/token receipt. Acceptance invalidates scalar metadata without releasing payload; one unit or phase transition per call, then separate completion. Empty outer buffers release only after drained payload. The live settled-current-root entry continuation now dispatches these workers before derived cleanup/publication; general reopen compatibility remains synchronous. The owner must settle edit/checkpoint obligations, qualify Track/slot/source, exclude live use/writes/borrowers and cancel before legacy reuse. Legacy unstamped stores retain live-pool precondition. [Session-payload evidence](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/evidence/2026-10-09-s75b8-note-edit-entry-boundary/SESSION-PAYLOAD-RETIREMENT.md).

`NoteEditFocus::beginClear` invalidates fixed metadata without releasing baseline/overlap scratch maps; `stepClear` retires one global-head node or empty bucket table. False is observational completion. No token or resident cursor is added: caller excludes live use/borrowers and qualifies session/focus per grant. Live settled-current-root entry composes it through session payload cleanup; legacy reset/reopen still uses synchronous `clear`. No overlap authority change. [Focus-retirement evidence](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/evidence/2026-10-09-s75b8-note-edit-entry-boundary/FOCUS-RETIREMENT.md).

`LoopEventVectorCache::stepClear` drops one flat cache without syncing, shared canonical reference without cloning, unique chunk, or drained header per call; later `Complete` is observational. It adds no resident operation state. Live settled-current-root entry composes it through session payload cleanup; legacy reopen compatibility remains synchronous. Caller qualifies session/focus and excludes mutable borrowers; legacy unstamped stores still require a live pool. Supported event vectors have trivial payloads; allocator duration unqualified. [Store-retirement evidence](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/evidence/2026-10-09-s75b8-note-edit-entry-boundary/STORE-RETIREMENT.md).

For future NOTE_EDIT departure cleanup, the existing `NoteEditSessionUndoStack` now provides `beginClear` / token-qualified `stepClear` / observational `clearComplete`. It disables undo/redo and rejects pushes while retiring, removes nested undo/redo payloads one leaf/table/shell per grant, and rejects late grants after synchronous clear/reuse. Previously borrowed entry pointers are invalid after begin; the caller must qualify session/focus before grants. Empty map tables are compacted before shell destruction to avoid firmware-library bucket scans (fixed small allocation possible). Current reopen still calls the original synchronous `clear`; this prerequisite does not make full entry/retirement bounded or alter normal undo routing. [Undo-retirement evidence](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/evidence/2026-10-09-s75b8-note-edit-entry-boundary/UNDO-RETIREMENT.md).

Direct `openNoteEditSession` and `enterDefaultNoteEditSessionState` now reject a Track reference other than the selected Track before accessing Loop content or mutating live session/selection, matching reopen. This guard is not a pending-entry result or protection for subsequent caller tails/same-Track slot changes; valid-target entry remains synchronous. [Departed-entry evidence](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/evidence/2026-10-09-s75b8-note-edit-entry-boundary/DEPARTED-ENTRY-GUARDS.md).

EditManager's companion ready-source selection preparation now computes the final real Select landing, including a bounded second nearest-only pass when navigation reclamps the first winner. Each source-qualified grant retains coordinates only; no Loop/root/page ownership transfers. Pending/completed results also qualify the captured FSM context, and already-Select does not reenter. This remains private and not entry/main integrated; no full-loop latency claim. [Final landing packet](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/evidence/2026-10-09-s75b8-note-edit-entry-boundary/SECOND-CLAMP-PREPARATION.md).

---

## Record-stop scratch reuse

`Track::beginDeferredRecordStopForSlot` discards retired frozen order/canonical-order rewrite bindings
after its admission predicates prove no live finalizer owns the slot, before sealing and binding the new
record interval. This uses the same reset boundary as overdub admission. A reused runtime must not enter
`ReservedClosure` with a prior stop's rewrite owner/generation; the closure worker correctly rejects that
identity, but would otherwise leave the new job permanently pending. No new capacity or whole-take work is
introduced. The same-slot record → retire → clear → record fixture pins retirement and second-take content.
Native/build verification and the still-open HITL qualification are recorded in
[the reuse-fix evidence](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/evidence/2026-10-02-s45-preparation/FIX.md).

## Record tail-repair preparation prerequisite

The incremental `LoopStopFinalize::TailRepairCursor` implements the existing
synthetic tail-Off policy without hash allocation or repeated full-source scans.
Feed the same projected/ordered stream as the synchronous helper: source order
still decides which tail On is active. Fixed channel/pitch lanes summarize the
earliest head Off and latest Off, preserving wrap suppression and stop-phase
closure fallback. Synthetic Off identity remains unchanged. Only acknowledge an
output after its downstream append succeeds; otherwise the same output is retried.
The caller must keep the exclusive workspace and generation alive until discard.

Production Record `sealCapture` still invokes the synchronous policy. The new
consumer is a verified prerequisite, not completed Record normalization: ordering,
minimum-length filtering and admission/source integration remain open. See
[tail-repair execution evidence](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/S4F18-TAIL-EXECUTION.md).

## Minimum-length decision prerequisite

`CaptureIncrementalSanity::MinimumLengthCursor` accepts an immutable stream ordered
by tick, NoteOff, NoteOn, then other events. It tracks the latest On per channel/pitch
and reports the On/Off source ordinals when their linear span is strictly below
the captured minimum-length policy. NoteId does not select the pair. A reported
Off has already been consumed; retry the pending receipt until acknowledged, then
feed the next row. Source rows remain untouched. Disabled/zero policy emits no
removals. Out-of-order or stale input is denied without advancing its ordinal.

The existing synchronous helper remains the production caller. Sorting and applying
these receipts in bounded canonical compaction are still required before Record
integration. Preserve existing equal-key order; do not silently introduce a NoteId
tie-break or assume no-removal means the old helper reordered its store. See
[minimum-length execution evidence](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/S4F18-MINIMUM-EXECUTION.md).

## Canonical rewrite retirement

The existing ordered-source rewrite preserves its retained chunk prefix and
retires surplus references from the directory tail, one per maintenance grain.
A trim does not shift the remaining directory. Row count and bar-index dirtiness
become final at completion as before; partial rewrite output remains unpublished.
This does not provide Record ordering or the minimum-length canonical writer.

## Private prepared canonical ordering

`beginPrivateTickOrder` / `stepPrivateTickOrder` now sort a dense private prepared
store in bounded turns without a take-sized event or index array. Equal ticks
retain source order, matching the capture stable-tick policy. This does not apply
the later minimum-length Off/On/other ordering or compact rejected pairs.

Only exclusively owned, unpublished, NotScheduled chunks qualify. The persistence
state query reads existing state without allocating the queue. Prepare output
without persistence admission using the existing ephemeral seal boundary; never
hold that global scope across worker turns. Frozen raw CaptureRange remains
immutable and separate. Keep output private through completion; a denied or
abandoned sort leaves partial order and is not a publishable pass. The caller must
exclude concurrent mutation, readers and persistence admission. Source replacement
or pool reuse invalidates the cursor. Canonical publication/persistence integration
must explicitly handle the prepared chunks afterward; the sorter does not enqueue,
publish or restore abandoned output.
[Ordering execution evidence](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/S4F18-ORDER-EXECUTION.md).

The production Record worker composes closure Offs and frozen raw input into that
private output before normalization. `Track::stepDeferredRecordClosure` encloses
each closure append in the same turn-local ephemeral seal used by source staging
and synthetic tail repair. Filling a closure chunk must never queue it for
persistence; the scope ends even on append denial, before the grain returns.
A terminal preparation denial remains sticky: it does not authorize resetting
the cursor over partially reordered output. The capture's observed `OrderDenied`
does not by itself identify the failed ordering guard.
[Closure regression and limits](../../openspec/changes/archive/2026-12-20-immediate-record-overdub-handoff/evidence/2026-10-26-175905-ORDER.md).

## Private prepared canonical filtering

`beginPrivateFilter` / `stepPrivateFilter` validate a dense private store before
accepting rejected ordinal pairs. `readPrivateFilterRow` supplies constant-time
input to the existing minimum-length decision cursor; `markPrivateFilterPair`
applies its receipt atomically and idempotently. After `finishPrivateFilter`,
bounded forward compaction preserves every retained event field and its order,
then retires surplus tail refs and refreshes metadata. No whole-take scratch.

Rejection markers exist only in unpublished output and cannot collide with valid
input ticks. Do not publish, persist, sort or otherwise borrow intermediate output.
Discarding the cursor does not restore output; abandon it and retain frozen raw
input for recovery. Shared/persistence-admitted chunks and stale receipts deny.
The filter does not establish the minimum policy's Off/On/other input order or
change its legacy no-removal ordering. The production Record normalization worker
composes ordering, tail repair and minimum-length filtering before pass transfer;
private output requires explicit publication/persistence integration afterward.
[Filter prerequisite evidence](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/S4F18-FILTER-EXECUTION.md).

## Mental model

Each **loop slot** (`Loop` in `include/Loop.h`) holds live capture, committed **passes**, and a materialized event view:

| Store | Type | Role |
|-------|------|------|
| `capture` | `Capture` | Live record/overdub append buffer (`capture.store`, `capture.phase`) |
| `passes` | `LoopPasses` | Canonical timeline: **recordPass**, **overdubPasses[]**, **editPasses[]**, **loopGeometries[]** |
| `passesMaterializedStore_` | `CowLoopEventStore` | Derived materialized MIDI cache behind `midiEvents()` (non-canonical) |

`Loop::captureContentGeneration()` is the runtime-only identity of the live Capture
producer. Accepted appends, destructive rewrites, dirty sorts and Capture
interval/ownership changes advance it; denied input and clean sorts do not.
`Track`'s admitted Record/overdub stop job freezes the pre-transfer receipt
with its sealed `CaptureRange`, then invalidates the emptied producer. This is
neither `captureDisplayRevision` nor committed `playbackRevision`, is not saved
to SD, and reaches a selected Capture playback window only behind the
default-disabled rolling qualification lane. The Record stop's declared
preparation credits use the producer's pre-cut row/chunk counts,
not its emptied post-seal directory.

`RuntimePlaybackViewSource::fromLiveCapture` now borrows the live producer
through a 64-bit generation hook. A private Capture-origin fill/order refuses
same-count mutation and cannot be mislabeled committed or preview; a frozen
legacy range cannot be relabeled live Capture. Under the default-disabled
rolling qualification lane, an empty first Record at native clock epoch 0 may
receive Track window-owner grants to prepare and publish a complete silent
Capture `current` with provisional one-bar coverage. The unpublished raw shell
remains protected during incomplete work, then retires off-clock through the
existing three-view rotation. The real clock edge selects that physical window
using local provisional playback geometry; growing Record length remains its
existing prediction, not the copied window's period. Accepted input does not
relabel or mutate served content. Running-epoch live preparation and late-input
successor service remain open; this native cold route is not device readiness.
A real mismatching two-bar stop invalidates only its old positional frame and
prepares a qualified frozen successor using the same three roles. Native tests
cover exact MIDI/ledger, root publication before adoption, source hold and
release after playback stops. Default rolling remains OFF, all compatibility
emitters remain live, and no all-route/affected-tick claim follows.
See [I5 — cold publication evidence](../../openspec/changes/windowed-playback-generation/evidence/2026-10-13-i5-capture-publication/EXECUTION.md).

`RuntimePlaybackViewSource::fromFrozenRecordCapture` borrows the job-owned
sealed range: its Capture content identity is the job-frozen pre-transfer Loop
token, while `CaptureRange::generation()` guards each fill read. Accepted appends
(including out-of-order input) maintain a per-32-row block/bar membership hint
in the Capture store; the hint transfers with its sealed chunks without a
stop-edge row walk. A Track-owned `RecordCoverage` fill charges one inspected
block summary or candidate row per bounded unit, skips only proven irrelevant
blocks and conservatively inspects rows when a hint is invalid or geometry is
outside the 64-bar index envelope. Raw rows at or beyond final length remain
candidates because a NoteOn may wrap into the requested interval. Tick-changing
store rewrites invalidate hints; neither hints nor incomplete fills are a
second content authority. This is a source-inspection optimization, not a
new scheduler, view or MIDI emitter.

`Track::qualifiedFrozenRecordCaptureSourceForSlot` admits only the matching
head Record job (slot, capture interval, Loop pointer/LoopId, final geometry,
closure, frozen token). Under the default-disabled rolling qualification lane,
the existing Track owner can publish complete frozen Capture ready and its
clock-edge reader can adopt it; the default legacy route remains until its
all-route/device migration gates pass. The Track job retains its sealed range
for every current/ready/build/future request and closure obligation even after
copied view order completes. Complete `LoopSnapshot` publication remains a
separate checkpoint, not a prerequisite for this frozen interval.

On a frozen Record return under the rolling qualification lane, a complete
Capture `ready` is owed to the clock edge at its own coverage start. If the
edge has passed without adopting it, Track's off-clock holder retires that
unborrowed late ready, reports `record_ready_late` through the existing
capture-gated playback-build row and prepares the next owed bar from the same
job-owned range. A view that merely covers the current phase after its missed
boundary does not suppress that next-bar obligation or authorize mid-bar
replay. The default legacy route, root-current handoff and hardware timing
still have their own migration gates.

The default Record-return compatibility path preserves all three prewarmed
roles during raw first-bar installation and refresh. A refused stop bind may
therefore recover the current bar and still prepare subsequent frozen-range
windows; it does not orphan the spare build slot. `Track::adoptOrServiceOnwardRecordWindow`
reseeds the order index only on a physical current-window swap, keeping the
already-served crossing floor. Record-return selection also remains eligible
during audible overdub states without widening ordinary fixed/bridge selection.
Record pass publication advances canonical currency, not the qualified job's
sealed source. Rootless frozen current and private build/ready retain their
original stamp across publication; the MIDI edge may adopt that complete ready
after the existing job/LoopId/interval/closure/range/geometry predicate succeeds.
Track-generation, root-backed or superseded-job candidates gain no exception;
no frozen view is relabeled as newer canonical content.
This is a local compatibility repair, not default rolling cutover or a general
deadline guarantee. [Production regression and verification](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/evidence/2026-10-11-record-return-recovery/EXECUTION.md).
`LoopPlaybackRuntime::adoptFirstRecordingBarReturnWindow` excludes only the
last serviced phase when reseeding after a source-identity change. The tick
currently being processed remains eligible for its due Off/On; a wrap or
unserviced interval starts without an exclusion floor. This prevents pass
publication from dropping the current boundary while preserving no-replay.


```mermaid
flowchart LR
  subgraph capture [Capture phase]
    IN[MIDI in] --> captureStore[capture.store]
  end
  subgraph passes [Committed passes]
    captureStore -->|sealCapture + commitPendingCapturePass| recordPass[recordPass / overdubPasses]
    saveEdit[saveNoteEditPass] --> editPasses[editPasses]
  end
  subgraph materialized [Materialized view]
    recordPass --> materialize[LoopPasses::materialize]
    editPasses --> materialize
    materialize --> materializedStore[passesMaterializedStore_ / midiEvents]
    undoRestore[undo restore] --> materializedStore
  end
  materializedStore --> playback[Track playback order]
  materializedStore --> validate[validateAndCleanupMidiEvents]
  materializedStore --> display[NoteUtils reconstructNotes]
  passes --> sdSave[StorageLoopIo v5 on save]
```

**Rule:** Hot playback paths use **`mergeActiveCapturePasses`** / chunk refs plus **`LoopPasses::materialize`** — not a full-loop materialization on every stop. During **NoteEditSession**, live mutations go to **`EditManager::noteEditSession.store`**; **`saveNoteEditPass()`** appends **EditPass** rows to **`passes.editPasses[]`** without rewriting capture passes.

### Passes — Capture / recordPass / overdubPass / editPass / NoteEditSession

| Layer | Storage | Global undo (when applicable) |
|-------|---------|------------------------------|
| **recordPass** / **overdubPass** | `Loop::passes` capture passes (chunk refs) | **RecordPassAdded** / **OverdubPassAdded** (disable pass on undo) |
| **editPass** | `Loop::passes.editPasses[]` (`EditPassType` + `EditActionType` + `EditPropertyType` + row fields) | **NoteEditPassClosed** / **ControlChangeEditPassClosed** (per closed edit-pass batch) |
| **NoteEditSession** | RAM `noteEditSession.store` while editing | `NoteEditSessionUndoStack` (before `saveNoteEditPass`) |

- **`LoopPasses::materialize()`** — merge active capture passes, then overlay active **editPasses** in storage order (`EditPassType::Note` apply path; explicit `ControlChange` no-op stub until CC edit apply ships).
- **Row payload invariant:** a note row is located by **`targetNoteId`** (`findNoteOnById`); **`startTick`** / **`endTick`** are **payload**, never a lookup key. Replay applies each row **as stored** — it must not rewrite a row's span from an earlier row for the same note, or a second **Length** / **NoteRange** row on that note becomes a no-op ([`note_edit_replay_row_payload_bugfix.md`](../Plans/note_edit_replay_row_payload_bugfix.md)).
- **Same-pitch pairing invariant:** note-off pairing for same-channel, same-pitch spans is **LIFO** everywhere, including replay (`findNoteOffForOnIndex` matches `findLinearOffForNoteOnLifo` / `findCorrespondingNoteOff` / `pairedNoteOnTickForOffAtIndex`). A later same-pitch note-on does not leave the outer note unpaired ([`note_edit_note_off_pairing_lifo_bugfix.md`](../Plans/note_edit_note_off_pairing_lifo_bugfix.md)).
- **Same-pitch capture admission:** while `{note, channel}` is in `pendingNotes`, `Track::noteOn` does not append a second On and does not change `startNoteTick`. The next Off pairs with the first On. This is not MIDI-input reject (thru already sent). Replace-on-retrigger (synthetic Off, keep the new On) stays deferred.
- **`saveNoteEditPass()`** — one committed **editPass** row; may share a **noteEditPassIndex** batch.
- **`commitAllPendingNoteEditActions()`** — persist owner before **`closeNoteEditPass`** / overdub entry. Rows come from current-state vs committed baseline: current mover, Active overlap participants, and other Existing Visible rows that are still dirty (parked previous mover after a grace-deferred select-away). Empty-step deselect uses this same owner while the mover is still focus. If current-state/focus built no rows, a remaining **`applyOwnedEditPassRows`** batch is committed instead of discarded. Close bake then keeps those committed ids (DEC-037 — no display-diff replace). After `commitEditAction`, `rebuildVisualCacheFromPasses` plus `keepCommittedMoverInVisualCache` keep the settled mover on the existing visual-cache owner when pass flatten omitted it (`232309`).
- **`closeNoteEditPass()`** — note-edit exit / overdub-while-editing boundary; pushes **NoteEditPassClosed** for **editPass** ids not yet checkpointed on the global stack.
- **`markCurrentEditBatchDurable()`** — mid-session durability boundary (autosave, slot depart); pushes **NoteEditPassClosed** for newly committed ids while **NoteEditSession** stays open. **NoteEditPassClosed** means the batch is independently undoable (**U:**), not that NOTE_EDIT ended.
- **Durability invariant:** any **editPass** row persisted outside active **NoteEditSession** RAM must have a matching in-session global undo entry with **`editPassIds`**. After DEC-035 Stage 3 the runtime bundle writes empty GUS headers; load fills GUS from Loop content (`rebuildTrackFromLoopContent`). Legacy bundle-undo **read** remains.
- **§0.6.1 record routing** — at most one **recordPass** per slot; a second record stop routes to **overdubPass** (`effectiveCapturePassPhase` in `sealCapture`).
- **SD v5** — `StorageLoopIo` writes **passes** to each **slot file** (slot file layout for capture passes + **editPasses** tail); `autosaveIntervalMs` (5 min) + urgent flush on note-edit exit when dirty.

**Future session names (not implemented):** **LoopEditSession**, **ControlChangeEditSession**; playback/jam session **TBD**.

---

## Chunk storage (Phase 4)

**Files:** `include/LoopEventStore.h`, `src/LoopEventStore.cpp`, `include/LoopEventBuffer.h`

- Events live in fixed **256-event PSRAM chunks** (`LoopEventStoreConfig::CHUNK_CAPACITY`).
- A global pool holds up to **512 chunks** (`POOL_CHUNK_COUNT`); initialized once in `main()` via `LoopEventStore::initPool()`.
- Chunk ID lists use `InternalHeapFirstAllocator` (internal heap first on Teensy, external-memory fallback in native tests).

**Key operations:**

| API | Cost | When |
|-----|------|------|
| `append` | O(1) amortized | Live capture, record path |
| `detachChunksTo` | O(chunks) | `sealCapture` — move capture chunks into `pendingCapturePass_` |
| `adoptChunkIds` / `adoptAll` | O(chunks) | Stop finalize, load, undo restore paths |
| `cloneShared()` | O(events) | Undo restore (deep copy on apply) |
| `copyEventsTo` / `loadFromEvents` | O(events) | SD save/load, materialize, cold validate |
| `dropEventsAtOrBeyondTick` | O(events) | Record stop — remove overflow after length is known |
| `mapNoteOnsAtOrBeyondTickIntoLoop` | O(events) | Record stop — remap overflow NoteOns to `tick % loopLength`, then drop the rest |
| `usedChunkCount` / `freeChunkCount` | O(1) | Pool-budget admission and undo pressure |
| `canAllocChunkWithReserve()` | O(1) | `sealCapture` — true when `freeChunkCount() > CHUNK_RESERVE` |

**Pool admission (pool-budget):**

- **`PassConfig::CHUNK_RESERVE`** (default 16) — chunks held back for playback headroom.
- **`sealCapture`** returns **`SealOutcome::PoolExhausted`** when `canAllocChunkWithReserve()` is false; there is **no** fixed `capturePassCount` cap.
- **`saveNoteEditPass`** checks **`Config::HEAP_RESERVE_BYTES`** (32 KiB) plus estimated **editPass** row payload before appending an **editPass** row.
- **`reclaimUnreferencedDisabledPasses`** frees **Disabled** capture/edit pass rows whose ids are not pinned by any **`GlobalUndoStack`** entry (`include/PassReclaim.h`, `TrackManager::reclaimUnreferencedDisabledPasses`). Runs on idle (`main.cpp`), after undo trim / redo-branch drop, and once on seal/edit admission retry.

**RAM2 headroom policy (long-record-memory-headroom):**

- **`LoopEventStoreConfig::INTERNAL_HEAP_SAFETY_FLOOR_BYTES`** = **12 KiB** is the non-critical internal-heap floor.
- **`LoopEventStore::hasInternalHeapHeadroomForNonCriticalWork(freeHeapBytes)`** gates deferred save admission using a **stop-path** `getInternalHeapFreeBytes()` sample (`requestDeferredSaveState`); the main loop does not re-query heap while save slices run.
- Below floor, non-critical persistence work defers (`PERS,defer,...,heap_floor`) and retries on later idle iterations; MIDI clock, note-out, and playback are not gated.
- Runtime persistence requests route through `StorageManager::requestDeferredSaveState`; direct synchronous `saveState()` is a cold-path writer and is not used by record/overdub stop, undo/redo, loop edit debounce, edit autosave, or clock-source transition. `handleClearTrack` may drain a pending save via `saveState()` before mutating the slot the writer is still reading (OpenSpec 5.5: not the HITL `base` path; 5.6 owns whether that drain stays on input dispatch).
- `StorageManager::processDeferredSaveState` advances at most one small writer step per main-loop iteration after MIDI/clock/playback servicing. OLED display updates are skipped while a deferred save is active so non-timing SPI work does not compete with SD persistence.
- Length-scaling non-hot buffers are PSRAM-first:
  - `NoteUtils::CachedNoteList` storage
  - `PlaybackOrderVec`
  - `LoopPasses` materialize merge temporaries
  - `GlobalUndoStack` entry vector (`UndoEntryVec`)
  - display note storage (`VisualCache.notes`, `CapturePreview.notes`, `DisplayManager::liveDisplayNotes`)
  - **NOTE_EDIT (2026-07):** `NoteEditFocus` maps, `NoteEditSessionUndoStack`, session `eventsCache_`, `DisplayManager::liveDisplayEventBuffer`, `MemoryPool::globalMidiEventPool`, UIP span/projection temps — see [`INTERNAL_HEAP_AND_EXTERNAL_MEMORY.md`](INTERNAL_HEAP_AND_EXTERNAL_MEMORY.md)
- During live record display, `DisplayManager::resolveDisplayNotes` reads the incrementally maintained `CapturePreview.notes` and open tails instead of flattening the whole capture store each frame. `SC_DISP` capture telemetry reports direct event counts without building a frame-only `MidiEventVec`.

**Copy-on-write wrapper (`CowLoopEventStore`):**

- `mutStore()` / `mutEvents()` clone the backing store when `shared_ptr` use count &gt; 1.
- `shareForSnapshot()` returns the live store ref for undo/redo history (O(1) push; COW on live `mutStore()`).
- `restoreFromSnapshot(snap)` always **`snap->cloneShared()`** — never a shallow struct copy. `LoopEventStore` copy ctor is deleted to enforce this.

---

## Committed undo display refresh after restore

Playback source turnover uses the existing two retained descriptors. On capacity pressure, Track may
re-identify an older quiescent Retiring descriptor only for the same ordered pinned capture/edit IDs
and chunk IDs, a current request identity and the same slot identity. Live capture/session/finalization,
builders, gathers/source borrows and complete views referencing that revision block reuse. The pins
and chunk references are kept unchanged; no admission-path release or extra role is introduced.
Different bodies/membership retain the existing named refusal. Native repeated rooted/rootless
undo/redo and refusal controls are documented in
[source-turnover evidence](../../openspec/changes/archive/2026-12-20-reboot-undo-redo-consistency/evidence/CONTINUATION.md).
Device/long-loop rolling qualification remains separate from that native evidence.

The current implementation can replace a rootless publication-gap held frame with the existing cache
after an explicit pass-state refresh completely and successfully resolves its committed passes and
stamps `visualCache.builtFromRevision`. For a closed committed slot, that explicit refresh can run even
when its replacement snapshot is pending; ordinary idle slices still defer. Active Capture, an open
overdub session, a staged pending pass or a sealed-range borrow retains the private-content hold.
`Loop::tryCopyCurrentVisualCacheDisplayNotesInWindow` requires
that revision and clean coverage for the requested interval; a successful empty result clears old notes,
while stale/partial/denied output keeps the coherent frame/key. Projection refusals during both pass
resolution and later wrap completion leave the slice retryable, not certified. Live Capture/overdub
handoff holds keep their existing policy; no MIDI gather is added to paint and no playback-source
retention changes here. Native display regression coverage is recorded in
[reboot undo/redo Apply evidence](../../openspec/changes/archive/2026-12-20-reboot-undo-redo-consistency/evidence/APPLY.md).
Repeated-redo playback and pending-publication repaint are owner/manual device-accepted after reboot:
the capture follows eleven undo/redo actions with clean changing cache/paint counts and uninterrupted
playback. See [device acceptance and limits](../../openspec/changes/archive/2026-12-20-reboot-undo-redo-consistency/evidence/DEVICE-174940.md).

**Boot playback-set visual caches (DEC-210).** The boot restore prepares one active slot per track for
playback (DEC-196); the display companion is `TrackManager::playbackSetVisualCachesReady()`: an empty
slot is ready, a current published root is ready, and a rootless slot is ready when its visual cache has
notes and the first `kMaxDetailedWindowBars` (16) bars are clean. The remaining-slot restore sweep waits
for that set, bounded by the existing 3 s deadline, so the VisualCache idle lane can fill the set before
the sweep re-dirties each restored slot's cache. A **track focus change** is not a slot change:
`DisplayManager::onTrackFocusChanged` drops the outgoing live frame and recenters the viewport, but
leaves the target loop's `visualCache.notes` intact. The draw-source read still checks
`builtFromRevision`, dirty-bar coverage and `playbackRevision`, so a stale cache cannot be served.
See [DEC-210](../DECISION_LOG.md) and the boot guide's finishBootSetup row.
This scoped acceptance is not an automated inventory/timing campaign or universal rolling qualification.

## Capture lifecycle

**Files:** `include/Loop.h`, `src/Loop.cpp`, `src/Track.cpp`

Shared-finalization prerequisites (2026-09-27): `Track::beginCaptureInterval` advances the
interval identity once after a successful record/overdub state transition. Record start rejects
an ineligible transition before resetting the slot. Accepted stops carry their LoopId and Capture
mode as well as slot/interval; re-drive supersedes a changed identity without touching replacement
content. This does not yet route record stops through the deferred worker.

For an ordinary live Record capture, `prepareRecordStop` gets the maximum event tick from
`Loop::captureMaximumTick()`. Accepted appends maintain that scalar; capture reset, canonicalization
and open-note removal maintain it too. This removes the full-take length scan only: existing
record normalization, pending-note closure and inline publication still await the connected
shared-finalization implementation.

1. **`beginCapture(Record | Overdub)`** — clears `capture.store`, sets `capture.phase`.
2. **`appendCaptureEvent`** — writes to `capture.store`; dedupes near-duplicates and (on overdub) against merged capture passes in a tick window.
3. **`commitCapturePass`** at record/overdub stop:
   - **`sealCapture`** — wrap-window finalize on record capture; detach chunks into **`pendingCapturePass_`** (routes record vs overdub via `effectiveCapturePassPhase`).
   - **`commitPendingCapturePass`** — append to **recordPass** or **overdubPasses[]**; clear live capture.
   - On publish: **`finalizeLoopAtStop`** + **`pushRecordPassAdded`** / **`pushOverdubPassAdded`** on global undo stack.
4. **`discardCapture`** — undo open overdub capture (session still open).
5. **`discardPendingCapturePass`** — rollback failed seal/publish.

**Deferred (punch-out) ownership — DEC-072.** The steps above are the live/producer path. When a stop
is admitted as a deferred job, its `PrepareTransfer` phase constructs directly in
`CaptureStopJob::pendingPass` using `Loop::beginPreparedCapturePassFromActiveAdmission`
and bounded `stepPreparedCapturePass` turns. The receipt owns moved chunk references
but remains unreadable/unpublishable until directory ordering completes.
The Loop pending slot stays producer-local scratch a successor may take over at any
moment. The job's `AtomicTransfer` then consumes the completed job-owned pass
directly (`Loop::transferCapturePass`), and every deferred reader — companion-history verification,
undo identity, the bridge-refresh decision, stop telemetry and chunk/event accounting — resolves the
receipt through the job, never through `Loop::pendingCapturePass_`. A deferred job therefore never
depends on the Loop slot after its stop admission, and `beginCapture` may keep clearing it
unconditionally. Invariant: at most one owner holds a given staged pass, and two intervals may hold
one each concurrently.

After commit, **`finalizeLoopAtStop`** runs (see below). Loop length is set on record stop before commit/validate; overdub stop uses playhead close tick.

---

## Stop-path optimization pattern (reusable)

Use this pattern when a stop-path owner shows long-tail latency or stack pressure:

1. **Move scratch indexing off stack and onto heap-backed vectors**
   - Build short-lived sorted `NoteId` indices in vectors (`collectSorted...`) instead of large fixed stack tables.
   - Keep owner functions in cold/flash sections (`LOOP_COLD_MEM` / `TRACK_COLD_MEM`) so added diagnostics/indexing does not consume RAM1 hot-path budget.
2. **Exclude disallowed values early**
   - Fast-filter invalid/irrelevant rows before expensive work (`noteId == kInvalidNoteId`, non-`NoteOn`, non-target kinds).
   - Build a compact "missing/eligible id" set first; run reconstruction only when that set is non-empty.
3. **Promote bounded lookup over repeated linear scans**
   - Replace repeated nested scans with sorted `NoteId` membership checks (`lower_bound` / `binary_search`) and unique insertion helpers.
4. **Keep fallback semantics explicit**
   - If fast-path restamp cannot prove completeness (`invalidated_*` outcomes), keep existing invalidation/fallback behavior; do not invent a new stop owner.

Concrete owner examples:

- `Loop::commitPendingCapturePass` (`seal_publish_span_cache_restamp`)
- `Loop::sealPendingNoteChangesToEditPasses` and `Loop::applyPendingNoteChangesToOverdubSourceView`
- `Loop::mergeDisplayNotesIntoOverdubSourceView`

Why this is reusable: it preserves behavior while turning variable O(n²)-style membership/scan work into bounded lookup with early exits, and it removes large temporary stack footprints from timing-sensitive paths.

---

## Capture ownership invariants (overdub wrap)

**Files:** `Track::recordMidiEvents`, `Track::finalizePendingNotes`, `Track::stopRecording`, `Track::stopOverdubbing`, `Loop::sealCapture`, `NoteUtils::reconstructNotes`

1. **Playback is read-only** — `Track::playMidiEvents` / `playMidiEventsForSlot` must not append capture events, synthesize note-offs, or modify `pendingNotes`.
2. **Linear storage is not playback order** — a wrapped note may be stored as `NoteOff@head` before `NoteOn@tail` in sorted tick order; `reconstructNotes` pairs them into display segments.
3. **Single close pipeline** — open notes close at **record/overdub stop** via `finalizePendingNotes(currentTick)` then `LoopStopFinalize::finalizeWrapWindowOnStore` in `sealCapture` with the same playhead `closeTick`. No mid-wrap capture mutation.
4. **Shared capture phase** — transport-active overdub and record-while-playing use `Track::capturePhaseTick` → `tickPhaseInProjectionCycle` (same frame as playback playhead); punch-in record uses linear offset from `startLoopTick`; `stopOverdubbing` / finalize use the same `capturePhaseTick` for `closeTick`. Stop must not use unwrapped absolute delta + L-1 clamp. Coordinate decision: [`capture_coordinate_canonical_decision_refinement.md`](../Plans/capture_coordinate_canonical_decision_refinement.md).
5. **Finalize → seal ownership transition** — after `finalizePendingNotes` returns, each cleared pending key has a capture `NoteOff` at the same phase tick live capture would use; `sealCapture` must not close those notes again.
6. **Wrapped head NoteOff is canonical** — when `tickRelative < prior tail NoteOn` and the key is still in `pendingNotes`, live overdub records the head off without monotonic bump. Normal pairs obey `NoteOn <= NoteOff`; wrap pairs intentionally do not.
7. **Record-stop overflow NoteOns stay with in-loop stop Offs** — `stopRecording` still calls `setState(TRACK_STOPPED_RECORDING)` before `prepareRecordStop`, so `finalizePendingNotes` writes the stop Off at loop phase. `prepareRecordStop` then maps capture NoteOns at or past `loopLengthTicks` into the loop (`tick % length`) before `dropEventsAtOrBeyondTick`. Do not reorder `setState` / finalize. See [`wrap_head_last_off_pairing_bugfix.md`](../Plans/wrap_head_last_off_pairing_bugfix.md) RC3 (`174646` last 81).

Canonical wrapped pair in capture store:

```text
NoteOn@tailTick   (e.g. 1920)
NoteOff@headTick  (e.g. 55)   ← head < tail in linear loop-relative space
```

Record held-note identity is retained in `PendingNote::recordNoteId` only after the
NoteOn is accepted by canonical capture. Physical Record Offs and stop closure use
that channel/pitch-keyed receipt, so transferring raw chunks cannot make them select
a later producer's NoteOn. An invalid receipt on an existing pending Record key
rejects closure; raw-event callers without a pending key retain their existing lookup.
Overdub wrap still uses its staging reservation and existing identity resolution.
The map can transfer the receipt with the interval; this does not yet enable deferred
Record closure/output or change stop coordinates, minimum-length rules or validation.

Tests: `test/test_capture_note_off_rules/`, `test/test_noteutils_reconstruct/`,
`test/test_shared_capture_finalization/` (frozen-source physical/stop closure,
normal-stop content, pre-roll and rejected-input recovery).

---

## Note validation (three tiers)

There are **three separate** “note correctness” mechanisms; do not conflate them.

### 1. Hot stop path — wrap window only

**Files:** `include/Utils/LoopStopFinalize.h`, `Track::finalizeLoopAtStop` in `src/Track.cpp`, `Loop::sealCapture` in `src/Loop.cpp`

Runs on **every** record and overdub stop (after `loopLengthTicks` is known):

- **`sealCapture`** on `capture.store` for **record and overdub** (before detach):
  - `finalizePendingNotes(currentTick)` before commit on record and overdub stop.
  - `LoopStopFinalize::finalizeWrapWindowOnStore` on the **head + tail 1-bar window** with playhead `closeTick`.
  - **`removePairsShorterThanNoteMinLength`** when **`noteMinLengthRemoveEnabled`** — **hot stop only**. `CommitReason::OverdubWrap` skips Q16 so completed short pairs (e.g. On@0 Off@8) remain in the sealed pass ([`overdub_loop_head_playback_ledger_bugfix.md`](../Plans/overdub_loop_head_playback_ledger_bugfix.md)).
  - **`verifyCaptureHotStop`** — log warning only.
- **`finalizeLoopAtStop`** — schedules deferred full validate on record stop only; **no write-back** on overdub stop (pass rows stay separate for undo).
- Does **not** run full-loop `validateAndCleanupMidiEvents` on stop.

### 1b. Incremental capture sanity — disabled v1

**Files:** `include/Utils/CaptureIncrementalSanity.h`, `src/Utils/CaptureIncrementalSanity.cpp` (module + unit tests only)

Live capture is append-only + incremental `capturePreview`. **Do not** mutate `capture.store` on `appendCaptureEvent` or in the main loop.

### 2. Cold full pass — orphaned pair cleanup

**Files:** `Track::validateAndCleanupMidiEvents`, `Track::processDeferredIdleMaintenance`

Full-loop pass over `Loop::copyIdleValidateEvents`: current published
`LoopSnapshot` span-filtered events, or `mergeActiveCapturePasses` when
no current root:

- Uses **`LoopEventValidation::repairOrphanNoteEvents`** (wrap-aware) on a probe copy.
- **v1 log-only:** reports orphan count; does **not** write back or call **`commitStopFinalizeFromStore`** (undo-safe).
- **Q16 (shipped):** when **`noteMinLengthRemoveEnabled`**, remove completed pairs with span **&lt; `noteMinLengthTicks`** on **`sealCapture` hot stop** (not OverdubWrap) — see [`capture_pass_note_min_length_refinement.md`](../Plans/capture_pass_note_min_length_refinement.md).

**When it runs:**

| Trigger | Path |
|---------|------|
| After stop | **Deferred** — `main()` calls `processDeferredIdleMaintenance(now)` per track; runs after **`Config::deferredValidateMaxDelayMs`** (default 60s) even while **PLAYING**; blocked while that track is **RECORDING** or **OVERDUBBING** |
| SD load | **Not wired** — validate on load is planned; use deferred idle after boot playback |
| Manual / legacy | Direct call (avoid on hot paths) |

#### Heap tradeoff (do not reverse for load/display speed)

**Shipped in `15a35b4` (2026-06-15):** stop path stopped running full-loop note-pair cleanup. It uses wrap-window `LoopStopFinalize` only and defers full `validateAndCleanupMidiEvents` to idle. That change recovered a large amount of internal free heap after stop (on the order of **~120 KiB → ~320 KiB** free in the sessions that motivated Phase 4), together with PSRAM chunk storage.

**Wrong lever for slow boot / large-loop piano roll:** putting full pair validation back on record/overdub stop (or running it synchronously on every SD slot load) reintroduces that heap spike and does **not** fix first-paint latency. Full validate is **not** on the SD load path today (table above).

**Where load + first piano-roll time actually go:**

| Cost | Owner / path |
|------|----------------|
| SD read per slot | `loadLoopSlotFromCurrentSetSd` / deferred restore queue (one slot per idle today) |
| First piano-roll paint | `Loop` visualCache rebuild + `NoteUtils::reconstructNotes` (display pairing — tier 3, not storage mutate) |
| Avoided on load (heap) | Full `materializeEditViewFromPasses` per restore slot — removed in `68ce6ad` after 42-slot boot exhausted RAM1 |

For faster time-to-UI on large loops, follow [prioritized_boot_load_isolation_refinement.md](../Plans/prioritized_boot_load_isolation_refinement.md) (slot load session, window-first display) — not reverting `15a35b4`.

### 3. Display reconstruction — not storage mutation

**Files:** `src/Utils/NoteUtils.cpp`, tests in `test/test_noteutils_reconstruct/`

`NoteUtils::reconstructNotes(events, loopLength)` builds **DisplayNote** segments for piano roll / LEDs. It discards note-ons at or beyond `loopLength` and wraps note-offs for UI — see [`NOTE_WRAPPING_LOGIC.md`](NOTE_WRAPPING_LOGIC.md). A same-channel same-pitch NoteOn+NoteOff at the same tick is a completed zero-duration pair: both events are consumed and no span is emitted (`013709` `86@776` must not finish open to loop end). Gate 5A Off-before-On chronological order is unchanged. It does **not** write back to committed passes or `passesMaterializedStore_`.

### NOTE_EDIT live store — pairing and overlap (EditSessionAction)

While **NoteEditSession** is active, **`EditManager::noteEditSession.store`** holds **linear** note-on/note-off pairs (DEC-014). The **EditSessionAction** pipeline (see [`edit-session-action-geometry`](../../openspec/specs/edit-session-action-geometry/spec.md)) is the sole live mutator for overlap geometry:

1. **Wrap** — display/wrapped segments are linearized via **Edit projection** (`IntervalProjection::projectEditIntervalsForAnalysis` / `resolveLinearNoteSpanForOverlap`); storage ticks stay linear.
2. **Same pitch** — when a causing note overlaps a target on the **same pitch**, classify as **OverlapNoteOn** (mover hits target on), **OverlapNoteOff** (tail trim), or **CompleteCover** (swallow).
3. **Cross-pitch** — time overlap across pitches stays in scope for move/length; polyphonic shorten across pitches is **deferred**.
4. **Restore** — when constraints rebuild to baseline, explicit **RestoreNote** reinserts pairs (no scratch registry).
5. **Boundary** — shared tick: **note-on keeps tick**; earlier **note-off → on−1** so both notes can sound.
6. **Macro commit** — one **`noteEditPass` batch** with rows for every **`NoteId`** changed vs transaction baseline (not a second cleanup pass).

Playback/materialize from committed passes uses the same **paired on/off** model as import tools that prefer **no same-pitch overlap** in the stored event list (new on implicitly ends prior same-pitch note at playback). Wrap at loop boundary is handled in **display** and **stop finalize**, not by rewriting live edit storage mid-gesture.

### Capture / overdub cleanup (separate from NOTE_EDIT)

| Mechanism | Role |
|-----------|------|
| **`finalizePendingNotes`** + **`LoopStopFinalize`** | Hot stop: close held keys; synthetic offs for tail open-ons; wrap-window pairing |
| **`CaptureIncrementalSanity`** | During capture: pair-close, wrap slice, budget orphan repair |
| **`isDuplicateCaptureEvent`** | Drop duplicate **events** within **12 ticks** (`DUPLICATE_TICK_TOLERANCE`) on **record** capture. Skipped when `overdubSourceView` is established — overdub overlap authority is source-view geometry (`accumulatePendingNoteChangesForIncomingNote`), not reverse-tick capture-store dedup |
| **`overdubSourceView` + pending delta** | At overdub start: materialize-aware baseline. Completed notes → Add/Shorten/Hide via `resolveConstrainedGeometry` (shared `noteMinLengthTicks`). Wrap-shaped off (`endTick < startTick`) occupies `[S, loopLength) ∪ [0, E)` as **one** hold — not a second note-off ([`overdub_wrap_crossing_hold_head_consume_bugfix.md`](../Plans/overdub_wrap_crossing_hold_head_consume_bugfix.md); HITL [`155450`](../../captures/session_20260817_155450.log)). Stop seals Shorten/Hide as EditPass companions; one `OverdubPassAdded` undo (`passIds` = session wraps, GUS STK3; legacy STK2 is a single `passId`). After reboot, `overdubSessionIndex` / `OSI1` rebuilds that unit. OpenSpec: `overdub-pass-overlap-resolution` (DEC-031/032); DEC-038 038.2 |
| **`validateAndCleanupMidiEvents`** | Idle fallback: remove orphan on/off; no synth insert |
| **Q16** | **`removePairsShorterThanNoteMinLength`** + **`verifyCaptureHotStop`** on hot stop when enabled |

RC2 source-cache invariant: `Loop::rebuildOverdubSourceSpanCache` may reuse a
prior span cache only after it was proven full-loop. A nonempty partial cache is
not authoritative for a later overlap-source window; the owner falls back to
committed-pass reconstruction and reports that origin in the existing
`DIAG,lcr,src` telemetry.

#### Published LoopSnapshot membership (session-exit hand-off)

**Owner:** `handoffLiveRecordProgressToCommittedPass` in `LoopSnapshotPublish`
(membership RC-A).

When live-record scan progress retargets onto a committed pass at session exit,
open NoteRefs (including bar-crossing notes still open across the boundary) must
be preserved on the same `passChangeProgress` open-note array — not dropped and
re-discovered later by paint/source-view heals.

| Rule | Behavior |
|---|---|
| Completeness authority | Published `LoopSnapshot` NoteRefs after a successful hand-off |
| Freshness | `publishedSnapshotIsCurrent()` — freshness ≠ completeness; do not weaken the predicate to paper over missing NoteRefs |
| Consumers | `from=snapshot` source-view and draw-source gather **trust** membership; they do not `mergeOmitted` / NoteId-heal incomplete current roots |
| Sealed overlays | `applyPendingNoteChangesToDisplayNotes` still runs after any source-view seed so Hide/Shorten stay authoritative |
| Latent / separate | RC-B (`addOpenPassNote` ordering / `addedChanges == 0`); ISR `queuedPassIds` capacity |

Plans: [`../Plans/overdub_snapshot_bar_crossing_membership_bugfix.md`](../Plans/overdub_snapshot_bar_crossing_membership_bugfix.md),
[`../Plans/overdub_start_snapshot_omits_bar_crossing_record_note_bugfix.md`](../Plans/overdub_start_snapshot_omits_bar_crossing_record_note_bugfix.md).
Overlap/source-view catalog: [`OVERDUB_OVERLAP_RESOLVE_NOTE_EVALUATIONS.md`](OVERDUB_OVERLAP_RESOLVE_NOTE_EVALUATIONS.md).

#### Overdub stop — same-pitch overlap restore (pending-note close)

**Owner:** `Track::finalizePendingNotes`

#### Post-overdub drain-window scope (scheduling guard)

This policy is **stop-only scheduling**, not an overdub/wrap mutation rule:

- Armed only by `Track::stopOverdubbing` (`armPlayingMidiDrainAfterOverdubStop`), then cleared on `Track::startOverdubbing`.
- Applied only in deferred maintenance while a track is in PLAYING/STOPPED_RECORDING (`processDeferredIdleMaintenance` post-stop drain gate).
- While OVERDUBBING (including wrap commits), no drain-window clamp applies to note-update ownership.
- Overdub wrap processing: `Track::commitOverdubWrap` commits wrap capture when the playhead crosses loop end (phase 0), seals companions via `sealPendingNoteChangesToEditPasses()` (source-view update enabled), publishes prepared overdub pass, and rebuilds source view. Session identity stays at S.

Use this guard to avoid false regressions: post-stop latency tuning must not be interpreted as a change to continuous overdub/wrap note processing.

When overdubbing, a performer can re-trigger a pitch that already has a published note sounding
and then stop overdub before the performer release arrives. If stop-finalize blindly appends a
synthetic `NoteOff` at the stop tick, canonical LIFO pairing will close the *earlier* published
note (truncation) instead of discarding the incomplete re-trigger.

Stop behavior for each pending `(channel,note)` on **overdub stop**:

1. **Stale pending guard (dedup / bookkeeping mismatch)**  
   If the active overdub capture already contains a real `NoteOff` later than the pending
   note-on tick (same `(channel,note)`), treat `pendingNotes` as stale and **do not** append a
   stop-time synthetic off.

2. **Overlap restore**  
   If a published same-pitch note is sounding at the pending note-on tick **or** at the stop close
   tick, discard the open capture `NoteOn` (`Loop::removeOpenCaptureNoteOn`) and **do not** append
   a synthetic `NoteOff`. This preserves the earlier published span.  
   **Not authoritative when `hasOverdubSourceView()`** — session geometry owns overlap; do not drop Adds via this restore path.

3. **Normal finalize**  
   Otherwise, append a capture `NoteOff` at the stop close tick (same phase mapping as live
   overdub capture) so a genuinely open held note is closed.

**Verification signature (SESSION_CAPTURE logs):**

- **Good** (no truncation): the earlier stored note closes at its real off tick (example note 23):

```text
SEVT,N,192,4,23
SEVT,F,384,4,23
DNTE,23,192,192,192,...
```

- **Bad** (synthetic truncation): a stop-time off lands inside the earlier span:

```text
SEVT,N,192,4,23
SEVT,F,312,4,23   // synthetic stop off (wrong)
SEVT,F,384,4,23   // real off still exists
DNTE,23,192,192,120,...
```

NOTE_EDIT **32nd** hide floor (D16) applies to overlap **edit** only. Capture **NoteMinLength** is a user-global pair-span gate at stop — see [`capture_pass_note_min_length_refinement.md`](../Plans/capture_pass_note_min_length_refinement.md).

---

## Undo: global stack + in-edit session

**Files:** `src/TrackUndo.cpp`, `src/MidiButtonActions.cpp`, `src/ButtonManager.cpp`, `src/Track.cpp`, `include/GlobalUndoStack.h`

### Global undo (`Track::undoStack` / `GlobalUndoStack`)

**Load policy (DEC-088 — load-time undo reconstruction):** successful legacy or LSV1
slot load derives undo units from saved active passes and their grouping. LSV1 keeps
its installed snapshot authoritative; deriving history does not replay or replace
that root. The loaded slot starts at its content tip with redo empty. An in-session
Undo creates Redo; committing a different background slot preserves that partition
and selected-slot focus. Runtime stacks/old redo branches are not written to disk.
Snapshot-only files cannot manufacture missing historical actions. This supersedes
the earlier zero-undo-after-LSV1-load policy.


| `UndoEntryKind` | Push | Undo action |
|-----------------|------|-------------|
| **RecordPassAdded** / **OverdubPassAdded** | `commitCapturePass` publish | `setCapturePassState(Disabled)` |
| **NoteEditPassClosed** / **ControlChangeEditPassClosed** | `closeNoteEditPass`, `markCurrentEditBatchDurable` | set referenced `editPasses[]` rows to **Disabled** |
| **ClearSlot** | long-press clear (`pushClearTrackSnapshot`) | restore `beforeSnapshot` + geometry + track state |
| **LoopBoundaryChange** | loop-start edit | restore prior loop start/length |

**Open overdub capture:** if `capture.phase == Overdub` and capture non-empty, undo discards live capture (`discardCapture`) without popping the stack.

**Fresh record → overdub example:**

| Step | Action | Stack after |
|------|--------|-------------|
| Record stop (publish) | `pushRecordPassAdded` | 1 entry |
| Overdub stop (publish) | `pushOverdubPassAdded` | 2 entries |
| Undo 1 | Disable last overdub pass | 1 entry (cursor) |
| Undo 2 | Disable record pass → empty slot | 0 entries (cursor) |

Each overdub **session** pushes exactly one **OverdubPassAdded**, whatever number of laps it committed, so two overdub sessions leave three entries (record + session 1 + session 2) and one undo removes a whole session — never just its last pass.

### Overdub-session entry contents

Undo collection and its protected publication preparation must complete before their
unused work estimate is retired. An estimate is not an obligation to execute empty
worker turns; busy or denied preparation still retains its obligation. A refused
protected-publication begin retains the prepared entry and retries admission.

- **One entry, every pass.** `Loop::collectOverdubSessionUndoPasses` collects the session's sealed wrap passes; the stop pass is appended. `UndoEntry::passIds` carries them all (legacy/STK2 rows carry a single `passId`). `applyUndoEntry` iterates `appendOverdubCapturePassIds` and disables each one, and refuses the whole entry if any id is missing — so an incomplete list must never be published.
- **The deferred route reads its own session-exit receipt.** `Loop::captureSessionExitTail` swaps the interval's wrap identities out of the shared loop into its own receipt at stop admission (DEC-068), so a successor opens a clean session. The deferred undo collection must therefore source `Loop::SessionUndoCollection` from `job.admission.sessionExitReceiptRing` (`sessionExitReceiptByRingIndex`), not from the now-empty `overdubSessionPassIds_`. The bound `receiptIdentity` also replaces the live `overdubSessionUndoGeneration_` guard: a successor opening its session must not deny the predecessor's own collection.
- **A full receipt ring no longer refuses the tail or the start.** The interval **reserves** its publication obligation at overdub admission (`Track::claimOverdubSessionExitObligation` → `Loop::claimSessionExitPublishOwner`), never a receipt slot; `captureSessionExitTail` still takes a free receipt when one exists, and at a full ring it swaps the same identities into that reserved record beside the ring (`Loop::transferSessionExitToReservedPublishOwner`, `Reserved → Populated`, source cleared in the same operation). The publisher moves it through the receipt FIFO exactly once (`Publishing → Empty`) and the ordinary per-turn consumer publishes it, so a `sessionExitReceiptRing` value of `Loop::kReservedSessionExitReceipt` means "reserved, not a FIFO slot" — job-side readers must use the index-qualified accessors (`markSessionExitTailReady`, `sessionExitReceiptByRingIndex`) rather than assuming `< kSessionExitReceiptCapacity`. `canCaptureSessionExitTail()` — a free slot **or** this interval's reservation — is the stop/start admission predicate; `canHandoffSessionExitSnapshot()` is only the receipt-writer gate. An obligation still owned by a predecessor is a **named bounded refusal**, never a second slot (DEC-163 supersedes DEC-068's "a full ring is the documented stop denial").
- **The tail capture happens only after admission is committed.** `Track::beginDeferredOverdubStop` must not call `captureSessionExitTail` before the causal-base, credit, raw-range and freeze checks that can still deny it: a denial would leave the synchronous fallback (`pushOverdubSessionOnStop`) reading an emptied live session and recording only the final pass.

### Protected publication capacity (invariant)

`Track::prewarmProtectedUndo` reserves `kUndoStackProtectedCapacity` (`GlobalUndoStack.h`, 32) in `GlobalUndoStack::entries` so that `TrackUndoPublication` never has to grow the stack at its atomic publish — `begin` rejects a transaction whose `cursor` has reached `capacity`, and `publishAtCommit` is non-fallible.

**Any rebuild of `GlobalUndoStack::entries` must preserve that reserve.** `TrackUndo::eraseUndoEntriesForSlot` filters the stack into a local vector and move-assigns it; the move takes the local's buffer, so a rebuild smaller than the reserve (a record stop on a cleared slot leaves it nearly empty) silently drops the capacity. Consequences: `begin` rejects, `stepDeferredUndoPublication` treats that as "nothing to publish", and the stop still commits its pass through the non-undo path. The user-visible result is a stack that stops growing (undo stays at depth 2 after two overdub sessions) and an undo that falls through to the previous entry. `repositionGlobalUndoStackTipForSlot` uses `clear()` + `push_back`, which keeps the capacity and is safe; keep future rebuilds on that pattern or re-reserve explicitly.

### Deferred commit display and diagnostics

- The deferred terminal commit (`TrackPreparedStopCommit::commitPreparedStop` / `commitPreparedStopped` and the transport-stop recovery paths) must call `Loop::markAffectedDisplayCacheRanges` for the committed pass plus the interval's prepared companion ids — the same marking the synchronous stop does. `notifyCommittedContentChanged` only sets `visualCacheDirty` and leaves `dirtyBars` as the previous rebuild left it; after a `slice_clean` that set is empty, so `rebuildVisualCacheIdleSlice` takes its `slice_nodirty` early return and clears the flag **without rebuilding**, serving pre-commit notes until something else marks bars.
- Session-capture diagnostics: `#CAP,DIAG,gus,slot,kind,passId,passIds_n[,src=deferred]` at entry build, `#CAP,DIAG,gus,publish_begin,ok,phase,cursor,size,cap,passId,passIds_n` at `TrackUndoPublication::begin`, and `#CAP,DIAG,gus,drain,idle,cursor,size` when the transaction returns to Idle. A `cap` below `kUndoStackProtectedCapacity` means a rebuild dropped the reserve; `ok=0` means no entry was published for that stop.

`beginOverdubSession` commits pending note-edit actions when entering overdub while editing; it does **not** call **closeNoteEditPass** or push capture-pass undo. In-edit overdub stop folds capture into **NoteEditSession.store** and pushes one **E:** entry (live capture **`redoEditRows`**); no **OverdubPassAdded** until edit exit.

**Wrap finalize (record/overdub stop):** `Loop::finalizeCaptureWrapWindowAtStop` is the single owner for wrap-window synthetic note-offs on **capture.store** — used by **`sealCapture`** (normal stop) and **`Track::handleNoteEditFold`** (in-edit overdub stop) before merge into **NoteEditSession.store**. **`foldLiveCaptureIntoNoteEditSession`** merges only; it does not run a second wrap pass.

**Important:** clear-slot snapshot entries capture a deep-cloned pass snapshot (`PersistedLoopSnapshot`) so undo/redo never aliases live chunk refs.

### In-edit session undo (`NoteEditSessionUndoStack`)

While **NoteEditSession** is active, `handleUndo` / `handleRedo` are **session-gated** — only the **E:** stack is consulted; there is **no fallthrough** to **U:** (global pass undo) until NOTE_EDIT exits.

**Redo branch:** undo only moves the stack **cursor**; entries after the cursor stay until a **new** geometry push (`pushEntry`) or global **`pushUndoEntry`** (new pass). Triple-press redo walks the cursor forward through those entries.

**E:** entries (pool-budget §9): **`SessionUndoEntry`** = **`editRows`** (scoped pre-commit **editPass** rows) + **`NoteEditFocus`** + **`NoteEditSelection`**. Pushed at geometry-kind boundaries via **`pushSessionUndoOnKindChange`** (not per fader tick). Restore: materialize from **passes** (excluding post-push committed **editPass** ids) + **`applyNoteEditPassSequence`** + focus/selection replay — no **`cloneShared`** per step.

- Depth target **`Config::PREFERRED_SESSION_UNDO_DEPTH`** (32); pressure trim keeps at least **`MIN_SESSION_UNDO_DEPTH`** (4).
- Push checks **split-tier** admission via **`canHeapAdmitSessionUndoEntry`**: internal payload vs **`HEAP_RESERVE_BYTES`** + internal heap free; `baselineMap` / `overlapNotes` vs external memory pool free when PSRAM is available. Failed push after reclaim: **`discardEventsCache()`** + one retry.

Committed **editPass** rows store canonical **EditPass** row fields (SD v5); live **NoteEditSession.store** is materialized from **passes**; **E:** stack stores edit-scope metadata only.

**E:** vs **U:** during NOTE_EDIT — **E:** = `NoteEditSessionUndoStack` (geometry/session RAM). **U:** = global stack pass undo; sidebar **U:** counts applied pass entries for the slot. Mid-session autosave calls **`markCurrentEditBatchDurable`** so reboot after interrupted NOTE_EDIT still has **U:** depth and undo can disable persisted **editPass** rows — but **U:** is **not** reachable via the undo button while NOTE_EDIT remains active (session-gated routing below).

### Routing (`handleUndo` / `handleRedo`)

**While NOTE_EDIT active** (`isNoteEditActive()`):

1. If **E:** stack non-empty → session undo/redo (`EditSession undo` / `redo` logs); return.
2. Else → log `No session undo available` / `No session redo available`; return. **Do not** pop **U:** (no `Scoped edit pass undone`, no capture-pass disable).

**While OVERDUBBING** (DEC-038 038.1; after NOTE_EDIT gate):

1. Session stack only (`Loop` `PassId` list + live `capture.store`). Live wrap first, then disable sealed wraps. **Do not** pop **U:**.
2. Empty session → log `No overdub session undo available`; return.

**While NOTE_EDIT inactive and not OVERDUBBING:**

1. Global undo/redo for the selected slot via `TrackUndo::undoForLoop` / `redoForLoop` — any `UndoEntryKind` at stack cursor for that slot (**RecordPassAdded**, **OverdubPassAdded**, **NoteEditPassClosed**, **LoopBoundaryChange**, **ClearSlot**, …). After an overdub session stop, one **OverdubPassAdded** disables every wrap in `passIds` plus companions (DEC-038 038.2). After reboot the same unit is derived from `OverdubPass.overdubSessionIndex` (`OSI1` tail; missing tail stays one unit per pass).

**Separate input path:** `handleUndoClearTrack` / `handleRedoClearTrack` — only when the top global entry is **ClearSlot** for the slot (Button B double-press).

GPIO **Button A double-press** and MIDI record double-tap call `handleUndo()`. `TrackUndo::undoOverdub` is a test/legacy helper — not the product undo input path.

**Slot clear** prunes global undo entries for that slot (`clearUndoHistoryForSlot` in `Track::clear()`).

**Global undo depth (pool-budget):**

- Target depth **`Config::PREFERRED_UNDO_DEPTH`** (99) when chunk reserve and heap reserve are satisfied.
- **`trimUndoStackForMemory`** drops oldest entries under pressure (`freeChunkCount() <= CHUNK_RESERVE`, heap below **`HEAP_RESERVE_BYTES`**, or depth above preferred with pressure) while keeping at least **`MIN_UNDO_DEPTH`** (8). When **`cursor > 0`**, trim removes the undo-history side (oldest entry) first so the redo branch at **`cursor..end`** stays intact. When **`cursor == 0`**, the full stack is the redo branch — trim skips unless **`ABSOLUTE_MAX_UNDO_ENTRIES`** or memory pressure forces a last-resort drop.
- **`ABSOLUTE_MAX_UNDO_ENTRIES`** (512) is a hard overflow rail.
- After each trim, redo-branch drop, or slot prune: **`reclaimUnreferencedDisabledPasses`** so disabled pass chunks and **ClearSlot** snapshot clones can be freed.

---

## SD persistence

**Files:** `src/StorageManager.cpp`, `include/StorageLoopIo.h`, `src/StorageLoopIo.cpp`

### LoopSnapshot body format (LSV1) — OpenSpec 5.3 / [DEC-057](../DECISION_LOG.md#dec-057--loopsnapshot-body-format-version-1-lsv1-dual-write)

Slot **payload** (inside epoch wrapper + **SAVE** footer) may be:

| Probe | Body | Load authority | Save |
|-------|------|----------------|------|
| No `LSV1` prefix | Legacy bare `PersistedLoopSnapshot` + pass stream + edit tail | Passes via `applyLoadedLoopSlotBodyCommit` → `rebuildSlotFromLoopContent` | Legacy until `publishedSnapshotIsCurrent()` |
| `LSV1` + `formatVersion == 1` | Dual-write: `LoopMetadata` + `PersistedLoopSnapshot` (oracle) + `LoopSnapshot` | `LoopSnapshot` section via `storePublishedSnapshot`; oracle non-authoritative; GUS depth **0** | When `loopUsesLoopSnapshotBodyFormatV1ForSave`, after the bounded settle window (DEC-195) |
| `LSV1` + `formatVersion != 1` | — | **Reject** slot load | — |

**Save-time migration (no eager owner):** legacy file on SD → runtime load adopts passes →
`queueLoadedSnapshotPublish` + idle snapshot construction → next successful
`writeLoopPersisted` / deferred save emits LSV1. Slots saved before hydration
stay legacy on disk until a current published root exists.

**Root-bearing convergence (DEC-195):** the deferred body write waits (bounded, idle lane only) while a publication is
owed for the loop's current committed state, so a normal record/overdub stop persists the root on its first write. If
the window expires, the body is written passes-authoritative and the slot is recorded in
`currentSetLoopSlotRootRewritePending`; `StorageManager::serviceRootlessSlotRepersist` re-writes exactly that slot once
its root settles. A restore from SD clears the record for the restored slot. The DEC-180 rule is unchanged: an
embedded root is always proven equivalent to the passes being serialized.

**Owners:** `readLoopSnapshotBodyFormatV1` / `stepLoopSnapshotBodyFormatV1LoadParse`
(parse only, never publish); `LoadLoopJob` commit via `applyLoadedLoopSlotBodyCommit`;
deferred save LSV1 preamble/tail in `stepDeferredLoopPersist`. Boot sync load
(`CurrentSetBootLoad`) is still legacy-only.

- Per-slot loop pool entries persist **`LoopPasses`** (capture passes + **editPasses** tail) via `writeLoopPersisted` / `readLoopPersisted`.
- `writeLoopPersisted` streams capture-pass events and records max batch events through storage-loop-io test hooks; deferred Current workspace persistence retains the serialized pass chunk and resumes its payload write in at-most-512-byte slices, returning to the existing main loop between slices. SD-card internal busy latency is not thereby device-qualified.
- **STORAGE_VERSION** **5** (when **`scoped-edit-pass-payload`** ships): **loadState** rejects v1–v4; firmware starts empty. **No** edit-tail migration.
- v5 **editPasses** tail: canonical **EditPassType** **SD file record** (**NoteRef** + property fields); **no** **EditChange** on disk.
- **`startLoopTick`** is stored in each loop snapshot and restored by **`applySnapshotToLoop`** on load (phase origin for `tickPhaseInLoop`).
- Truncated or corrupt **editPasses** tails fail **`readPersistedEditsTail`** (load aborts — no silent empty edits).
- Invalid persisted **`slotLoopId`** values outside `0..MAX_LOOPS_PER_TRACK-1` are repaired to the slot pool index on load (warning logged).
- **SD slot file** capture pass prefix uses **`CapturePassSlotFileHeader`** (fixed bytes before chunk stream); RAM uses **recordPass** / **overdubPass**. See [`DEFERRED_RUNTIME_PERSISTENCE.md`](DEFERRED_RUNTIME_PERSISTENCE.md) § SD file vocabulary.
- Global undo stack is persisted in v4 (header token + entries). **SAVE** / **SVOK** SD file tokens and slot-file vocabulary: [`DEFERRED_RUNTIME_PERSISTENCE.md`](DEFERRED_RUNTIME_PERSISTENCE.md).
- After load, **`validateAndCleanupMidiEvents()`** runs once per slot with events.
- Chunk IDs are **in-RAM only** until a format version bump; save/load flattens chunk contents through the persisted snapshot path.
- `StorageManager::processDeferredSaveState` runs as background work when no track is recording/overdubbing, including while playback is active; `main.cpp` admits it through the Ring B five-owner idle cursor, and each slice yields back to the main loop before the next iteration.

---

## Build environments and diagnostics

| Env | Purpose |
|-----|---------|
| `teensy41` | Default firmware |
| `teensy41-capture-serial` | HITL / capture: `SESSION_CAPTURE=1`, `#CAP` serial lines |
| `teensy41-capture-serial-investigation-diag` | Opt-in high-volume owner diagnostics (`SESSION_CAPTURE_INVESTIGATION_DIAG=1`, `SESSION_CAPTURE_SNAPSHOT_IDLE=1`, `SESSION_CAPTURE_BPM=1`, `SESSION_CAPTURE_DRAW_SRC=1`) |
| `teensy41-capture` | Silent production-style capture build (no session serial) |
| `teensy41-capture-bypass` | Adds `BYPASS_STOP_UNDO_SAVE=1` — skips undo snapshot push and `saveState` on stop (diagnostic only) |

`teensy41-capture-serial` keeps investigation-heavy `DIAG` families disabled by default
(`SESSION_CAPTURE_INVESTIGATION_DIAG=0`, `SESSION_CAPTURE_SNAPSHOT_IDLE=0`,
`SESSION_CAPTURE_BPM=0`, `SESSION_CAPTURE_DRAW_SRC=0`) to avoid capture-ring/formatting
overhead and clock-path USB stretch in normal validation runs. Enable those lines only
in the dedicated investigation target above, or by setting an individual flag to `1`.
`DISP`, `DFRAME`, `DIAG,clockrate`, `ODUB,stop,*`, `ST`, and `VCACHE` stay on.

**Do not** add `MemoryMonitor` or full-loop validation on record/overdub stop hot paths. Idle maintenance, deferred SD save (`processDeferredSaveState`), and `HotPathTelemetry` deferred summary are wired in `main()` — deferred save runs only when **no** track is recording/overdubbing, and can continue during **PLAYING**; deferred full validate runs only when the track is not **PLAYING**, **RECORDING**, or **OVERDUBBING**. **`TrackManager::prewarmPlaybackRuntime()`** runs after early loop allocation and successful **`loadState`** so first playback tick does not allocate runtime.

Record stop calls `queueDeferredRecordRevts()` after a published commit; idle maintenance emits REVT while `PLAYING` (not only when transport is stopped). Non-`SESSION_CAPTURE` builds stub all `#CAP` / REVT macros.

### Overdub-stop memory logger (disabled by default)

Purpose: keep one reusable stop-path memory log hook available for targeted investigations without deleting/restoring call sites each time.

| Item | Location / rule |
|------|------------------|
| Call-site owner | `Track::handleNoteEditFold`, `Track::stopOverdubbing`, `Track::stopOverdubbingToStopped` call `logMemoryAfterOverdubStop(...)` |
| Logger owner | `logMemoryAfterOverdubStop` in `src/Track/TrackStopTelemetryColdHelpers.cpp` |
| Default | `kOverdubStopMemoryLoggingEnabled = false` (early return, no heap/pool query, no log emission) |
| Emitted line when enabled | `MemoryMonitor::logStatusAtAddedNotes` (`[Memory] notes=...`) |

Enable policy:

1. Keep this logger **disabled** for normal development and all latency validation runs.
2. Enable only for a scoped investigation that explicitly needs stop-path memory snapshots.
3. Re-disable immediately after the investigation commit/slice, before latency comparisons.

Rationale:

- The call sites stay stable for future investigation reuse.
- Default behavior preserves stop-path timing characteristics by avoiding memory-query work in the overdub-stop critical section.

---

## Tests (native)

| Suite | Covers |
|-------|--------|
| `test/test_loop_event_store` | Chunk append, adopt, merge, **restore deep copy** |
| `test/test_loop_stop_finalize` | Wrap-window synthetic offs, playhead close tick |
| `test/test_noteutils_reconstruct` | Display note pairing vs loop length |
| `test/test_take_capture` | Capture pass seal/publish, record vs overdub routing |
| `test/test_loop_take_survival` | Pass timeline survives rematerialize and stop finalize |
| `test/test_storage_loop_io` | SD v5 pass round-trip, **startLoopTick** apply, truncated edit tail, LSV1 round-trip / reject matrix, save-time migration fixture |
| `test/test_capture_state_guards` | Overdub **beginCapture** idempotency |
| `test/test_loop_pool` | **findById** null + slot-index fallback |
| `test/test_playback_prewarm` | Playback runtime / order prealloc stability |
| `test/test_deferred_validate_policy` | Deferred validate delay and playback/capture blocking |
| `test/test_edit_apply` | **editPasses** overlay via **applyNoteEditPass** / **applyNoteEditPassSequence** |
| `test/test_note_edit_session_undo` | **E:** **editRows** restore parity vs clone; 128-bar bounded entry memory |
| `test/test_redo_functionality` | Undo/redo stacks (host `Track`; listed in `test_ignore` for native — run on Teensy env if needed) |

Run: `pio test -e native` from project root.

---

## File index (quick lookup)

| Concern | Primary files |
|---------|----------------|
| Chunk pool + store | `LoopEventStore.h/.cpp` |
| COW + flat cache | `LoopEventBuffer.h` |
| Passes + materialize | `LoopPasses.h/.cpp`, `EditApply.cpp` |
| Loop capture/commit | `Loop.h`, `Loop.cpp` |
| Note edit session | `EditManager.cpp`, `NoteEditSession.h` |
| Stop + deferred validate | `Track.cpp` (`finalizeLoopAtStop`, `validateAndCleanupMidiEvents`, `processDeferredIdleMaintenance`) |
| Wrap-window finalize | `Utils/LoopStopFinalize.h` |
| Undo | `TrackUndo.cpp`, `GlobalUndoStack.h` |
| Undo routing | `MidiButtonActions.cpp` (`handleUndo`), `ButtonManager.cpp` |
| SD v5 passes I/O | `StorageLoopIo.h/.cpp`, `StorageManager.cpp` |
| Main idle hooks | `main.cpp` |
| Display notes | `Utils/NoteUtils.cpp` |

---

## Common mistakes (for agents)

1. **Using shallow copy for undo restore** — pass snapshots must deep-clone chunk refs when captured/restored.
2. **Full `validateAndCleanupMidiEvents` on stop** — replaced by `finalizeLoopAtStop` + idle deferral for long loops.
3. **Treating `midiEvents()` as canonical storage** — **passes** + **NoteEditSession.store** are source of truth; `passesMaterializedStore_` is derived.
4. **Treating `midiEvents()` writes as canonical** — they are derived-cache-only; canonical loop ownership remains in passes.
5. **Assuming SD stores chunk IDs** — v4 persists pass-shaped snapshots; do not read/write chunk IDs to disk without a format version bump.
6. **Healing incomplete current `LoopSnapshot` membership in consumers** — do not restore `mergeOmitted` / NoteId heal on `from=snapshot` source-view, draw-source gather, or visual/idle/adopt. Fix publish hand-off (`handoffLiveRecordProgressToCommittedPass`) instead. Sealed `applyPendingNoteChangesToDisplayNotes` after a seed is still required.
6. **Confusing `reconstructNotes` with storage validation** — UI wrapping ≠ committed event cleanup.
7. **Reintroducing Take / `takes[]` / `commitTake()` names** — use **passes**, `commitCapturePass()`, **RecordPassAdded** / **OverdubPassAdded**.

## Boot metadata recovery

See [automatic runtime metadata repair](../Authority/Architecture/Storage.md#automatic-runtime-metadata-repair-at-boot)
for DEC-089 — boot metadata repair: prerequisites, preserved files, replacement
settings, failure hold and host/device verification boundary. This does not repair
corrupt note content or recover original global undo chronology.

### Record finalization and playback invalidation

A deferred Record job can coexist with active playback or a live successor.
`Track::invalidatePlaybackMergedMidiEvents` preserves that job's scratch,
destination and MIDI output barrier; an ordinary cache/playhead reset does not
request transport Stop. Explicit transport Stop still retargets the Record job
through `requestDeferredOverdubStopToStopped`, silences output and resolves the
stopped state. The existing overdub invalidation recovery is unchanged.

### Overdub Stop edge and deferred finalization (DEC-233)

An accepted overdub Stop closes that interval's input on the press, independently of finalization
availability. `Track::stopOverdubbing` leaves `TRACK_OVERDUBBING` for PLAYING (STOPPED when transport
Stop wins) and keeps the interval's own slot/interval/LoopId/phase, producer rows, open-note
reservations, held notes, pending changes, preview and session-exit claim. The accepted latch's
`phaseTick` is the musical boundary: `driveAcceptedInteraction` passes it to `job.phaseTick`, so a
retry clock never re-derives the close. A repeated Stop is a no-op and never restamps it.

The canonical copy target is **not** a condition for owning the stopped input. Descriptor/cut
resources (custody destination, capture staging role, transfer row, session-exit destination, signed
credits) are still proved at admission; `bindCaptureStopWorker` requires an empty, unowned canonical
output and is retried on ordinary deferred turns through `replenishEmptyCanonicalCaptureOutput`. A
populated output or a foreign owner is left intact and stays an observable wait -- never cleared to
force a pass.

`Track::startOverdubbing` hands a retained Stop off before it resets staging, preview or the
session-exit claim. Only genuine physical exhaustion retains a distinct successor Start beside the
Stop (the latch's `successorStart` bit); after the Stop binds, that intent transfers into the existing
Start carrier against the post-binding interval identity and is driven while the predecessor job is
still queued. Slot switches wait for this slot's own unbound Stop; transport Stop retargets it to
STOPPED while preserving its first phase and its held-note closure state across `sendAllNotesOff`.
The display composes the input-closed producer as a frozen source at the closure phase
(`Track::inputClosedOverdubPreviewForSlot`), never as a live playhead tail; a successor's own open
notes keep growing.
