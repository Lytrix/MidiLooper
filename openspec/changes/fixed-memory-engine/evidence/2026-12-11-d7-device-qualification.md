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
