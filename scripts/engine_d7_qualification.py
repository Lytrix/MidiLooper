#!/usr/bin/env python3
"""D7 device qualification of the fixed-memory engine (fixed-memory-engine tasks D7 / E10).

Drives the board over its USB serial console (`!ENGINE …`) and its USB MIDI input, at 300 BPM on the internal clock,
with all eight tracks playing, through six measured phases:

  A  the owner's set: eight tracks, a 64-bar and a 31-bar loop among them
  B  eight dense tracks: a dense take recorded per track into an empty scratch slot, all eight then playing
  C  clustered switches: every track launches to another slot at the same moment, ten rounds (checkpoint resumes and
     warm-ups, boundaries, latency)
  D  continuous overdubbing with revision changes: 30 dense overdubs on one slot, the other tracks playing
  E  cached undo / redo on that slot
  F  undo / redo after a reboot (the history is reloaded hot: no fetch)
  G  uncached undo: the slot with the most steps on the card is launched and undone below its hot history, so each
     further undo fetches a state from the card while eight tracks play; then redone to where it was (its current
     state's identity is checked)

Each phase is one measurement window: `!ENGINE take` before (reset) and after (worst stages, grains, pass, card), and
`!ENGINE play` before and after (cumulative counters: grains per class, missed hard deadlines, time in grains, per-track
boundaries / underruns / warm-ups, per-port lateness). The serial log goes to `captures/`, one JSON line per phase to
`--out`.

Scratch slots must be empty (the script refuses otherwise); the takes it records there are undone at the end, so the
slots are empty again with the steps as redo. G undoes and then redoes a saved slot (the owner allows changing saved
loops through engine gestures for checks): it ends where it began. Nothing is written to the card but the engine's own
autosave and history.
"""

from __future__ import annotations

import argparse
import glob
import json
import queue
import re
import sys
import threading
import time
from pathlib import Path

import mido
import serial

ROOT = Path(__file__).resolve().parent.parent
BPM = 300
BAR_S = 4 * 60.0 / BPM            # 0.8 s at 300 BPM
STEP_S = BAR_S / 16               # a 16th
OWNER_SLOTS = [11, 24, 7, 17, 9, 6, 48, 1]        # 64, 31, 24, 16, 3, 4, 3, 4 bars
SCRATCH_SLOTS = [12, 13, 14, 15, 19, 20, 21, 22]
OVERDUB_TRACK = 1                 # overdubs and undo on SCRATCH_SLOTS[1]


class Console:
    def __init__(self, log_path: Path):
        port = glob.glob("/dev/cu.usbmodem*")
        if not port:
            sys.exit("no Teensy serial port")
        self.port_name = port[0]
        self.log = log_path.open("a", buffering=1)
        self.lines: "queue.Queue[str]" = queue.Queue()
        self._open()
        threading.Thread(target=self._reader, daemon=True).start()

    def _open(self):
        self.s = serial.Serial(self.port_name, 115200, timeout=0.05)

    def _reader(self):
        buf = b""
        while True:
            try:
                buf += self.s.read(65536)
            except Exception:
                time.sleep(0.2)
                continue
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                line = raw.decode(errors="replace").rstrip("\r")
                self.log.write(f"{time.time():.3f} {line}\n")
                self.lines.put(line)

    def drain(self):
        while not self.lines.empty():
            self.lines.get_nowait()

    def cmd(self, text: str, until: str | None = None, timeout: float = 15.0) -> list[str]:
        """Sends a console line; collects lines until one matches `until` (default: this verb's `result=` reply)."""
        self.drain()
        self.log.write(f"{time.time():.3f} >> {text}\n")
        self.s.write((text + "\n").encode())
        verb = text.split()[1] if text.startswith("!ENGINE ") else text
        pattern = re.compile(until or rf"^#ENGINE,{re.escape(verb)},result=")
        got, end = [], time.time() + timeout
        while time.time() < end:
            try:
                line = self.lines.get(timeout=0.1)
            except queue.Empty:
                continue
            got.append(line)
            if pattern.search(line):
                return got
        raise TimeoutError(f"{text!r}: no reply matching {pattern.pattern}")

    def result(self, text: str) -> int:
        line = self.cmd(text)[-1]
        return int(re.search(r"result=(\d+)", line).group(1))


def fields(line: str) -> dict[str, int]:
    return {k: int(v) for k, v in re.findall(r"([a-z_]+)=(-?\d+)", line)}


def play_snapshot(c: Console) -> dict:
    lines = c.cmd("!ENGINE play", until=r"^#ENGINE,play_port,p=2,")
    snap = {"tracks": {}, "ports": {}}
    for l in lines:
        if l.startswith("#ENGINE,play,"):
            snap["sched"] = fields(l)
        elif l.startswith("#ENGINE,play_track,"):
            f = fields(l)
            snap["tracks"][f["t"]] = f
        elif l.startswith("#ENGINE,play_port,"):
            f = fields(l)
            snap["ports"][f["p"]] = f
        elif l.startswith(("#ENGINE,tickparts,", "#ENGINE,dispparts,", "#ENGINE,sendparts,")):  # an attribution image only
            snap["tickparts"] = fields(l)
    return snap


def take(c: Console) -> dict:
    lines = c.cmd("!ENGINE take", until=r"^#ENGINE,take,slot=")
    out = {"gaps": []}
    for l in lines:
        for key in ("stages", "grain_worst", "card", "cold", "fetch", "card_write"):
            if l.startswith(f"#ENGINE,{key},"):
                out[key] = fields(l)
        if l.startswith("#ENGINE,take,pass_max_us="):
            out["pass"] = fields(l)
        if l.startswith("#ENGINE,gap,"):
            out["gaps"].append(fields(l))
    return out


def history(c: Console) -> dict:
    lines = c.cmd("!ENGINE history", until=r"^#ENGINE,history_spread")
    return {"history": next((fields(l) for l in lines if l.startswith("#ENGINE,history,")), {}),
            "slots": next((l for l in lines if l.startswith("#ENGINE,history_slots")), ""),
            "cold": next((l for l in lines if l.startswith("#ENGINE,history_cold")), "")}


# Counters that grow; a phase reports their increase. The `max_*` ones are already worst values since boot.
TRACK_DELTA = ("switches", "late_source", "checkpoint_starts", "warmup_starts", "underruns", "stale", "refused",
               "late_joins", "late_join_missed", "join_overflow")
PORT_DELTA = ("suppressed", "expired", "param_dropped", "lanes_full")
SCHED_DELTA = ("passes", "grain_busy_us", "grains", "hard", "transition", "display", "persistence", "background",
               "overruns", "missed_deadlines", "slack_forced")


def delta(a: dict, b: dict) -> dict:
    s = {k: (b["sched"][k] - a["sched"][k]) % (1 << 32) for k in SCHED_DELTA}
    elapsed = (b["sched"]["now_us"] - a["sched"]["now_us"]) % (1 << 32)
    s["elapsed_us"] = elapsed
    s["cpu_share_grains"] = round(s["grain_busy_us"] / elapsed, 4) if elapsed else 0
    tracks = {t: {k: b["tracks"][t][k] - a["tracks"][t][k] for k in TRACK_DELTA}
              | {k: b["tracks"][t][k] for k in ("max_boundaries", "max_latency_ticks", "max_late_ticks")}
              for t in b["tracks"]}
    ports = {p: {k: b["ports"][p][k] - a["ports"][p][k] for k in PORT_DELTA}
             | {k: b["ports"][p][k] for k in ("max_on_late_us", "max_off_late_us")} for p in b["ports"]}
    return {"sched": s, "tracks": tracks, "ports": ports}


class Midi:
    def __init__(self):
        name = next((n for n in mido.get_output_names() if "Teensy" in n), None)
        if name is None:
            sys.exit("no Teensy MIDI output")
        self.out = mido.open_output(name)

    def stream(self, channel: int, seconds: float, chord: int, base: int):
        """Dense input: a `chord`-note chord every 16th, held half a 16th, pitches moving each step."""
        end = time.perf_counter() + seconds
        step, nxt = 0, time.perf_counter()
        while nxt < end:
            pitches = [base + ((step * 5 + i * 3) % 24) for i in range(chord)]
            for p in pitches:
                self.out.send(mido.Message("note_on", channel=channel, note=p, velocity=64 + (step % 48)))
            time.sleep(max(0.0, nxt + STEP_S / 2 - time.perf_counter()))
            for p in pitches:
                self.out.send(mido.Message("note_off", channel=channel, note=p, velocity=0))
            nxt += STEP_S
            step += 1
            time.sleep(max(0.0, nxt - time.perf_counter()))


class Run:
    def __init__(self, args):
        stamp = time.strftime("%Y%m%d_%H%M%S")
        (ROOT / "captures").mkdir(exist_ok=True)
        self.c = Console(ROOT / "captures" / f"engine_d7_{stamp}.log")
        self.m = Midi()
        self.drain = None
        if args.drain_usb:  # the computer reads the board's USB MIDI output, as a DAW would
            name = next(n for n in mido.get_input_names() if "Teensy" in n)
            self.drain = mido.open_input(name, callback=lambda msg: None)
        self.out = Path(args.out or ROOT / "captures" / f"engine_d7_{stamp}.jsonl")
        self.args = args

    def measure(self, name: str, activity, **extra):
        take(self.c)
        a = play_snapshot(self.c)
        t0 = time.time()
        info = activity() or {}
        worst = take(self.c)
        b = play_snapshot(self.c)
        row = {"phase": name, "wall_s": round(time.time() - t0, 1), **worst, **delta(a, b), **info, **extra}
        if "tickparts" in b:
            row["tickparts"] = b["tickparts"]
        with self.out.open("a") as f:
            f.write(json.dumps(row) + "\n")
        s, p = row["sched"], row.get("pass", {})
        stages = row.get("stages", {})
        non_engine = sum(stages.get(k, 0) for k in ("input", "serial", "send", "surface", "leds", "screen"))
        print(f"[{name}] {row['wall_s']} s  grain_worst={row.get('grain_worst')}  pass_max={p.get('pass_max_us')}  "
              f"non_engine<={non_engine}  missed={s['missed_deadlines']}  overruns={s['overruns']}  "
              f"cpu={s['cpu_share_grains']}  underruns={sum(t['underruns'] for t in row['tracks'].values())}  "
              f"warmups={sum(t['warmup_starts'] for t in row['tracks'].values())}  "
              f"late_on={[q['max_on_late_us'] for q in row['ports'].values()]}  gaps={len(row['gaps'])}", flush=True)
        if "tickparts" in row:
            print(f"    ticks={stages.get('ticks')}  parts={row['tickparts']}", flush=True)
        return row

    def hold(self, seconds):
        return lambda: time.sleep(seconds)

    def launch_all(self, slots):
        for t, s in enumerate(slots):
            self.c.result(f"!ENGINE launch {t} {s}")

    def dense_take(self, t: int, slot: int, bars: int, chord: int):
        """A Record on a stopped track starts at the next bar (on a playing one: at its loop end — `recordDue`)."""
        self.c.result(f"!ENGINE select {t}")
        r = self.c.result(f"!ENGINE record {t} {slot}")
        if r != 0:
            raise RuntimeError(f"record {t} {slot}: result {r}")
        self.m.stream(t, (bars + 1) * BAR_S, chord, 36 + 6 * t)
        r = self.c.result(f"!ENGINE end {t}")
        if r != 0:
            raise RuntimeError(f"end {t}: result {r} (the take never started)")
        time.sleep(2 * BAR_S)

    def check_scratch_empty(self):
        for s in SCRATCH_SLOTS:
            lines = self.c.cmd(f"!ENGINE dump-slot {s}", until=r"#ENGINE,dump,(none|end)", timeout=20)
            if not lines[-1].endswith("none"):
                sys.exit(f"scratch slot {s} is not empty: refusing")

    def go(self):
        c = self.c
        self.check_scratch_empty()
        c.result(f"!ENGINE bpm {BPM}")
        c.result("!ENGINE start")
        phases = self.args.phases
        if phases == "G":
            self.launch_all(OWNER_SLOTS)
            time.sleep(4 * BAR_S)
            self.fetched_undo()
            c.result("!ENGINE stop")
            return

        # Every track on its empty scratch slot: a Record on a track playing content would wait for that loop's end.
        self.launch_all(SCRATCH_SLOTS)
        time.sleep(2 * BAR_S)

        def record_all():  # each recorded track then plays its take: track t records while t tracks play
            for t, s in enumerate(SCRATCH_SLOTS):
                self.dense_take(t, s, 16 if t == 0 else 4, self.args.chord)
        self.measure("B0_dense_takes_recorded_while_playing", record_all)
        self.measure("B_8_dense_tracks", self.hold(self.args.window))

        self.launch_all(OWNER_SLOTS)
        time.sleep(4 * BAR_S)
        self.measure("A_owner_set_8_tracks", self.hold(self.args.window))
        if phases == "BA":
            self.cleanup()
            return

        def clustered():
            for i in range(10):
                self.launch_all(OWNER_SLOTS if i % 2 == 0 else SCRATCH_SLOTS)
                time.sleep(3.0)
            self.launch_all(SCRATCH_SLOTS)
            time.sleep(4 * BAR_S)  # `launch` switches on the next 16th
        self.measure("C_clustered_switches", clustered)

        slot = SCRATCH_SLOTS[OVERDUB_TRACK]

        def overdubs():
            c.result(f"!ENGINE select {OVERDUB_TRACK}")
            taken = 0
            for i in range(30):
                r = c.result(f"!ENGINE overdub {OVERDUB_TRACK}")
                self.m.stream(OVERDUB_TRACK, 1.2, self.args.chord, 40 + (i % 12))
                c.result(f"!ENGINE end {OVERDUB_TRACK}")
                taken += r == 0
                time.sleep(0.3)
            return {"overdubs_sent": 30, "overdubs_ok": taken}
        self.measure("D_30_dense_overdubs", overdubs, **history(c))

        def undo_redo():
            n = 0
            for _ in range(10):
                n += c.result(f"!ENGINE undo {slot}") == 0
                time.sleep(0.5)
            for _ in range(10):
                n += c.result(f"!ENGINE redo {slot}") == 0
                time.sleep(0.5)
            return {"undo_redo_ok": n}
        self.measure("E_cached_undo_redo", undo_redo)

        # F: a reboot leaves every history step on the card.
        c.s.write(b"!REBOOT\n")
        c.s.close()
        time.sleep(6)
        for _ in range(40):
            try:
                c.port_name = glob.glob("/dev/cu.usbmodem*")[0]
                c._open()
                break
            except Exception:
                time.sleep(0.5)
        time.sleep(3)
        c.result(f"!ENGINE bpm {BPM}")
        c.result("!ENGINE start")
        self.launch_all(SCRATCH_SLOTS)
        time.sleep(4 * BAR_S)

        def cold_undo():
            n = 0
            for _ in range(30):
                n += c.result(f"!ENGINE undo {slot}") == 0
                time.sleep(0.6)
            for _ in range(30):
                n += c.result(f"!ENGINE redo {slot}") == 0
                time.sleep(0.6)
            return {"undo_redo_ok": n}
        self.measure("F_undo_redo_after_reboot", cold_undo)
        self.fetched_undo()

        self.cleanup()

    def fetched_undo(self):
        """G: undo a slot below its hot states, so each press fetches a state from the card; then redo it back."""
        c = self.c
        h = history(c)
        cold = {int(a): int(b) for a, b in re.findall(r",(\d+):(\d+)", h["cold"])}
        if not cold:
            print("[G] no slot has steps on the card: uncached undo not exercised", flush=True)
            return
        slot = max(cold, key=cold.get)
        before = self.slot_head(slot)
        c.result(f"!ENGINE launch 0 {slot}")
        time.sleep(2 * BAR_S)
        pre_fetch, pre_hist = take(c).get("fetch", {}), h["history"]
        presses = {"undo": 0, "undo_refused": 0, "redo": 0}

        def undo_through_card():
            for _ in range(160):  # never into the empty slot: stop at the oldest state once nothing is left on the card
                u, k = self.depths(slot)
                if u == 0 and k == 0:
                    break
                ok = c.result(f"!ENGINE undo {slot}") == 0
                presses["undo" if ok else "undo_refused"] += 1
                time.sleep(0.6)
            for _ in range(160):
                if c.result(f"!ENGINE redo {slot}") != 0:
                    break
                presses["redo"] += 1
                time.sleep(0.6)
            return presses
        row = self.measure("G_uncached_undo_fetched_from_card", undo_through_card, slot=slot, cold_before=cold[slot])
        after = self.slot_head(slot)
        post_hist = history(c)["history"]
        fetch = {k: row.get("fetch", {}).get(k, 0) - pre_fetch.get(k, 0) for k in pre_fetch}
        check = {"phase": "G_check", "slot": slot, "fetch": fetch, "head_before": before, "head_after": after,
                 "restored": before == after,
                 "evicted_undo": post_hist.get("evicted_undo", 0) - pre_hist.get("evicted_undo", 0)}
        with self.out.open("a") as f:
            f.write(json.dumps(check) + "\n")
        print(f"[G] slot {slot}: {presses}  fetch={fetch}  restored={before == after}  "
              f"evicted_undo={check['evicted_undo']}", flush=True)
        if before != after:
            sys.exit(f"slot {slot} did not return to its state: {before} -> {after} (redo it by hand)")

    def slot_head(self, slot: int) -> str:
        lines = self.c.cmd(f"!ENGINE dump-slot {slot}", until=r"#ENGINE,dump,(none|end)", timeout=20)
        return next((l for l in lines if l.startswith("#ENGINE,dump,slot=")), "none")

    def depths(self, slot: int) -> tuple[int, int]:
        """The slot's hot undo steps and its steps on the card."""
        h = history(self.c)
        u = re.search(rf",{slot}:(\d+)/", h["slots"])
        k = re.search(rf",{slot}:(\d+)", h["cold"])
        return (int(u.group(1)) if u else 0), (int(k.group(1)) if k else 0)

    def cleanup(self):
        """Leaves the scratch slots empty again (each take undone to before its Record; the steps stay as redo)."""
        c = self.c
        for t in range(8):
            c.result(f"!ENGINE launch {t} {OWNER_SLOTS[t]}")
        time.sleep(2 * BAR_S)
        for s in SCRATCH_SLOTS:
            for _ in range(40):
                if c.result(f"!ENGINE undo {s}") != 0:
                    break
        time.sleep(15)  # the undo reaches the card some seconds later: a reboot before then restores the takes
        print(json.dumps(history(c)), flush=True)
        c.result("!ENGINE stop")
        print(f"results: {self.out}", flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--window", type=float, default=60.0, help="seconds per steady phase (A, B)")
    ap.add_argument("--chord", type=int, default=8, help="notes per 16th in the dense takes and overdubs")
    ap.add_argument("--phases", choices=("all", "BA", "G"), default="all",
                    help="BA: the dense takes, B and A only; G: the uncached undo alone, on the owner's set")
    ap.add_argument("--drain-usb", action="store_true", help="read the board's USB MIDI output during the run")
    ap.add_argument("--out", help="JSON lines file (default: captures/engine_d7_<stamp>.jsonl)")
    Run(ap.parse_args()).go()


if __name__ == "__main__":
    main()
