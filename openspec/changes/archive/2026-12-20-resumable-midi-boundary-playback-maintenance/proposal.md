## Why

The DMA-display baseline proves that the OLED transfer is no longer the primary
post-overdub MIDI-boundary cost: after the second overdub stop,
`ODUB,stop,display` is 4.775 ms, while the following PLAYING timing window
reaches a 47.768 ms MIDI input gap. That window attributes 10.325 ms to
`track_order` and 11.917 ms to `load_frame`, and records NoteOn, NoteOff, and
clock deadline lateness. Both owners currently execute an indivisible turn, so
an intervening MIDI poll cannot bound their worst case.

This change applies the runtime-scheduling principle that timing-critical work
must either be structurally bounded, resumable, or excluded. It is the next
targeted step toward closing immutable-loop-snapshot-passes 4b.3, after the
DMA-display work; it does not claim that display DMA alone closes the MIDI gate.

## What Changes

- Introduce immutable, prewarmed playback views that bind merged events,
  playback order, source identity, and cursor anchor together: current, ready
  successor, and separate successor-after-next build storage. Reserve two
  fixed bridge buffers and capture-source admission staging alongside them.
- Keep `Loop` canonical pass commit immediate only after the per-slot runtime
  has frozen a generation-matched audible-admission candidate for all
  current-cycle affected instances. Capture admission occurs before input enters
  `capture.store`; its seal/commit path transfers the frozen candidate without
  further semantic work. Bridge suppression is cycle-qualified and ledger-safe,
  so an event may repeat after wrap and an already emitted NoteOn always retains
  a closing path. Fixed storage exhaustion may reject an input before capture;
  the amount of work needed to prepare or persist a pass is never itself an
  admission rejection reason, and an accepted commit cannot defer newly due
  audible output.
- Make active overdub stop an always-entered continuous service: after the stop
  command the runtime enters `OVERDUB_STOPPING`, performs reserved staging and
  companion resolution in MIDI-separated resumable grains, and remains in that
  state until an atomic command-epoch-validated commit is ready. A later
  transport Stop selects STOPPED and invalidates any pending return to PLAYING.
- Separate live capture admission from deferred stop ownership with explicitly
  bounded capture roles and job descriptors (DEC-067; wording revised 2026-09-17,
  reconciliation after the depth-2 decision). Punch-out seals an immutable interval
  job when the deferred/frozen role is free; punch-in claims a distinct live interval
  immediately, while the existing worker graph processes only the descriptor at the
  ring head. Capacity is finite and explicit: **at minimum one finalizing
  predecessor may coexist with one independently recording successor** (depth 2 in
  capture lifecycle); a stop that would need an occupied deferred/frozen role is
  refused explicitly and non-destructively; and additional simultaneous deferred
  intervals require a separate capacity decision. New unreservable input may be
  rejected, but accepted intervals are never aliased, dropped, or converted into
  hidden latency.
- Make pending notes, capture preview, stop receipts, undo/snapshot ownership,
  and lifecycle completion interval-qualified. An older job may publish its
  canonical successor, but may not clear or transition a newer live overdub.
- Split each owner into explicit, bounded grains that may yield after MIDI has
  been serviced and resume in a later eligible main-loop turn.
- Keep the display refreshing during PLAYING: distinguish permission to load
  from actual pending work, and let admitted due display frames take priority
  between load slices while retaining load progress and one-child turns.
- Preserve atomic semantic boundaries: an active view is never mutated by a
  successor build, and its promotion preserves exactly-once audible MIDI output
  across the switch. Loop publication, slot-load Commit, and display-frame
  validity are never partially published.
- Add owner-local eligibility at the existing `handleMidiInput()` boundaries
  for these two owners. It admits at most the selected bounded grain when
  transport is timing-critical and keeps denied work pending; it does not add
  an interval-reservation framework or scheduling class.
- Add owner-level progress, yield, and per-grain timing telemetry, plus native
  fixtures and a capture-serial HITL gate that separately reports post-overdub
  PLAYING, RECORDING, OVERDUBBING, `OVERDUB_STOPPING`, and STOPPED windows.
- Separate immediate real-time USB/serial playback from DROID USB-host feedback.
  LED, fader, and controller updates destined for DROID may be delayed and
  paced by the existing main-loop drain; they SHALL NOT block or count against
  the playback MIDI-boundary deadline. Deferred feedback remains bounded,
  coalesces replaceable states, and reports queue age and overflow explicitly.
- Require a verified per-owner long-loop coverage-service contract. If it
  cannot prove successor preparation before coverage expires, active windowed
  maintenance is excluded in favor of a full-loop prewarm or STOPPED-only work.
  A source-change contract separately proves bridge coverage through the
  current/ready horizon while the build view prepares the new-source successor.

## Capabilities

### New Capabilities

- `midi-boundary-runtime-maintenance`: bounded, resumable post-MIDI-boundary
  maintenance for playback ordering and load/display work while transport is
  active.

### Modified Capabilities

- `playback-runtime-prewarm`: replace the per-loop mutable `playbackOrder`
  prewarm obligation with fixed per-slot published/pending playback-view
  capacity, including long-loop coverage and the active source-change bridge.

## Impact

- Affected firmware: `TrackManager` playback tick path, `Track` / playback
  runtime view and audible-source admission maintenance, `Loop` playback-order
  storage, `main.cpp`
  deferred-frame orchestration,
  `StorageManager`/`LoadLoopJob`, `DisplayManager`, `MidiServiceDrain`, and
  `RuntimeTimingTelemetry`.
- The derived playback-view ownership transfer from direct `Loop` order
  storage to per-slot runtime storage is explicitly gated: firmware work
  begins only after the required architecture reassessment, migration plan,
  compatibility decision, and recorded approval.
- Existing loop playback, slot switching, display content, save semantics, and
  MIDI protocol behavior remain compatible for every accepted capture-pass
  commit. A continuation may defer a derived representation or display frame,
  but it may not defer newly due audible MIDI content. Work-horizon estimates
  cannot reject an accepted capture or stop request. Overdub stop is a
  continuous resumable service; the UI and telemetry report
  `OVERDUB_STOPPING` until the canonical/audible commit occurs.
  `OVERDUB_STOPPING` remains active transport for MIDI safety, persistence
  restrictions, and telemetry scoring.
- This follows the runtime architecture's resumable-service rule without
  expanding the load-only `DeferredJobScheduler`. It is within the active
  persistence/overlay/display delivery surface described in
  [`docs/DELIVERABLE_TRACKING.md`](../../../../docs/DELIVERABLE_TRACKING.md).

## Open Product Decisions

- **TBD:** the initial grain definitions and measured worst-case cost for
  playback ordering and each load-frame child. Each must be demonstrably
  proportional to its declared input quantum before it is eligible while
  RECORDING, PLAYING, OVERDUBBING, or `OVERDUB_STOPPING`.
- **TBD:** the MIDI-boundary eligibility budget and safety margin. The proposal
  will reuse the existing per-owner reserve vocabulary where applicable, but
  will not treat the observed 2.596 ms service period as a policy bound.
- The active-overdub source-admission service uses fixed prewarmed storage and
  resumable grains. Pass length and note count may increase service duration but
  do not create a work-horizon rejection.
- The `OVERDUB_STOPPING` grain quantum is content-independent and leaves MIDI
  service room at every boundary. Total stop-service duration is measured by
  telemetry; no work-horizon ceiling may reject a stop request.
- Display-frame freshness may remain coalesced while its successor is pending;
  audible MIDI freshness is not an open decision and must match the existing
  playback semantics at every due event boundary.

## Non-goals

- A general-purpose interval-reservation framework, a second top-level
  scheduler, or changing MIDI dispatch order. The scoped bounded capture roles and
  job descriptors are included because they are required to separate live ingress
  from deferred stop work; N-job deferred queueing is not, and needs its own
  capacity decision.
- Altering `Loop` ownership of canonical content, persistence format, OLED
  visuals, SPI frequency, or DMA transport behavior. Active capture admission
  gains the explicit preflight rejection and bounded deferred-stop behavior
  described above.
- Treating STOPPED throughput as evidence for active-transport MIDI safety.


## First-record continuity clarification (2026-09-15)

The approved implementation direction includes preparing one-bar playback windows during first recording. Bar 1 is established when recording starts and stays ready as accepted input arrives, independently of rolling later-bar preparation. At the existing final-bar return boundary, playback selects that prepared source without delaying launch, rewinding transport, or waiting for a canonical snapshot. The proposed deferred first-record launch was explicitly rejected. Capacity, final-length binding, held-note closure, and boundary-tail readiness must be proven as part of the existing admission and parity gates.


## Shared playback implementation requirement

Recording preparation reuses the existing playback window storage, fill/order,
coverage lifecycle, bridge and MIDI emission path. Extend those shared owners
where needed; do not implement an independent recording window engine. The
recording source and preparation schedule differ, while ordering and playback
semantics remain shared. The prior recording-only prototype is superseded.
