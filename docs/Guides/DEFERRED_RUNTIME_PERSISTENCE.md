> **Historical — the legacy runtime (removed in E9.8d, 2026-11-11).** This guide documents the legacy v3 runtime, its owners and its test tooling, none of which is in the firmware any more; `teensy41-capture-serial` now builds the fixed-memory engine. Kept as history: do not apply its APIs, limits, gestures or procedures to the engine. Current runtime: [FIXED_MEMORY_ENGINE.md](FIXED_MEMORY_ENGINE.md) (structure, limits, diagnostics), [ENGINE_UI_UX_GUIDE.md](ENGINE_UI_UX_GUIDE.md) (controls and screens), [ENGINE_STORAGE.md](ENGINE_STORAGE.md), [ENGINE_TIMING.md](ENGINE_TIMING.md).

# Deferred runtime persistence and chunk-bounded SD save

Agent-oriented map of how loop state is written to SD after runtime events (record/overdub stop, undo, clear, autosave). Read this before changing `StorageManager`, `StorageLoopIo`, or any call site that used to invoke synchronous `saveState()`.

For the unified RAM + SD mental model and proposed continuous-runtime-persistence evolution, see [`RUNTIME_STORAGE_AND_PERSISTENCE.md`](RUNTIME_STORAGE_AND_PERSISTENCE.md). For the in-RAM chunk pool, capture lifecycle, and undo COW rules, see [`LOOP_MIDI_STORAGE_AND_VALIDATION.md`](LOOP_MIDI_STORAGE_AND_VALIDATION.md).

Deferred capture-stop publication: `Track::processDeferredOverdubStopGrain` requests persistence
through the existing `requestLoopSlotPersistAndSaveState` helper only after a successful atomic transfer. It marks and
admits the validated job's Track/slot, then wakes the deferred writer. Playing, Stopped,
retargeted raw-only and superseded-causal-base transfers use this boundary; cleanup cannot
replay it. Live successor capture or UI selection does not redirect the request. Queue admission
is a request for later serialization, not proof that the committed revision has reached SD.
Record uses the same deferred chain: `stepDeferredRecordPublication` publishes the immutable
pass, queues its Snapshot/persistence work, and releases the interaction FIFO synchronously.
The slot-owned presentation retains frozen-reader/root-return and bounded extent-release duties
independently; FIFO empty is not a persistence-idle or reader-retirement fence. See
[Record finalization and presentation lifetimes](../Authority/Architecture/Playback.md#record-finalization-and-presentation-lifetimes).

---

## Problem this solves

Long record/overdub passes leave **~12–16 KiB RAM2 free** at stop. A synchronous full-state save previously:

1. Flattened large pass trees into RAM2 `std::vector`s.
2. Competed with display reconstruction and undo snapshot work on the same heap.
3. Could exhaust RAM2 and crash before `PERS,result,...,ok`.

The fix is two-part:

| Layer | Mechanism |
|-------|-----------|
| **M1 — headroom** | External-memory-first length-scaling buffers + internal-heap floor admission (`LoopEventStore::hasInternalHeapHeadroomForNonCriticalWork`) |
| **M2 — writer** | Central **deferred save** — one bounded SD slice per main-loop iteration, chunk-sized working set |
| **M3 — CurrentSet (v6)** | Deferred FSM writes `MidiLooper/current/workspace.bin` + per-slot `loop_TT_SS.bin` (not monolithic `/midilooper_state.raw`) |

In-RAM MIDI events still live in the **PSRAM chunk pool** (`LoopEventStore`). SD persistence **streams** those chunks without building a full-loop flat buffer in RAM2.

---

## SD layout (v6 CurrentSet)

Runtime deferred saves target **`MidiLooper/current/`**:

| File | Content |
|------|---------|
| `workspace.bin` | Epoch/provenance record; v6 interim runtime bundle lives under `temp/runtime.bundle.bin` until transport/global split |
| `loop_TT_SS.bin` | One slot per file under `slots/` (`loop_00_07.bin`, …); `StorageLoopIo` payload + **SAVE** token (see below) |

Atomic write pattern per file: `.tmp` → verify **SAVE** token at file end → rename.

Boot: `loadState` → `MidiLooper/current/`; on failure → latest recovery checkpoint → newest SavedSet under `sets/archive/` → empty. v5 `/midilooper_state.raw` migrates once to CurrentSet then quarantines to `/state.bad.{millis}`.

### Persistence tokens: **SAVE** and **SVOK**

**Token** means a **fixed 4-byte ASCII tag** written when an SD save finishes, so load/validate can reject truncated `.tmp` files. The tag **is** the four letters on disk — not a separate abstract id. Use **SAVE** / **SVOK** in docs and logs; reserve **marker** for loop tick / timeline semantics elsewhere.

| Token | Where | Bytes on SD (LE u32) | Meaning |
|-------|--------|----------------------|---------|
| **SAVE** | Last 4 bytes of each CurrentSet epoch file (`runtime.bundle.bin`, `loop_TT_SS.bin`, …) | `'S' 'A' 'V' 'E'` → `0x45564153` | Deferred save completed this file |
| **SVOK** | First u32 of the 12-byte REVPK02 footer on `sets/S####/v####.bin` | `'S' 'V' 'O' 'K'` → `0x53564F4B` | Revision snapshot pack valid (“snapshot OK”) |

**CurrentSet slot file:**

```text
[epoch header]  optional 10 B when v6 epoch wrapper present (epoch u32, schema u16, CRC u32; measured 2026-11-05)
[payload]       StorageLoopIo slot body: legacy pass stream **or** LSV1 dual-write (DEC-057)
[4 B]           SAVE
```

**REVPK02 revision footer (12 B at end of `v####.bin`):**

```text
SVOK           u32   must match ASCII SVOK
payloadCrc32   u32   CRC over full chunk payload stream
fileSize       u32   total file size (must match SD size)
```

**Verify:** seek to last 4 bytes (CurrentSet) or read footer (revision); compare **SAVE** or **SVOK** before parsing payload. Write each token **once** per file — a second **SAVE** in the payload corrupts load (revision load bug, 2026-06-27).

**Code:** `CurrentSetStorage::kSaveFileToken` (**SAVE**); `RevisionPackedBlob::kRevisionSvokFileToken` / `RevisionFooter::svokToken` (**SVOK**).

### SD file vocabulary

Data lives in two places — name which one you mean:

| Layer | Domain | Examples |
|-------|--------|----------|
| **RAM** | Live loop MIDI — **capture**, **passes**, **editPasses**, PSRAM **chunks** | `Loop::passes`, `NoteEditSession.store`, `LoopEventStore` |
| **SD card** | Files under `MidiLooper/` on the Teensy **SD card** (FAT) | `loop_TT_SS.bin`, `workspace.bin`, `sets/S####/v####.bin` |

| Term | Meaning | Code examples |
|------|---------|---------------|
| **FileToken** | 4-byte ASCII file footer — **SAVE** or **SVOK** | `kSaveFileToken`, `kRevisionSvokFileToken`, `writeSaveFileToken` |
| **FileHeader** | Fixed bytes at start of a file or revision chunk section | `EpochFileHeader`, `RevisionHeader`, `ChunkHeader` |
| **Pass file header** | Fixed bytes before one capture/overdub pass body in a **slot file** — always use full name | `CapturePassSlotFileHeader`, `writeDeferredCapturePassHeader` |
| **Directory entry** | Fixed index row — always spell out entity + `Entry` | `RevisionLoopSlotDirectoryEntry` |
| **FileBytes** | Exact SD bytes (CRC / streaming) | `revisionChunkHeaderFileBytes`, `measureLoopSlotFileBytes` |
| **Chunk** | Variable REVPK02 section or RAM PSRAM event chunk — always qualify | revision **LoopSlot** chunk; RAM **chunk** ID |
| **Epoch** | Workspace save generation counter | `currentEpoch`, `sourceEpoch` |
| **Slot file** | One loop on SD (`loop_TT_SS.bin`) | `writeLoopPersisted` / `readLoopPersisted`; LSV1 when `loopUsesLoopSnapshotBodyFormatV1ForSave` |
| **LoopSnapshot body format** | LSV1 payload inside slot file (not the epoch wrapper) | `writeLoopSnapshotBodyFormatV1` / `stepLoopSnapshotBodyFormatV1LoadParse` |

**Naming rule:** prefer the **longer spelled-out identifier** so the entity and scope are readable (`CapturePassSlotFileHeader`, not `PassHeader`). Directory/index rows end in **`Entry`** (`RevisionLoopSlotDirectoryEntry`, not `SlotIndexEntry`).

Private encode structs in `.cpp` use `*FileLayout` + local `fileLayout` (`toFileLayout` / `fromFileLayout`).

**Integration:** “wire GPIO in `main`” → **connect** / **hook up** / **integrate** (not SD vocabulary).

---

## Central routing

Runtime code **must not** call `StorageManager::saveState()` on the hot path. It calls **`requestDeferredSaveState()`**, which queues work consumed by **`processDeferredSaveState()`** in `main.cpp` **after** MIDI/clock/playback servicing.

**`saveState()`** is a maintenance entry point only: it queues (or continues) a deferred save and **drains every slice synchronously** until `PERS,result,...,ok` or failure. There is no second on-disk format or duplicate writer — one chunk-bounded FSM serves both paths.

```mermaid
flowchart TB
  subgraph triggers [Runtime triggers]
    RS[record/overdub stop]
    UR[undo / redo]
    CL[clear track / slot]
    LE[loop edit debounce]
    EA[edit autosave]
    CS[clock source change]
    TM[track manager mutations]
  end
  triggers --> REQ[requestDeferredSaveState]
  REQ --> Q[deferredSavePending]
  Q --> PROC[processDeferredSaveState]
  PROC -->|one slice / loop iter| SD[(MidiLooper/current/)]
  SD --> META[workspace.bin]
  SD --> LOOP[loop_TT_SS.bin]
  META --> CM[SAVE token]
  LOOP --> CM
```

### Call sites (request only)

| Source | When |
|--------|------|
| `Track::finalizeCommitSideEffects` | Record/overdub stop published |
| `Track::advanceStateAfterRecordStop` / overdub entry paths | State advance with optional heap sample |
| `TrackUndo.cpp` | After undo/redo applied |
| `TrackManager.cpp` | Clear slot, track lifecycle |
| `MidiButtonActions.cpp` | Clear / destructive actions (`requestDeferredSaveState` after clear; pending-save race may `saveState()` drain first) |
| `LoopEditManager.cpp` | Loop length edit debounce flush |
| `ClockManager.cpp` | Clock source transition |
| `StorageManager::processEditAutosave` | Periodic edit dirty flush |

`requestDeferredSaveState(state, admissionHeap)` accepts an optional **stop-path heap sample**. When provided, admission uses that sample instead of calling `getInternalHeapFreeBytes()` from the main loop (avoids re-entrant heap walks during save slices).

---

## Scheduler rules (`processDeferredSaveState`)

### Bounded forward save serialization

The LSV1 tail's existing gather grain now checks at most16 membership buckets/pages
and processes at mostone populated page. Null buckets no longer require one owner
opportunity each. `maxGrains=1` and the worker/main cadence and time budgets stay.
Payload writes resume with existing scalar record/bar/byte cursors, assemble at
most512 local output bytes and acknowledge cursor progress only after sink success;
they do not replay the already-emitted prefix. The monolithic writer remains the
byte-equivalence oracle and compatibility path.

Revision layout records occupied identities without serializing to measure. Private
LoopSlot lengths are patched from actual output before final SlotIndex/footerCRC
and validation; one completed body patch yields. Failed patch cannot publish
catalog/provenance. Format, source admission and streamed CRC convention are unchanged.
No new resident cache/buffer or scheduler. Local native reduction: sparse24bar
fixture3102→199turns with identical bytes. Approved optimizedimage is now installed:
matching41tail/152bar workload Save44.656534→14.862218s (3.0047×faster); owner confirmed
responsive visible completion and acceptable wait. This is one stopped checkpoint
workload, not a general deadline or full hardware byte-parity guarantee.
[I4 — measured hardware comparison](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/evidence/2026-10-12-i4-ui-storage/OPTIMIZED-HARDWARE.md).
[DEC-118 — bounded forward save serialization](../DECISION_LOG.md#dec-118--bounded-forward-save-serialization) /
[I4 — local execution and device gate](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/evidence/2026-10-12-i4-ui-storage/SERIALIZER-OPTIMIZATION.md).

Main-loop admission uses `MidiServiceDrain::serviceDeferredPersistenceTurn`: workspace
work **or pending/in-progress revision commit/load** receives the existing guarded
Persistence owner opportunity. `hasDeferredSaveWork()` remains workspace-only.
Idle workspace priority, owner rotation, heavy-load-frame, post-overdub/STOPPING
denials and the sealed-chunk route are unchanged; the worker retains its own
SD/load/capture gates and budgets. Admission is not job completion.

After revision validation, the header-only patch reopens the validated temp with
`FILE_WRITE_BEGIN`, checks its unchanged size and seek success, and preserves its
payload/footer before atomic publication. `openForRewrite` remains destructive
by design and is never used for that header-only update. The existing streamed
CRC convention is unchanged; the one-shot buffer helper is not its equivalent.
[I4 — local checkpoint repair and device gate](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/evidence/2026-10-12-i4-ui-storage/ADMISSION-FIX.md).

1. **Cooperative budget during capture** — when any track is `RECORDING` or `OVERDUBBING`, persistence runs with `Config::maxPersistenceMicrosActive` (~300 µs) per main-loop call instead of a transport hard block (DEC-020 Phase 3). At most one finite-state-machine sub-step per call while capture is active. A 300 µs budget checked between steps does not bound `LoopPersist` `VerifyAndRename` (`atomicRenameTempFile`).
1b. **Persist / snapshot same-turn exclusion** — while PLAYING or OVERDUBBING and both persist and first-record snapshot are pending, each main-loop turn runs one owner. Mid-pass chunk persist during capture is unchanged. `VerifyAndRename` stays one SD step.
2. **Admission** — before `dispatch`, checks **current** `getInternalHeapFreeBytes()` via `hasInternalHeapHeadroomForNonCriticalWork`. The optional stop-path `admissionHeap` from `requestDeferredSaveState` is **telemetry only** (`PERS,request`, `PERS,defer`, `PERS,dispatch`). Below floor: `PERS,defer,...,heap_floor` and retry next idle iteration. Once `deferredSaveInProgress`, slices run to completion without re-gating.
3. **One logical step per call** — each invocation advances at most one sub-step (header field, a ≤512-byte capture-pass payload write slice, one undo entry fragment, etc.). The active chunk identity and byte offset remain owned by the existing loop-write continuation until the complete chunk is written; CRC advances only with successful slices.
4. **Display** — `isDeferredSaveActive()` reflects active SD-I/O windows in the current slice, not whole-job queued/in-progress state.
5. **Dirty flags** — edit/loop dirty state clears only after **`PERS,result,...,ok`**. Failed or incomplete saves leave dirty set for retry.
5b. **A failed workspace completion is discharged, not retried in place (DEC-091).** The completion sub-steps
   (`PatchLastActiveUnix`, the bundle CRC refresh, `workspace.bin`) are deterministic, so re-queueing the
   `FinalizeWorkspace` item **at the queue head** could never succeed: it blocked every other persistence item
   and kept `hasDeferredSaveWork()` true for the rest of the boot, which refuses the save-new-set pre-flight
   and makes the read-only slot-payload observation answer `busy`. A failure there now reports once
   (`PERS,result,...,failed`, `failedAtMs`, the `ERROR:` line) and discharges the item into the queue's
   terminal tombstone; the per-slot dirty set is left as the failure found it, so the next save trigger
   re-writes everything owed. Body/bundle item failures (`LoopPersist`, `TrackMeta`/`SlotMeta`/
   `WorkspaceFooter`) keep the front-requeue: there the retry is the content-durability intent, and bounding
   it is a separate decision.

Placement in `src/main.cpp`:

```cpp
// After transport / handleMidiInput() and display update:
StorageManager::processDeferredSaveState(looperState.getLooperState());
```

### Sidebar save status indicator

`DisplayManager::drawSidebar` draws a **4-dot row** below the undo field (bottom-right). One combined channel reflects deferred save phase via `StorageManager::getDeferredSaveDisplayStatus(nowMs)`:

| Phase | Visual |
|-------|--------|
| Idle | dots off |
| Pending | all dim (queued, e.g. heap-floor deferred) |
| InProgress | one bright dot rotates every ~200 ms |
| Completed | all bright ≤800 ms after `PERS,result,...,ok` |
| Failed | all mid brightness ≤800 ms after failed result |

Capture builds emit `#CAP,SAVE,<phase>,rotateStep` on phase transitions only.

---

## Save stage FSM

Top-level stages (`DeferredSaveStage` in `StorageManager.cpp`):

| Stage | Content |
|-------|---------|
| `CurrentSetMeta` | v6 meta header + BPM, looper state, master length, track count |
| `TrackHeaderAndSlots` | Per-track header + slot metadata (enabled, muted, loop id) |
| `CurrentSetLoopSlot` | Per-slot `loop_TT_SS.bin` via `stepDeferredLoopPersist` / `StorageLoopIo`; clean slots are skipped via CurrentSet dirty tracking. Slot-temp finalize grains token write, body CRC at `kEpochFileCrcSliceBytes`, header CRC, then verify/rename — same as `CurrentSetCompletion`. |
| `Footer` | Selected track, active loop indices, undo magic, then empty GUS headers (DEC-035 Stage 3 — no live-stack walk) |
| `UndoStacks` | Leftover in-flight stage only: writes empty GUS headers per track. New saves finish in Footer. |
| `CurrentSetCompletion` | One persist step per sub-stage: patch `lastActiveUnix`; `runtime.bundle.bin` body CRC at `kEpochFileCrcSliceBytes`; write epoch CRC; write `workspace.bin`; optional legacy quarantine. `PERS,result,...,ok` when Idle. |

Nested cursors (`deferredSaveTrackCursor`, `deferredSavePoolCursor`, `deferredSaveChunkCursor`, `deferredSaveUndoEntryCursor`, …) resume mid-stage on the next main-loop call.

Telemetry: `#CAP,PERS,<phase>,duration_us,heap_before,heap_after,<detail>` plus `PERS,slice,...` per sub-step when `SESSION_CAPTURE` is enabled.

---

## Chunk-bounded loop pool write

**Files:** `src/StorageLoopIo.cpp`, `include/StorageLoopIo.h`

Capture passes persist as **chunk refs**, not flattened RAM buffers:

- `writeCapturePassChunkStream` reads at most **`LoopEventStoreConfig::CHUNK_CAPACITY` (256)** events into `deferredSaveMidiBatch` (`ExternalMemoryFirstAllocator<MidiEvent>`) per slice.
- Pass headers and edit tails write in separate deferred sub-stages (`DeferredLoopWriteStage`).
- Native gate: `test_64_bar_save_completes_at_ram2_floor_with_bounded_batch` asserts max batch ≤ `CHUNK_CAPACITY`.

Load path validates the completion marker and can **quarantine** a partial file on failure (`quarantineStorageFile`).

### Body format: settle window and root-bearing convergence

Two rules decide whether a slot body carries an embedded root (DEC-074 RC2, DEC-180, DEC-195):

1. **Settle window.** `deferUnsettledLoopPersist` asks `decideLoopPersistBodyFormat`. `AwaitSettled` returns while the
   loop has a snapshot publication **owed for its current committed state** (`hasPendingSnapshotPublish()`), even
   though the selected root is still one revision behind — which is always the case at the save's `Header` stage,
   because every record/overdub stop admits the save from the commit, before its publication exists. The wait writes
   nothing, leaves the stage at `Header`, closes the slot temp file (no SD handle across the wait), and is bounded by
   `kLoopPersistSettleWaitMs` **and** `kLoopPersistSettleMaxDeferrals` (whichever comes first). A **synchronous drain**
   (`saveState()`, the clear path) never waits: it runs inside a user gesture.
2. **Root-bearing convergence.** At slot finalize the write records `currentSetLoopSlotRootRewritePending[track][slot]`
   when the body carried no root for a slot that holds committed passes. `StorageManager::serviceRootlessSlotRepersist`
   (called once per idle turn beside the persistence turn in `main.cpp`) re-admits exactly that slot through
   `markLoopSlotMaterialDirty` + `admitLoopSlotPersist` + `requestDeferredSaveState` once the slot's root is settled,
   clearing the record first so a failure cannot loop. A restore from SD clears the record for the restored slot.

The writer's admission is unchanged: a body embeds a root only when that root is proven equivalent to the passes being
serialized. Convergence is one extra slot-body write per take, on the idle lane.

---

## Boot load sequence

Full cold-boot ordering (sync load, deferred slot restore, USB Host deferral, `BOOT,*` telemetry): **[`BOOT_LOAD.md`](BOOT_LOAD.md)**.

## Boot after long save

**`stabilizeBootMemoryAfterLoad()`** (called from load):

- If heap < reserve after loading a long loop: clear undo stacks (loop data intact), skip playback prewarm.
- Prevents first `displayManager.update()` from allocating on an empty heap.

---

## External-memory-first buffers (M1)

**File:** `include/Utils/ExternalMemoryFirstAllocator.h`

Length-scaling containers use `ExternalMemoryFirstAllocator` (`extmem_malloc` first, `malloc` fallback):

- `NoteUtils::CachedNoteList`, `PlaybackOrderVec`, `LoopPasses` materialize temporaries
- `GlobalUndoStack` entry vector
- `VisualCache.notes`, `CapturePreview.notes`, `DisplayManager::liveDisplayNotes`
- `NoteUtils::DisplayNoteVec` / `reconstructDisplayNotes()` for playback display
- `StorageManager::deferredSaveMidiBatch`

**Display note:** playback display prefers **`visualCache.notes`** (built from `mergeActiveCapturePasses`) over re-reconstructing the full materialized view when heap is tight after overdub stop.

---

## Internal-heap floor constants

| Constant | Value | Role |
|----------|-------|------|
| `Config::HEAP_RESERVE_BYTES` | 32 KiB | Edit admission, general reserve |
| `LoopEventStoreConfig::INTERNAL_HEAP_SAFETY_FLOOR_BYTES` | 12 KiB | Deferred save / non-critical growth admission |

HITL baseline asserts `heap_before ≥ 12288` at `record_stop` entry for runs ≥ 48 bars (`scripts/host_midi_automation_baseline.py`).

---

## Tests and HITL gates

| Gate | Command / artifact |
|------|-------------------|
| Native full matrix | `pio test -e native` |
| Pool + bounded save | `test_pool_budget`, `test_storage_loop_io` |
| 48/64 record-only, 64+64 overdub | `scripts/host_midi_automation_baseline.py` + serial capture |
| Undo/redo after long overdub | default `--undo-redo-delay-ms 3000` (wait for `PERS,result,ok`) |

Spec: `openspec/specs/long-record-memory-headroom/spec.md`.
