# D7 — device qualification of the transition targets (first run, 2026-12-11)

Owner: "Run D7 qualification". Branch `feature/engine-sets-browser`. Verdict: **not passed.** The scheduler side holds:
no missed hard deadline, no overrun, grains a small share of the CPU, all 30 overdubs taken, undo / redo every time.
The playing path does not hold under dense output: the tick stage reached 30–34 ms, notes went out late and many
expired, the display grain went past g, and the LED stage went past B_max. Uncached undo was not exercised.

## Execution packet

- **Scope:** measure the D7 targets on the device and report them. No playback or composer change. Two read-only
  diagnostic additions were needed because the device counted these values but never reported them:
  - `!ENGINE play`, reporting since boot:
    - the scheduler's `Report`: grains per class, overruns, missed hard deadlines;
    - the time spent in grains;
    - each track's `PlaybackTrack::Stats`: boundaries, latency, underruns, checkpoint and warm-up starts, stale and
      late-source windows;
    - each port's lateness and refusals (`MidiOutputHub::counters`).
  - `Diagnostics::grainBusyUs`: one add per grain.
- **Oracle:** the budgets in [ENGINE_TIMING.md](../../../../docs/Guides/ENGINE_TIMING.md). A phase passes only if all of
  these hold:
  - every grain stays under g = 810 µs;
  - the non-engine stretch (input + serial + send + surface + LEDs + screen) stays under B_max = 2,000 µs;
  - no hard job misses its deadline;
  - no track has an underrun;
  - clock gaps: 0.

  Lateness and expired notes are reported. The design sets no device bound for them yet (§ Output: "no device lateness
  row yet").
- **Fixture:** `scripts/engine_d7_qualification.py`, a host driver over the USB serial console and the USB MIDI input.
  - Tempo: 300 BPM on the internal clock (a tick is 1,041 µs).
  - The owner's set: 31 slots loaded. Slot 11 is a 64-bar loop with 5,822 rows; slot 24 is 31 bars.
  - Dense content is recorded into the empty scratch slots 12–15 and 19–22 at 8 notes per 16th per track. Track 0
    records 16 bars, the others 4 bars.
  - Each phase is one window: `!ENGINE take` (worst values, reset) and `!ENGINE play` deltas.
  - Afterwards the script undid its takes, so the scratch slots are empty again and the steps remain as redo.
- **Image:** `484f69b7…` (`teensy41-capture-serial`).
  - Boot: `boot_reset,crash=0` and `BOOT,load,ok,loads=31`.
  - RAM1: free locals 45,120 → 41,024 B (D1 gate ≥ 34,848 B). The new report's format strings add 4 KB of DTCM.
- **Native suite:** 544 / 544 passed.
- **Raw data:** `captures/engine_d7_20261211_234046.{log,jsonl}` (gitignored).

## Results (second run; every phase complete)

`Non-engine` is the sum of the worst input, serial, send, surface, `leds` and `screen` stages. The tick stage is
listed on its own; it includes `ports.transmit` after every tick.

| Phase | Wall | Worst grain (class) | `ticks` | Non-engine (≤ 2,000) | Worst pass | Missed / overruns | Grain share | Underruns |
|---|---|---|---|---|---|---|---|---|
| B0: 8 dense takes recorded, earlier tracks playing | 56 s | 461 µs (display) | **32,218 µs** | **5,434** (send 1,945, screen 1,801, leds 1,285) | 35.8 ms | 0 / 0 | 0.5 % | 0 |
| B: 8 dense tracks playing | 60 s | 277 µs (hard) | **34,160 µs** | **6,442** (send 3,269, leds 2,333) | 36.2 ms | 0 / 0 | 0.4 % | 0 |
| A: the owner's set, 8 tracks, a 64- and a 31-bar loop | 60 s | 285 µs (hard) | 2,597 µs | **7,308** (leds **3,904**, send 2,985) | 4.1 ms | 0 / 0 | 0.1 % | 0 |
| C: clustered switches, 8 tracks at once × 11 | 38 s | 368 µs (display) | **31,295 µs** | **6,015** (send 3,940) | 34.5 ms | 0 / 0 | 0.5 % | **4** (t4 ×2, t5, t7) |
| D: 30 dense overdubs on one slot, 8 tracks playing | 47 s | **1,486 µs (display)** | **31,529 µs** | **6,041** | 35.8 ms | 0 / 0 | 10 % | 0 |
| E: cached undo ×10 / redo ×10 | 11 s | **1,495 µs (display)** | **30,716 µs** | **6,405** | 33.0 ms | 0 / 0 | 29 % | 0 |
| F: undo ×30 / redo ×30 after a reboot | 39 s | **1,483 µs (display)** | **31,024 µs** | **4,949** | 35.9 ms | 0 / 0 | 15 % | 0 |

Output lateness (worst since boot) and expired notes:

| Port | Worst NoteOn / NoteOff late | Expired in B | Expired in D | Suppressed in D |
|---|---|---|---|---|
| 0 (DIN) | 54.9 / 38.1 ms | 40,318 | 43,084 | 6,365 |
| 1 | 16.4 / 5.3 ms | 1,961 | 2,893 | 193 |
| 2 | 16.4 / 5.3 ms | 1,961 | 2,893 | 193 |

The owner's set alone (A) also expired 104 notes on DIN; NoteOns there were up to 47.8 ms late (DIN's own message time
is 960 µs).

Transitions:
- **Checkpoints.** In C, all 88 switches resumed from a checkpoint, with no warm-up. On fresh revisions there was no
  checkpoint yet, so the overdub track warmed up: 53 times in D, 18 in E and 58 in F.
- **Boundaries and latency.** At most 2 boundaries from acceptance to audible. Worst latency 12,565 ticks on track 0
  (its 16-bar take, recorded in B0); 3,840 elsewhere.
- **Late or stale sources.** In F, track 1 played the previous source at 7 boundaries (late source) and discarded 6
  stale windows. In D it did each once.

What else held:
- Overdubs: 30 of 30 taken.
- Undo / redo: 20 of 20 in E, 60 of 60 in F.
- Card: the worst sector write was 34 µs, and 11 saves completed with none failed.
- Clock: no gaps. The board did not hang.
- History: the hot table full (99), `evicted_undo=0`, 12 wraps collapsed, 1 redo dropped (the first run's stray take).

## Findings (each for the owner)

1. **The tick stage blocks for 30–34 ms under dense output.** Above about 8 notes per 16th on 8 tracks, one pass's
   tick stage takes about 30 ms. NoteOns then reach the ports up to 16 ms late (55 ms on DIN), and thousands expire.
   - The stage holds `fw.engine.clockTick` and `ports.transmit` after each tick.
   - Hypothesis, not measured: a write that blocks while the DIN (31,250 baud) or USB transmit buffer is full. On the
     owner's set the stage is 2.6 ms.
   - This is tasks **E6.2 — tick path** (per-tick cap, spill, port FIFOs), still open.
2. **The display grain exceeds g.** It took 1.48–1.50 ms (g = 810 µs) once one slot held 31 dense layers (D–F).
   - Before the overdubs: ≤ 461 µs.
   - The earlier 30-overdub stress, with sparser content, stayed at 489–511 µs.
3. **The LED stage exceeds B_max.** It took 3.9 ms on the owner's set (A, the 64-bar slot 11 among the shown slots)
   and 2.3 ms in B. This is the open "occasional LED-stage spike", now reproduced.
4. **Underruns under clustered switches.** Four boundaries had no window to play (tracks 4, 5 and 7) while 8 tracks
   switched at once. No hard deadline was missed in the same phase, so an underrun is counted where the scheduler sees
   no miss. Why is not established.
5. **`send` 2–4 ms and `screen` up to 1.8 ms.** These are well above the 300 BPM figures of 2026-11-11 (send ≤ 5 µs,
   screen ≤ 910 µs), which were measured on sparser content.

## Not covered

- **Uncached undo.** F's 60 undo / redo steps fetched nothing from the card (`fetches=0`). After the reboot, slot 13's
  states were still in the hot table. A cold fetch needs a slot whose steps were demoted, for example by
  undoing an older slot.
- **The DROID** (USB host) was not connected (`host_pipe=0`), so its feedback traffic is not in the figures.
- **The adversarial clustered case of E5.8** (100 grains a window per track) was not reproduced; the dense takes here
  use about 4–16 grains a window. Grains were never the limit: at most 29 % of the time.
- **One run** of each phase, with phase A after B (the order was changed after the first run).

## First run (discarded)

A queued Record on a playing track starts at that track's loop end (`TrackControl::recordDue`), not at the next bar.
Track 0 was playing the 64-bar slot, so every take was ended before it began, and only one 105-bar take landed (slot
14, undone). The script now records on stopped tracks first. That run's phase labels do not hold, but it saw the same
signals: `send` 4.4 ms, `ticks` 4.3 ms, LEDs 3.9 ms, and DIN NoteOns 28–40 ms late.

## Attribution: the 30 ms tick stage is DIN writes blocking (2026-12-11, owner: "Yes, attribute it")

Temporary timers, since removed, split the tick stage into its parts:
- `EngineRoot::clockTick`;
- each port's writes in `MidiPorts::transmit`: DIN, USB `usbMIDI.send`, `send_now`, and the host drain;
- the LED feedback's DIN write.

Each part's worst single call was recorded, plus the calls over 1 ms. Image `3ab783d7…`, phases B0, B (30 s) and A
(30 s), run twice: once as before, and once with the computer reading the board's USB MIDI output (`--drain-usb`).
Raw: `captures/engine_d7_20261211_235058.*`, `captures/engine_d7_20261211_235449.*`.

| Part (worst single call) | B0 | B | A (owner's set) | B, USB drained |
|---|---|---|---|---|
| tick stage (the whole stage) | 31,263 µs | 32,202 µs | 1,568 µs | 46,007 µs |
| `clockTick` | 2,662 µs | 119 µs | 58 µs | 105 µs |
| **DIN writes** (`sendDin` of the hub's batch) | **3,710 µs** | **3,193 µs** | 10 µs | **3,655 µs** |
| DIN calls over 1 ms (cumulative) | 7,028 | 18,731 | 18,876 | 15,644 |
| USB `usbMIDI.send` | 3,780 µs | 2,143 µs | 2,957 µs | 1,268 µs |
| USB calls over 1 ms (cumulative) | 12 | 14 | 21 | 20 |
| LED feedback's DIN write | 1,263 µs | 1,261 µs | 2 µs | 1,258 µs |

- **The stage is DIN.** Thousands of DIN writes block for 1–3.7 ms. The stage's `while (clock.due…)` loop runs a
  `transmit` after each tick, so each block lets more ticks fall due, and one pass reaches 30–46 ms.
- **USB is not the cause.** USB writes block rarely (12–30 calls in the whole run, up to 3.8 ms). Reading the USB
  output on the computer changed nothing. `clockTick` reached 2.7 ms once, while the takes were being recorded.
- **Mechanism.** `MidiOutputHub::next` starts a message at `max(txFreeAt, its queued or due time)` and `sendAt` sets
  `txFreeAt = start + messageMicros`. `now` is not in that maximum. Under a backlog the queued times are in the past,
  so each message moves `txFreeAt` only to another past time, and `transmit` keeps releasing until its cap: 32 messages
  (96 bytes) per call. The hub's model of the wire therefore runs ahead of the real wire.
  - The DIN driver's buffer holds 40 + 512 bytes (`gDinTx`), and `sendDin` writes without checking room, so
    `Serial8.write` waits for the 31,250-baud wire (about 320 µs a byte).
  - The LED and motor feedback also write to DIN outside the hub's pacing (`MidiPorts::sendLed`), using up wire time
    the hub counts as free. This is the LED stage's 1.26 ms DIN writes, and likely part of finding 3.
  - Lateness and expiry are judged against the model's past start times, so too few NoteOns expire.
- **The A-phase LED stage (3.9 ms) is not DIN.** Its DIN writes stayed at 2 µs, so that spike is something else, still
  unattributed.

Direction for **E6.2 — tick path** (not implemented; for the owner):
- a message starts no earlier than `now`;
- DIN is written only while `Serial8.availableForWrite()` has room for it, otherwise it stays in the hub, where it
  expires by its own rule;
- feedback writes to DIN are counted against the same wire time.

Then a backlog would show up as expired or suppressed notes, never as a blocked main loop. A host RED on the hub can pin
the first rule: queue a backlog, call `transmit` long after `txFreeAt`, expect at most the messages that fit by `now`.

Housekeeping found on the way: an undo is written to the card some seconds after it is made. The script's cleanup
stopped the transport and the board was rebooted at once, so all eight scratch takes came back at boot. They were
undone again and saved (`saves=8`); the script now waits 15 s after its cleanup.

## DIN pacing fixed (2026-12-12, owner: "Yes, fix DIN pacing")

Change:
- **`MidiOutputHub`.** A message starts no earlier than `now`, as well as no earlier than the wire's free time and its
  own due or queued time; expiry and lateness use that start. A call releases only what the wire starts within the
  port's lead (`configure(port, messageMicros, aheadMessages)`): DIN 1 message, USB 32. `occupy` charges a message
  written outside the hub to the same wire. The lead is a `uint8_t` in `PortData`'s existing padding, because the RAM2
  budget assertion has no slack.
- **`MidiPorts`.** DIN takes at most what `Serial8.availableForWrite()` holds. Feedback written to DIN (LEDs, motor
  faders, the fader bank) is counted and charged to the hub on the next `transmit` (`EngineRoot::occupyWire`).

Host tests (`test_content_engine_output`, 14 → 17):
- `test_a_backlog_found_late_is_not_sent_into_the_past`: RED before the fix, `Expected 1 Was 10`.
- `test_a_port_lead_releases_what_the_wire_starts_within_it`: RED, `Expected 2 Was 10`.
- `test_feedback_on_the_wire_delays_playback`: RED, `Expected 0 Was 1`.
- Two existing tests were adjusted to the production configuration:
  - `setUp` now configures the leads, as the engine does;
  - `test_noteoff_during_noteon_transmission_is_kept` pins lead 0, because its subject is the wire's own timing.
  - The two lateness-bound tests that failed without a lead pass with it.

Builds and tests:
- Full native suite: 547 / 547 passed.
- Image `2370ac10…`: RAM1 free locals 41,024 B (unchanged), ITCM code +384 B.
- Boot: `boot_reset,crash=0` and `BOOT,load,ok,loads=35` (31 before the runs; loads probably counts the scratch
  slots' new history, not checked).

Same D7 driver, all phases (`captures/engine_d7_20261212_000528.*`), before → after:

| Phase | `ticks` stage | Non-engine (≤ 2,000) | Worst pass | USB NoteOn late (worst) | USB expired | Underruns |
|---|---|---|---|---|---|---|
| B0 dense takes | 32,218 → **2,610 µs** | 5,434 → 2,401 (screen 1,675) | 35.8 → 3.7 ms | 12.0 → 3.0 ms | 392 → 0 | 0 → 0 |
| B 8 dense tracks | 34,160 → **230 µs** | 6,442 → **870** | 36.2 → 2.0 ms | 13.9 → 4.0 ms | 1,961 → 0 | 0 → 0 |
| A owner's set | 2,597 → **191 µs** | 7,308 → **454** (LEDs 3,904 → 9) | 4.1 → 1.0 ms | — → 4.0 ms | 0 → 0 | 0 → 0 |
| C clustered switches | 31,295 → **232 µs** | 6,015 → **1,035** | 34.5 → 2.1 ms | — → 5.0 ms | 520 → 0 | **4 → 0** |
| D 30 dense overdubs | 31,529 → **298 µs** | 6,041 → 2,231 (screen 1,331) | 35.8 → 5.8 ms | 16.4 → 6.7 ms | 2,893 → 4 | 0 → 0 |
| E cached undo / redo | 30,716 → **277 µs** | 6,405 → **1,978** | 33.0 → 5.5 ms | — → 8.4 ms | 510 → 0 | 0 → 0 |
| F undo / redo after reboot | 31,024 → **283 µs** | 4,949 → **1,978** | 35.9 → 5.5 ms | — → 8.4 ms | 1,765 → 5 | 0 → 0 |

(USB lateness is the worst since boot, so "—" marks phases whose worst was set earlier in the run.)

What else held, as before: no missed hard deadline, no overrun, 30/30 overdubs, 20/20 and 60/60 undo / redo, no clock
gap, the board never hung.

Findings, updated:
1. **The tick stage is fixed.** It now takes 0.2–2.6 ms; the 2.6 ms was while the takes were recorded. `send` is
   ≤ 141 µs.
2. **The LED spike was the same cause.** The LED stage is ≤ 380 µs, and 9 µs on the owner's set (was 3.9 ms): its DIN
   feedback writes had been waiting for a full buffer.
3. **The clustered-switch underruns are gone** (4 → 0). They were a consequence of the 30 ms passes.
4. **DIN is beyond its wire, now by design.** It still expires most dense notes (47,203 in D) and its NoteOns run up
   to 61 ms late: the 64-message queue at 960 µs each. Eight tracks of 8 notes per 16th at 300 BPM is about 2,560
   messages a second, against DIN's 1,040. The excess now expires in the hub instead of stalling the loop.
5. **Still over budget:**
   - **The display grain**: 1.69–1.74 ms after 31 dense layers on one slot (g = 810 µs).
   - **The non-engine stretch**: 2.2–2.4 ms in B0 and D, both from the screen stage (up to 1,675 µs).
   - **Worst passes** of 5.5–5.8 ms in D–F, which go with the display grain.
6. **Uncached undo is still not exercised.**

D7 therefore still does not pass, on the display grain and the screen stage only.

## Display grain bounded (2026-12-12, owner: "Yes, display grain")

**Attribution** (image `acda39af…`, temporary timers since removed). The worst parts of one display grain:

| Part | B0 | C | D, E and F (31 dense layers) |
|---|---|---|---|
| `composeRows` | 229 µs | 157 µs | 433–439 µs |
| **`consume`** | 338 µs | 254 µs | **1,065–1,073 µs, at 1,135–1,162 entries** |
| `bindStep` | 171 µs | 142 µs | 240–289 µs |
| wrap (`nextCycle`) | 11 µs | 9 µs | 184–194 µs |

`TileSweep::step` drew a whole composed window in the grain that composed it, at about 0.9 µs an entry. A window of
31 dense layers holds more than 1,100 entries, which takes 1.07 ms against a grain budget g of 810 µs.

**Change.** A composed window is drawn over the following grains, at most `kConsumePerGrain` = 256 entries each,
resuming where the last grain stopped. The next window is composed only once the current one is drawn.
- `consuming_` and `consumeAt_` sit in existing padding, so the RAM2 budget holds.
- A NOTE_EDIT gather that takes the shared window cancels the sweep (`DisplayJobs::yield`), and the slot is swept
  again from the start, so a part-drawn window is never read after the gather overwrote it.

**RED.** New test `test_a_dense_window_is_drawn_over_several_grains`: 600 notes in two bars; no grain draws more than
256 entries, and the first and last notes are in the raster. Before the fix: `Expected TRUE Was FALSE`.

**Builds and tests.**
- Full native suite: 548 / 548 passed.
- Image `18a30654…`: RAM1 free locals 41,024 B (unchanged).
- Boot: `boot_reset,crash=0` and `BOOT,load,ok`.

**D7, all phases** (`captures/engine_d7_20261212_002427.*`). The worst display grain, before → after:

| | B0 | C | D | E | F |
|---|---|---|---|---|---|
| Display grain | 473 → **344 µs** | 487 → **215 µs** | 1,702 → **452 µs** | 1,690 → **433 µs** | 1,744 → **437 µs** |
| Worst pass | 3.7 → 3.8 ms | 2.1 → 1.6 ms | 5.8 → 5.0 ms | 5.5 → 4.6 ms | 5.5 → 4.9 ms |

**Other checks.**
- 30 / 30 overdubs; 20 / 20 and 60 / 60 undo / redo.
- No missed hard deadline, no overrun.
- One underrun in C. It also appeared in the probe run, but not in the run after the DIN fix, so it varies from run
  to run; not attributed.

**D7 still open on:**
- **The screen stage**: 1.46–1.72 ms in B0, D, E and F, which takes the non-engine stretch to 2.19–2.48 ms
  (B_max = 2,000 µs).
- **Uncached undo**: not exercised.

## Screen stage: roll bands bounded (2026-12-12, owner: "Yes, screen stage")

**Attribution** (image `d1bab108…`, temporary timers since removed). The worst time of each pass of a frame, in µs:

| Phase | Tracks + grid | Band 1 | Band 2 | Band 3 | Band 4 | Status + windows | `display()` |
|---|---|---|---|---|---|---|---|
| B0 | 103 | **1,761** | **1,500** | **1,570** | **1,548** | 185 | 38 |
| B | 87 | 460 | 435 | 412 | 423 | 120 | 37 |
| D | 92 | **1,209** | **1,366** | **1,307** | **1,319** | 133 | 38 |
| E and F | 88 | **1,094–1,096** | **1,236–1,243** | **1,178–1,188** | **1,200–1,208** | 127–139 | 37–40 |

**Cause.** `drawRollBand` walked every visible bar in full for each band. Every segment, and every column × pitch of a
dense bar, computed its row with a 64-bit `map` before being rejected as outside the band. All four bands therefore
cost about the same, and each cost as much as a whole frame's notes.

**Change** (`PianoRollRender.h`):
- `BandRows` computes the band's pitch rows once per band, as 128 loads, so a note outside the band is rejected by
  one table load.
- A dense bar walks only the band's pitches, and computes each column's x positions once (`columns`, `run`).
- A band with no pitch of the view returns at once, unless an overlay is drawn.

**Test.** New `test_bands_compose_the_whole_frame`: span, dense and density bars plus the overlay, with a pitch range
both wider and narrower than the rows, drawn in uneven bands, must equal the frame drawn whole. It passes on the old
renderer too: it guards that the output is unchanged, and the timing is the device's to show.

**Builds and tests.**
- Full native suite: 549 / 549 passed.
- Image `2e70f018…`: RAM1 free locals 41,024 B (unchanged).
- Boot: `boot_reset,crash=0` and `BOOT,load,ok`.

**D7, all phases** (`captures/engine_d7_20261212_004203.*`), before → after:

| | B0 | B | C | D | E | F |
|---|---|---|---|---|---|---|
| Screen stage | 1,722 → **1,125** | 490 → 336 | 474 → 326 | 1,583 → **412** | 1,457 → **199** | 1,457 → **312** |
| Non-engine stretch (≤ 2,000) | 2,478 → **1,918** | 897 → 756 | 1,013 → 888 | 2,437 → **1,273** | 2,185 → **937** | 2,234 → **1,082** |
| Worst pass | 3.8 → 3.9 ms | 2.1 → 2.0 ms | 1.6 → 1.7 ms | 5.0 → 3.8 ms | 4.6 → 3.6 ms | 4.9 → 3.5 ms |

B0 stays the highest because the take being recorded draws as the overlay over a 16-bar view.

**Other checks.**
- 30 / 30 overdubs; 20 / 20 and 60 / 60 undo / redo.
- No missed hard deadline, no overrun.
- The worst grain is 465 µs.
- Underruns in C: 2 in this run (0–4 across runs). Not attributed.

**D7 timing gates: all now held** on this run (tick stage, grains, non-engine stretch, no missed deadline).

**Still open before D7 can be ticked:**
- **The clustered-switch underruns**: 0–4 a run, varying between runs.
- **Uncached undo**: not exercised, because this driver's undo never fetched from the card.
- **DIN under eight dense tracks**: beyond its wire by design; it expires notes and does not stall.

## Clustered-switch underruns attributed (2026-12-12, owner: "Yes, underruns")

**Probe.** Image `cd605845…`, with temporary counters in `PlaybackTrack::succession` (since removed; the board is back
on `2e70f018…`, boot clean). Each underrun was classified by the steady source, the steady source's next window, and
the transition at that boundary. Full D7 run: `captures/engine_d7_20261212_*.log`, the run after `004203`.

**Result.** One underrun, in C on track 1:
- At that boundary: no steady source, a transition active with its window still filling, and the late join open.
- Track 1's counters: `late_joins=1`, `max_late_ticks=1`, `late_join_missed=0`.

**Cause.**
1. A `launch` commits at the first launch-grid step after the command (`TrackControl::switchDue`, `NextGrid`,
   DEC-274 — launch quantisation), however close that step is.
2. `commitLaunch` cuts the old source and restarts the track's timeline at 0.
3. If the launched window is not composed by then, boundary 0 has nothing to play: one underrun is counted.
4. The bounded late join (≤ a 32nd or 25 ms, `kLateJoinTicks` / `kLateJoinUs`) then starts the slot, here 1 tick
   late.

Phase C sends eight `launch` commands one after another over serial, so one of them can land a tick or two before a
grid line, with no time to compose its window. No playing source ran dry: `next none / filling / elsewhere` were all 0.

**Interpretation.**
- design.md § E6.1 counts "underrun at start" as an underrun.
- The E6 host target is "every track starts on time, 0 underruns" (`test_content_engine_playback_jobs`). Those
  launches are queued well ahead of their start.
- On the device, an underrun here means a launch whose gesture came too close to its grid step. It is an owner
  decision whether that is a defect (give the launch a minimum lead before the step it commits on) or the designed
  fallback (count it as a late join, not as an underrun).

## Launch lead (2026-12-12, owner: "Minimum lead") — DEC-301

**Change.** A gesture's launch commits on the first grid step at least 25 ms after it, capped at one grid step; the
countdown shows that step; the engine's own switches take no lead.

**Tests.** Host RED `Expected 50 Was 2`; native 550 passed. Image `70418a6f…`, boot `crash=0`.

**D7, all phases** (`captures/engine_d7_20261212_011544.*`):
- **0 underruns in every phase.** Clustered switches had shown 0–4 a run.
- No missed hard deadline; 30 / 30 overdubs; 20 / 20 and 60 / 60 undo / redo.
- The non-engine stretch is at most 1,978 µs, in B0; elsewhere 444–1,191 µs.
- The worst grain is 617 µs (background, in E).

**Two findings that are not from this change:** both appear in earlier runs today.
- **B0 late joins of 77–365 ticks.** They are on the tracks that play while another records: 3–5 a run in every run
  today, up to 384 ticks. At 300 BPM, 365 ticks is about 0.38 s. These are unbounded joins (a take's handoff or an
  edit join inside its window), and a join that late is audible.
- **One scheduler overrun in B0.** It also occurred in the `005601` run.

**D7 remains open on:**
- the B0 late joins;
- the overrun;
- uncached undo (not exercised).

## B0 late joins attributed: trimmed takes, counted as late (2026-12-12, owner: "Yes, late joins")

**Attribution.** `!ENGINE play` now reports `prepared_handoffs`, `trimmed_handoffs` and `edit_joins` per track, a
permanent addition on the cold path. A B0 / B / A run on image `cf6d1e8f…`
(`captures/engine_d7_20261212_012456.*`) found that every B0 late join pairs with a trimmed handoff on the same track:

| Track | Late join | Trimmed handoff |
|---|---|---|
| 0 | 280 ticks | 1 |
| 5 | 80 ticks | 1 |
| 6 | 188 ticks | 1 |
| 7 | 317 ticks | 1 |

**Cause.** The driver ends each Record a little past a bar line. `TrackControl::endTake` then trims the take to that
line, and `PlaybackTrack::handoff` joins its window at the Stop tick, in phase and by design. The ticks are how far
Stop came after the line, not lateness. `adoptLate` had counted every non-edit join as a late join, although the
counter means a join after a missed boundary, within the bound.

**Change.** `lateJoins`, `lastLateTicks` and `maxLateTicks` count only joins after a missed boundary. They no longer
count the joins asked for: a trimmed take, a launch at a position, an audition on the beat (`joinUnbounded_`). Edit
joins keep `editJoins`.

**Tests.**
- RED in `test_a_record_stop_just_past_a_bar_line_ends_the_loop_there`: no late join after a trimmed take,
  `Expected 0 Was 1` before the change.
- `test_a_seek_inside_a_window_joins_there` now asserts one switch and no late join. It still checks the note
  sounding at the join.
- Native 550 passed.

**D7, all phases** (image `ef560791…`, boot `crash=0`; `captures/engine_d7_20261212_013007.*`):
- **Hard deadlines and scheduling.** 0 missed hard deadlines, 0 overruns and 0 underruns in every phase.
- **Late joins.**
  - Real late joins: 2, in D, at most 18 ticks, within the 24-tick bound.
  - Every other phase: 0.
  - Trimmed handoffs: tracks 0, 4, 5 and 6, one each.
- **Timing.**
  - Tick stage at most 2,615 µs (B0, while takes record); elsewhere 170–242 µs.
  - Grains at most 525 µs.
  - Non-engine stretch at most 1,900 µs.
  - USB NoteOns at most 9.2 ms late.
- **Edits.** 30 / 30 overdubs; 20 / 20 and 60 / 60 undo / redo.

**Open:**
- **The LED stage reached 1,416 µs once, in A.** Earlier runs show at most 11 µs in A. This is probably the same
  sporadic spike as the first run's 3.9 ms, never attributed. It is under B_max.
- **Uncached undo** is not exercised.
- **DIN** expires dense notes by design.

## Uncached undo exercised: phase G (2026-12-12, owner: "Yes, uncached undo")

**Why F fetched nothing.** After a reboot the history is reloaded hot, so F's undo never reached the card. A fetch needs
a slot with *cold* states: steps demoted to the card when the 99-state table filled (DEC-254, per-slot undo).

**Phase G** (`scripts/engine_d7_qualification.py`, also alone with `--phases G`):
- It picks the slot with the most cold states and launches it on track 0, the other seven tracks playing.
- It undoes the slot until nothing is left on the card and no hot undo step remains below (never into the empty
  slot). Each undo at the hot floor starts a fetch; the switch follows when the state is in.
- It then redoes the slot to the top and checks that its current state (identity, loop, runs) is unchanged, and that
  no history step was forgotten (`evicted_undo`).
- Owner loops are changed only through engine gestures and end where they began.

**Driver fix.** B0 now launches the empty scratch slots first. A Record on a track still playing an owner loop
(left there by a `--phases G` run) waits for that loop's end, so the take never started.

**G alone** (image `ef560791…`, owner set on eight tracks; `captures/engine_d7_20261212_144942.*`):
- Slot 10: 3 hot undos, then 7 fetches of 7 states (3 sectors); 0 refused; the slot restored; `evicted_undo` 0.
- 0 missed hard deadlines, 0 overruns, 0 underruns; non-engine ≤ 660 µs.
- **The worst persistence grain was 1,338 µs, over g = 810 µs.** It is one card sector read: the card's worst
  `sector_read` in the window was 1,334 µs. The time is taken after the driver's own wait for the card, so it is
  inside the SD library's `readSector`. The card's own latency or the card still busy from a save are not told apart.
  The E4.6d — the fetch check measured 337 µs.

**Full D7 with G** (same image; `captures/engine_d7_20261212_145149.*`):

| Phase | Missed / overruns / underruns | Late joins | Worst grain | Non-engine | USB NoteOn late |
|---|---|---|---|---|---|
| B0 | 0 / **1** / 0 | 0 | 331 µs | 1,996 µs | 4.9 ms |
| B | 0 / 0 / 0 | 0 | 269 µs | 1,884 µs | 6.0 ms |
| A | 0 / 0 / 0 | 0 | 272 µs | 493 µs | 6.0 ms |
| C | 0 / 0 / 0 | 0 | 286 µs | 947 µs | 6.0 ms |
| D | 0 / 0 / 0 | 0 | 480 µs | 1,999 µs | 8.7 ms |
| E | 0 / 0 / 0 | 0 | 469 µs | 1,019 µs | 9.2 ms |
| F | 0 / 0 / 0 | 0 | 478 µs | 1,406 µs | 10.7 ms |
| G | 0 / 0 / 0 | 0 | 453 µs | **2,214 µs** | 10.7 ms |

- **G:** slot 32, 20 fetches of 20 states (168 sectors), 0 refused, 0 cancelled; 20 redos; the slot restored;
  `evicted_undo` 0. The worst persistence grain was 339 µs (a 336 µs sector read).
- **Edits:** 30 / 30 overdubs; 20 / 20 and 60 / 60 undo / redo.

**New or recurring:**
- **G's non-engine stretch was 2,214 µs, over B_max**, from the `send` stage at 1,643 µs (≤ 98 µs in every other phase).
  Not attributed. The run did not read the board's USB MIDI output (`--drain-usb` off), so a USB write waiting on the
  host is one candidate. The non-engine figure is the sum of each stage's worst, not one measured stretch.
- **One B0 scheduler overrun** (a job past its declared grain count), as in two earlier runs today. Not attributed.
- **A 1.33 ms sector read** in G alone; 336 µs in the full run.
- The LED stage stayed ≤ 365 µs; the 1,416 µs spike did not recur.

## Send-stage spike attributed: not the send code (2026-12-12, owner: "Yes, send stage")

**Probe** (temporary, removed; `#ENGINE,sendparts,` in `!ENGINE play`). It timed each part of the send stage: DIN
writes, the USB device writes with `send_now` and the count of writes over 300 µs, the USB-host drain, the heartbeat
and the boot report. It also kept the worst whole send-stage body, measured from just after the stage's crumb to just
before the next, with its transmit part. The suspect was `usbMIDI.send`, which waits up to 40 ms for a free USB
transfer when the computer has not collected the previous ones.

**Two full D7 runs** (images `2d9350ab…` and `ddcc49ea…`; `captures/engine_d7_20261212_150536.*`,
`captures/engine_d7_20261212_151330.*`):

| | Run 1 | Run 2 |
|---|---|---|
| `send` stage, worst of any phase | 141 µs | 139 µs |
| USB writes, worst call | 6 µs | 6 µs |
| USB writes over 300 µs | 0 | 0 |
| Send-stage body, worst | — | 9 µs |

- In both runs every phase had 0 missed deadlines, 0 underruns and a non-engine stretch ≤ 1,957 µs.
- G restored slot 32 each time (14 fetches, 0 refused).
- The single B0 overrun recurred in run 1, not in run 2.

**Attribution.** The send code itself takes at most 9 µs. A USB write never waited. The stage's 60–140 µs, and so the
earlier 1,643 µs, is time spent outside it inside the stage's window, which can only be interrupt service. The
1,643 µs did not recur in either run. The sporadic LED-stage spikes (1,416 µs; 3.9 ms in the first run) fit the same
pattern: a stage's worst time is mostly interrupt time, not that stage's own work. Which interrupt is not established.

