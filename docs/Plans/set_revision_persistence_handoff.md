# Handoff — Set / Revision persistence

**Date:** 2026-06-27 (updated 2026-08-10 — overlay shipped; remaining scoped)  
**OpenSpec:** [`set-revision-persistence`](../../openspec/changes/archive/2026-12-20-set-revision-persistence/)  
**Architecture plan:** [`set_revision_persistence_architecture_enhancement.md`](set_revision_persistence_architecture_enhancement.md)  
**Status:** Core + overlay **4.1–4.7 shipped** on `dev`. **§4.8–4.10 parked** (2026-08-14) — active work is DEC-035 Layer D overdub rebuild; WIP stashed on `feature/set-revision-loop-picker`. §3.9 parked.  
**Apply:** `/opsx:apply` on [`tasks.md`](../../openspec/changes/archive/2026-12-20-set-revision-persistence/tasks.md) for §4.8+ only.

---

## One-line goal

**Current** (mutable, epoch-based) + **Sets** (immutable revisions). Save appends packed `v####.bin` (REVPK02 chunk stream) via deferred FSM; Current unchanged after Save. Extend existing pass/chunk storage — **no** StorageManager / LoopPasses rewrite.

---

## What is done (tasks 1.x–2.x, 3.1–3.8, overlay 4.1–4.7)

### Section 1 — metadata + catalog + REVPK02

| Task | Deliverable |
|------|-------------|
| 1.1 | SD file layouts: `WorkspaceMetaRecord`, `SetCatalogIndex`, `SetMetaRecord`, `EpochFileHeader`; pass header `CapturePassSlotFileHeader` |
| 1.2 | `SetRevisionCatalog` — current catalog `catalog.bin`, per-Set `set.bin`; legacy SavedSet sequence index retains `index.bin`; revision id on COMPLETE only (DEC-120 — one owner per persisted Set index path) |
| 1.3 | Monotonic Set id; failed revision reuses id |
| 1.4 | `RevisionPackedBlob` — **REVPK02**: 128 B header, typed chunk stream (`Transport` / `LoopSlot` / `SlotIndex`), 12 B CRC footer |
| 1.5 | Native: `test_set_revision_persistence` (28 tests) |

**New modules:** `PersistenceLayout`, `PersistenceSchema`, `CurrentWorkspaceStorage`, `SetRevisionCatalog`, `RevisionPackedBlob`

**REVPK02 layout (LMDB-inspired mental model — not an LMDB port):**

```text
[Header]     chunkCount, payloadSize, sourceEpoch, …
[Chunks]     Transport → LoopSlot(s) → SlotIndex (directory written last)
[Footer]     SVOK + payloadCrc32 + fileSize  (see DEFERRED_RUNTIME_PERSISTENCE.md § Persistence tokens)
```

`LoopSlot` bodies use `StorageLoopIo` v5 **slot file layout** (`recordPass`, `overdubPasses[]`, `editPasses[]`) streamed to SD on commit (task 3.6).

OpenSpec **pros/cons** (format vs MIDI timing): `proposal.md` + `design.md` § REVPK02 vs REVPK01.

### Section 2 — current workspace on SD

| Task | Deliverable |
|------|-------------|
| 2.1 | Epoch headers on current files; `workspace.bin` at deferred-save completion |
| 2.2 | Roots `/MidiLooper/current/` + `/MidiLooper/sets/`; deferred FSM retargeted |
| 2.3 | `SlotSummary[8]` in `workspace.bin` for overlay preview |
| 2.4 | Native: epoch valid/invalid; dirty = `currentEpoch != lastCommittedEpoch` |

### Section 3.1 — revision commit (shipped)

| Item | Detail |
|------|--------|
| FSM | `REQUEST → SNAPSHOT → WRITE → VALIDATE → CATALOG_UPDATE → COMPLETE` on deferred infrastructure |
| API | `StorageManager::requestCommitRevision()`, `hasRevisionCommitWork()`, `isRevisionCommitActive()` |
| Budget | `Config::maxPersistenceMicrosActive` (300µs) while PLAYING/RECORDING/OVERDUBBING |
| WRITE | REVPK02 chunk stream — LoopSlots via `StorageLoopIo` pass shapes; Transport opaque copy interim |
| VALIDATE | Header CRC + payload CRC + **SVOK**; patch `revisionId` + `chunkCount` on header |
| COMPLETE | Updates `lastCommittedWorkspaceEpoch` (= live `currentWorkspaceEpoch`), `workspaceDerivedFromSetId/RevisionId`, `workspace.bin` |
| Block | Revision blocked while deferred `current/` save active (`rev_blocked` serial) |

**Firmware helpers:** `appendRevisionCommitPayloadCrc`, `computeRevisionCommitPayloadCrcFromFile` (footer CRC from on-disk payload — fixes incremental CRC mismatch on Teensy).

**Stale provenance:** if `workspaceDerivedFromSetId != 0` but `set.bin` missing, commit allocates new Set id.

### HITL — revision commit save (with cleanup)

| File | Role |
|------|------|
| `scripts/hitl/scenarios/revision_commit_save.py` | Transport stop → deferred idle → `!REV_COMMIT` → `!REV_CLEANUP` |
| `scripts/hitl/verify/revision_commit_save.py` | Serial: `rev_request`, `rev_hitl_arm`, `rev_dispatch`, `rev_complete`, `rev_cleanup ok` |
| `scripts/hitl/deferred_save_idle.py` | Wait for `PERS,result,ok` before commit |
| `scripts/hitl/registry.py` | Preset `revision_commit_save` |

**SESSION_CAPTURE hooks** (`main.cpp`, `StorageManagerHitlSerial.cpp`): `!REV_COMMIT`, `!REV_CLEANUP`; telemetry `rev_*` via `#CAP,PERS,…`.

```bash
.venv/bin/python scripts/host_midi_hitl.py run --preset revision_commit_save \
  --midi-out "Teensy" --midi-in "Teensy" \
  --serial-port /dev/cu.usbmodem154944801 \
  --track-number 5
```

**Verified 2026-06-27:** PASS (`S0001_v0001`, cleanup restores catalog/workspace).

### Section 3.2 — revision load (shipped 2026-06-27)

| Item | Detail |
|------|--------|
| FSM | `VALIDATE → WRITE (new epoch) → ReloadRam → COMPLETE` on deferred infrastructure |
| API | `requestLoadRevision()`, `hasRevisionLoadWork()`, `isRevisionLoadActive()` |
| VALIDATE | Stream footer CRC + chunk walk from SD (no 4 KB full-file buffer) |
| WRITE | New Current epoch; copy Transport + LoopSlots; empty slots get deferred empty loop wire |
| Transport missing | Default `runtime.bundle.bin` from SlotIndex (`occupied`, `loopLengthTicks`); LoopSlots still restore |
| Commit fix | Transport chunk header written when `readPos == 0`; bundle body size without strict epoch match |
| SlotIndex | Occupied slots only; `loopLengthTicks`, `noteCount`, `bars` at commit |
| Display | `consumeRevisionLoadDisplayRefreshPending()` → invalidate live + visual caches |
| Provenance | `derivedFromSetId/RevisionId` updated in ReloadRam; `workspace.bin` written |

**SESSION_CAPTURE hooks:** `!REV_LOAD <setId> <revisionId>`; `rev_load_request`, `rev_load_dispatch`, `rev_load_complete` (detail may include `,default_transport`).

### HITL — revision load

| File | Role |
|------|------|
| `scripts/hitl/scenarios/revision_load.py` | Transport stop → `!REV_COMMIT` → `!REV_LOAD` → `!REV_CLEANUP` |
| `scripts/hitl/scenarios/revision_load_post_record.py` | Skip transport prelude (after base record save) |
| `scripts/hitl/verify/revision_load.py` | Serial: commit + load `rev_*` lines, `rev_cleanup ok` |
| `scripts/hitl/registry.py` | Presets `revision_load`, `revision_load_record` (= `base` + post-record) |

```bash
# Empty-workspace smoke (no loop data):
.venv/bin/python scripts/host_midi_hitl.py run --preset revision_load \
  --midi-out "Teensy" --midi-in "Teensy" \
  --serial-port /dev/cu.usbmodem154944801 --track-number 5

# Record baseline → commit → load (loop data):
.venv/bin/python scripts/host_midi_hitl.py run --preset revision_load_record \
  --midi-out "Teensy" --midi-in "Teensy" \
  --serial-port /dev/cu.usbmodem154944801 --track-number 5
```

**Verified 2026-06-27:** `revision_load_record` PASS — base record on track 5, `rev_load_complete` `S0001_v0019`.

Use `--skip-hitl-cleanup` when debugging failed load. Optional dev `!REV_NUKE_SETS` via `--nuke-sets-before-run` (not default).

### Naming (locked on SD)

| File | Path |
|------|------|
| Workspace record | `/MidiLooper/current/workspace.bin` |
| Runtime bundle (interim) | `/MidiLooper/current/temp/runtime.bundle.bin` |
| Slot loops | `/MidiLooper/current/slots/loop_TT_SS.bin` |
| Catalog | `/MidiLooper/sets/index.bin` |
| Per-Set metadata | `/MidiLooper/sets/S####/set.bin` |
| Revision snapshot | `/MidiLooper/sets/S####/revisions/v####.bin` |

### Verification (green as of 2026-06-27)

```bash
pio test -e native
pio test -e native -f test_set_revision_persistence
openspec validate set-revision-persistence
pio run -e teensy41-capture-serial             # ask before upload
# HITL: revision_commit_save preset (see above)
```

### Section 3.3 — SNAPSHOT epoch freeze (shipped 2026-06-27)

| Item | Detail |
|------|--------|
| Source epoch | `resolveCompletedWorkspaceEpochForRevisionSnapshot` — idle: `currentWorkspaceEpoch`; deferred save in progress: `deferredSaveWorkspaceEpoch - 1` |
| Post-snapshot | `currentWorkspaceEpoch = sourceEpoch + 1` at SNAPSHOT; rollback on commit failure |
| Runtime bundle | Same epoch cap as loop slots via `slotSourceFileReadableForRevisionCommit` |
| Native | `test_revision_snapshot_source_epoch_*`, `test_revision_snapshot_bumps_live_epoch` |

### Section 3.4 — lastCommittedEpoch sync (shipped 2026-06-27)

| Item | Detail |
|------|--------|
| COMPLETE | `lastCommittedEpoch = currentWorkspaceEpoch` (clears dirty after 3.3 snapshot bump) |
| Deferred save | Writes `workspace.bin` with existing `lastCommittedEpoch` — no sync on epoch save |
| Load | ReloadRam sets `currentEpoch == lastCommittedEpoch` to new loaded epoch |
| Native | `test_last_committed_sync_after_revision_commit_complete_clears_dirty`, deferred-save dirty scenario |

### Section 3.5 — PLAYING budget + no materialize (shipped 2026-06-27)

| Item | Detail |
|------|--------|
| Budget | `PersistenceBudget::resolveMaxPersistenceMicros` — PLAYING/RECORDING/OVERDUBBING/capture → 300µs; idle → unbounded |
| Slice loop | `persistenceSliceBudgetExhausted` shared by deferred save and revision commit in `processDeferredSaveState` |
| No materialize | `RevisionCommitPolicy::kWritePathUsesLoopPassesMaterialize = false`; compile-time `static_assert` in StorageManager |
| Native | `test_revision_commit_playing_*`, slice budget tests, `test_revision_commit_write_path_does_not_materialize` |

### Section 3.6 — StorageLoopIo stream commit (shipped 2026-06-27)

| Item | Detail |
|------|--------|
| LoopSlot WRITE | `stepDeferredLoopPersist` + `measureLoopSlotFileBytes` from live RAM passes (chunk refs) |
| Layout | SlotIndex `bodyLength` from `measureLoopSlotFileBytes`, not opaque SD epoch file size |
| Transport | Still opaque copy of `runtime.bundle.bin` (split `transport.bin` deferred) |
| CRC | `LoopPersistPayloadCrc::RevisionCommit` on streamed loop body bytes |
| Native | `test_measure_persisted_loop_snapshot_wire_bytes_matches_buffer`, policy stream flag |

### Section 3.7 — DIRTY_PROMPT (shipped 2026-06-27)

| Item | Detail |
|------|--------|
| Gate | `requestLoadRevision` → `rev_load_dirty_prompt` when `currentEpoch != lastCommittedEpoch` |
| **Yes** | `confirmRevisionLoadDirtyPromptSaveThenLoad` → commit then staged load (`rev_load_dirty_yes`) |
| **No** | `confirmRevisionLoadDirtyPromptDiscard` → discard uncommitted, load (`rev_load_dirty_no`) |
| **Cancel** | `cancelRevisionLoadDirtyPrompt` → clear staged target (`rev_load_dirty_cancel`) |
| Overlay | `getSetBrowserOverlayMode()` — `DirtyPrompt` / `MinimalLoading` / `Root` |
| Display | `drawLoadSaveDirtyPromptView`, `drawLoadSaveMinimalLoadingView` |
| HITL serial | `!REV_LOAD_DIRTY_YES`, `!REV_LOAD_DIRTY_NO`, `!REV_LOAD_DIRTY_CANCEL` |
| Native | `RevisionLoadPolicy` + dirty-pipeline tests |

### Section 3.8 — Boot recovery chain (shipped 2026-06-27)

| Item | Detail |
|------|--------|
| Step 1 | `loadCurrentWorkspaceAtBoot` — scan down from `workspace.bin` epoch; ignore partial successor slot epochs |
| Step 2–3 | `attemptBootRecoveryChain` — derived revision then latest on Set via `runBootRevisionLoadSynchronously` |
| Step 4 | `tryLoadLatestRecoveryPoint` (unchanged path layout) |
| Hygiene | `discardIncompleteRevisionTempFilesOnSd` at `loadState` |
| Policy | `BootRecoveryPolicy` + native tests |
| Removed | SavedSet newest-folder fallback from boot chain |

### Section 4 — Set browser overlay (4.1–4.7 shipped)

| Task | Deliverable |
|------|-------------|
| 4.1 | Modes: ROOT, DIRTY_PROMPT, REVISION_HISTORY, LOOP_PICK, MINIMAL_LOADING (`SetBrowserOverlayPolicy`) |
| 4.2 | Save → revision commit REQUEST + overlay exit; playback/persistence continue |
| 4.3 | Overlay input-modal: suspend record/overdub arm, loop slot gestures, note-edit; keep transport + deferred FSM |
| 4.4 | GPIO encoder rotation → overlay list focus (ROOT + DIRTY_PROMPT) |
| 4.5 | GPIO encoder button → overlay row actions (short confirm/load, double favorite, long history/exit) |
| 4.6 | Workspace Set browser lists revision catalog (`sets/S####/`), sorted by `updatedUnix` |
| 4.7 | Revision history UI — list, scroll, load, back navigation, detail preview |

**Display:** [`LoadSaveOverlay.cpp`](../../src/DisplayManager/LoadSaveOverlay.cpp) — `drawLoadSaveView`, dirty prompt, minimal loading, revision history, `drawLoadSaveLoopPickView`.  
**Navigation:** [`Overlay.cpp`](../../src/StorageManager/Overlay.cpp) — `openSetBrowserRevisionHistory`, `openSetBrowserLoopPick`, `navigateSetBrowserOverlayBack`.

---

## Remaining work (start here)

| Item | Status | Notes |
|------|--------|-------|
| **4.8–4.10** Loop picker UI polish + HITL `set_revision_overlay` | **Open** | OpenSpec [`tasks.md`](../../openspec/changes/archive/2026-12-20-set-revision-persistence/tasks.md) §4.8+; loop-pick navigation exists — finish UI + preset |
| **3.9** 8h failsafe when epochs diverge > 8h | **Parked** | `recovery-boot` spec; legacy `processSavedSetFailsafe` still runs; defer until field testing |
| Large-slot focus restore hang | **Parked** | [`persistence_overlay_large_slot_focus_restore_bugfix.md`](persistence_overlay_large_slot_focus_restore_bugfix.md) |

**Open engineering (not separate tasks):**

- Incremental payload CRC during WRITE (optional; footer uses file read as source of truth)
- Split `runtime.bundle.bin` → `transport.bin` + `global.bin` (future; do not block overlay)

**Related tracks (not this OpenSpec):**

- DEC-020 Phase 5 crash recovery — [`continuous_runtime_persistence_phase5_recovery_handoff.md`](continuous_runtime_persistence_phase5_recovery_handoff.md)
- `admitLoopSlotPersist` → `admitLoopPersist(LoopId)` call-site migration — [#18](https://github.com/Lytrix/MidiLooper/issues/18) Phase 1.3; baseline scheduler [`current_set_persist_work_item_queue_enhancement.md`](current_set_persist_work_item_queue_enhancement.md)

---

## Architecture constraints (do not violate)

```text
current = mutable runtime workspace   →  MidiLooper/current/
sets    = immutable revision history  →  MidiLooper/sets/
```

- Extend `requestDeferredSaveState` / `processDeferredSaveState` — no parallel persistence worker
- Revision **WRITE** streams pass/chunk refs — **no** `LoopPasses::materialize` on save path
- Save SHALL NOT move, clear, or reload Current
- Runtime priority: MIDI → playback → clock → display → persistence (`maxPersistenceMicros`)
- **MIDI timing** is guaranteed by slice budget + chunk-bounded I/O, not by REVPK01 vs REVPK02 format

**Do NOT refactor:** StorageManager core FSM shape, `StorageLoopIo`, `LoopPasses`, chunk pool, stop-path materialize.

---

## Key files

| Area | Path |
|------|------|
| Path constants | `include/PersistenceLayout.h`, `CurrentSetStorage.h`, `CurrentWorkspaceStorage.h`, `SetRevisionCatalog.h` |
| REVPK02 wire + parser | `include/RevisionPackedBlob.h`, `src/RevisionPackedBlob.cpp` |
| Deferred scheduler | `src/StorageManager/DeferredSaveScheduler.cpp`, `SyncDrainBudget.cpp` |
| Revision commit / load FSM | `src/StorageManager/RevisionCommit.cpp`, `RevisionLoad.cpp` |
| Boot recovery | `src/StorageManager/BootRecovery.cpp`, `include/BootRecoveryPolicy.h` |
| Overlay navigation | `src/StorageManager/Overlay.cpp`, `include/SetBrowserOverlayPolicy.h` |
| Overlay display | `src/DisplayManager/LoadSaveOverlay.cpp` |
| Root façade | `src/StorageManager.cpp` (~422 LOC) — delegates to TUs above |
| HITL serial hooks | `src/main.cpp`, `src/StorageManager/StorageManagerHitlSerial.cpp` |
| Workspace / catalog | `src/CurrentWorkspaceStorage.cpp`, `SetRevisionCatalog.cpp` |
| Native tests | `test/test_set_revision_persistence/` |
| HITL | `scripts/hitl/scenarios/revision_commit_save.py`, `revision_load.py`, `revision_load_post_record.py` |
| OpenSpec | `openspec/changes/archive/2026-12-20-set-revision-persistence/` |

---

## Boot / recovery (shipped 3.8)

Order on boot:

1. Boot hygiene — discard incomplete `v####.bin.tmp` under `sets/S####/revisions/`
2. **Current workspace** — highest valid epoch (`loadCurrentWorkspaceAtBoot`)
3. **Derived revision** — `workspace.bin` provenance → synchronous deferred load
4. **Latest validated revision** on that Set (when derived fails or differs)
5. **Recovery checkpoints** — `MidiLooper/recovery/checkpoints/`
6. **Empty** Current

`BootRecoveryPolicy` — native-tested plan/fallback/epoch-scan helpers. Firmware: `validateEpochFileOnSd`, `discardIncompleteRevisionTempFilesOnSd`, `runBootRevisionLoadSynchronously`.

SavedSet fallback removed from boot chain (brownfield v5 monolith migration unchanged).

---

## Superseded (do not extend)

- `openspec/changes/archive/2026-12-20-workspace-session-persistence/` — flat SavedSet model
- `openspec/changes/archive/2026-12-20-currentset-savedset-storage-layout/` §2–3 — parked
- **REVPK01** — retired; no on-disk migration (dev stage)

---

## Suggested next-chat prompt

```text
/opsx:apply set-revision-persistence — OpenSpec tasks.md §4.8–4.10 (loop picker UI + HITL set_revision_overlay).
Read docs/Plans/set_revision_persistence_handoff.md § Remaining work first.

Or DEC-020 Phase 5: docs/Plans/continuous_runtime_persistence_phase5_recovery_handoff.md
(native prefix-load fixtures before firmware; architecture gate required).

Or #18 Phase 1.3: migrate admitLoopSlotPersist → admitLoopPersist(LoopId) at domain call sites.
```

## I4 — playing overlay dirty-Yes regression qualified (2026-10-13)

Registered managed `i4_overlay_load` run06 on approveddefaultHEX8050aabc qualifies freshPLAYINGentry, actualowner-highlightedS0001_v0002, dirtyYes preservingcommitS0001_v0003 beforeexactloadv2, automaticoverlayexit andpost-exitnormaldisplay. Strictcurrent-sessiondrainedreplay pluslegacyoverlay/dirty-YesoraclesPASS. Ownerresponsiveminimalprogress/nofreeze-reboot/autoexit/normalpianorollwithouttrackchange; canonicaldrains2complete/nolatch. Earlieridentitytimeout05/lateapprovalretained, notreused.

This closesoverlayload/dirty-Yes/playingloadmanual6.2–6.4, notNo/Cancel/clean/reopen-midload/defaultTransport/independentfocusrestore/wholehardwarecontentparity. NoSDcleanup/firmwarechange/Gitdelivery; specsync/archive remainseparatelygated byexistingprerequisites.
[I4 — qualification evidence](../../openspec/changes/archive/2026-12-20-runtime-working-set-ownership/evidence/2026-10-12-i4-ui-storage/PLAYING-LOAD-QUALIFICATION.md).
