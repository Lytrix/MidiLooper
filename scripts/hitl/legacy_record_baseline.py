#!/usr/bin/env python3
"""Local hardware automation baseline for record/overdub per track.

This script runs on the Mac and drives a connected Teensy over USB MIDI.
It automates:
  - track select
  - record start
  - record stop (which returns to playback in firmware)
  - overdub start
  - overdub stop
  - a second overdub pass (2 bars, C0–B1 one-beat notes — default; disable with
    --second-overdub-bars 0)
while streaming dense chromatic notes plus CC data on a recordable channel.

It can optionally read USB serial capture output from the Teensy capture build
to assert expected Track state transitions. When serial capture is enabled, the
run aborts if no serial lines arrive for 20 seconds (crash/hang detection) and
writes the capture log plus JSON report before exiting.
"""
from __future__ import annotations

from contextlib import contextmanager

import argparse
import json
import re
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Optional

try:
    import mido
except ImportError as exc:  # pragma: no cover - import guard
    raise SystemExit(
        "Missing dependency 'mido'. Install with:\n"
        "  python3 -m pip install mido python-rtmidi pyserial"
    ) from exc

from hitl.device_time import device_stamp_us, human_line_device_us

from hitl.capture_transitions import (
    _count_capture_state_entries,
    _count_capture_transitions,
    _count_human_log_transition_events,
    _effective_transition_actual,
    _extract_recs_lengths_from_human_logs,
    _latest_track_is,
    _latest_track_state,
    _merge_transition_counts_with_evidence,
    _parse_cap_micros,
    _parse_disp_track_state,
    _phase_ts_from_marker_line,
    _record_entry_to_recording_count,
    _serial_capture_sparse_for_verification,
    _serial_has_recording_active,
    _serial_has_armed_after,
    _serial_has_playing_after_record_stop,
    _serial_has_overdubbing_after,
    serial_issue_is_evidence_absent,
    _serial_has_overdubbing_stopped,
    _wait_for_armed_state,
    _wait_for_recording_active,
    _wait_for_state_entry_count,
    _wait_for_transition_count,
    _wait_until_latest_state_not,
)
from hitl.persistence_rows import extract_persistence_heap_rows, extract_persistence_work_rows
from hitl.verify.deferred_persist_nonblocking import (
    deferred_persist_nonblocking_issues,
    summarize_deferred_persist_nonblocking,
)
from hitl.verify.deferred_persist_large_loop_bounds import (
    deferred_persist_large_loop_bounds_issues,
    summarize_deferred_persist_large_loop_bounds,
)
from hitl.verify.midi_boundary_timing import (
    midi_boundary_timing_issues,
    summarize_midi_boundary_timing,
)
from hitl.boot_handoff import wait_for_boot_handoff
from hitl.control_constants import (
    CONTROL_CHANNEL_1BASED,
    DEFAULT_LONG_RUN_BAR_THRESHOLD,
    DEFAULT_RECORD_NOTE_SPAN_MIN_RATIO,
    DEFAULT_RECORD_STOP_RAM2_FLOOR_BYTES,
    DEFAULT_RECORD_STOP_RAM2_WARN_BYTES,
    GLOBAL_TRANSPORT_NOTE,
    MIDI_CLOCKS_PER_BAR,
    MIDI_CLOCKS_PER_BEAT,
    OVERDUB_GRID_STEP_CLOCKS,
    PLAY_STOP_BUTTON_NOTE,
    RECORD_BUTTON_NOTE,
    RECORD_GRID_STEP_CLOCKS,
    TICKS_PER_16TH_STEP,
    TICKS_PER_8TH_STEP,
    TICKS_PER_BAR,
    TICKS_PER_BEAT,
    TRACK_SELECT_NOTE_BASE,
)
from hitl.midi_io import (
    _drain_input_messages,
    _find_midi_port,
    _send_long_press,
    _send_multi_short_press,
    _send_short_press,
)
from hitl.serial_collector import RunAbort, SerialCaptureCollector, _wait_for_serial_line_idle
from hitl.serial_tick_anchor import (
    TRANSPORT_SHORT_DEBOUNCE_MS,
    record_button_lead_seconds,
    record_stop_press_advance_clocks as _record_stop_press_advance_clocks,
)
from hitl.serial_timing import (
    extract_first_note_offset as _extract_first_note_offset,
    extract_phase_boundaries as _extract_phase_boundaries,
    extract_phase_sessions as _extract_phase_sessions,
    phase_start_delay_clocks as _phase_start_delay_clocks,
)
from hitl.serial.protocol import extract_recs_stop_lengths
from hitl.contract import (
    ActionEvidence,
    ActionOutcome,
    ActionResultKind,
    CaptureIntegrity,
    HitlVerdict,
    process_exit_code,
    report_hitl_run,
)
from hitl.recovery import log_action_outcome, request_state_transition
from hitl.device_time import device_stamp_us, human_line_device_us
from hitl.serial_transport import (
    resolve_wall_tempo_for_proxy as _resolve_wall_tempo_for_proxy,
    serial_capture_active as _serial_capture_active,
    serial_follow_active as _serial_follow_active,
    serial_global_transport_running,
    serial_lines_show_bpm_activity as _serial_lines_show_bpm_activity,
    serial_lines_show_running_transport as _serial_lines_show_running_transport,
    serial_lines_show_transport_activity as _serial_lines_show_transport_activity,
    serial_sequencer_running as _serial_sequencer_running,
    use_serial_transport_proxy as _use_serial_transport_proxy,
)
from hitl.transport_clock import (
    clock_seen_within as _clock_seen_within,
    control_action_log as _control_action_log,
    transport_press_count as _transport_press_count,
    ensure_midi_clock as _ensure_midi_clock,
    ensure_transport_clock as _ensure_midi_clock_or_serial_proxy,
    stream_pattern_for_bars as _stream_pattern_for_bars,
    set_active_clock_reader as _set_active_clock_reader,
    wait_for_clock_pulses as _wait_for_clock_pulses,
)
from hitl.midi_clock import (
    MidiClockMaster as _MidiClockMaster,
    MidiClockReader as _MidiClockReader,
)


@dataclass(frozen=True)
class TransitionExpectation:
    from_state: str
    to_state: str
    per_track_min: int


EXPECTED_TRANSITIONS = (
    TransitionExpectation("ARMED", "RECORDING", 1),
    TransitionExpectation("RECORDING", "STOPPED_RECORDING", 1),
    TransitionExpectation("STOPPED_RECORDING", "PLAYING", 1),
    TransitionExpectation("PLAYING", "OVERDUBBING", 1),
    TransitionExpectation("OVERDUBBING", "PLAYING", 1),
)

STOP_STAGE_SEQUENCE: tuple[str, ...] = (
    "record_stop",
    "seal",
    "publish",
    "finalize",
    "visual_cache_request",
    "revt_queue",
    "state_advance",
    "save_request",
)

# S4f.17: the production Record stop is a **deferred** job, so the edge no longer seals and
# publishes inline. The stages above are the inline route's; on the deferred route `seal` and
# `publish` do not exist at all, and the commit is evidenced by the worker's publication (the
# `RecordPassAdded` undo entry and the loop's `PERS` rows, both asserted separately) rather than by
# edge stage rows. The edge says which route ran: `finalize` carries the `deferred` outcome.
#
# This is a route-dependent requirement, not a relaxation: on the deferred route `finalize` must be
# present *and* carry `deferred`, so a run that never handed the commit off fails here instead of
# passing on a stage set that no longer exists.
DEFERRED_STOP_STAGE_SEQUENCE: tuple[str, ...] = (
    "record_stop",
    "finalize",
    "visual_cache_request",
    "revt_queue",
    "state_advance",
    "save_request",
)

PERSISTENCE_STAGE_SEQUENCE: tuple[str, ...] = (
    "request",
    "dispatch",
    "result",
)


def _expected_transition_expectations(args: argparse.Namespace) -> tuple[TransitionExpectation, ...]:
    if getattr(args, "record_only", False):
        return (
            TransitionExpectation("ARMED", "RECORDING", 1),
            TransitionExpectation("RECORDING", "STOPPED_RECORDING", 1),
            TransitionExpectation("STOPPED_RECORDING", "PLAYING", 1),
        )
    overdub_pass_count = 2 if getattr(args, "second_overdub_bars", 0) else 1
    return (
        TransitionExpectation("ARMED", "RECORDING", 1),
        TransitionExpectation("RECORDING", "STOPPED_RECORDING", 1),
        TransitionExpectation("STOPPED_RECORDING", "PLAYING", 1),
        TransitionExpectation("PLAYING", "OVERDUBBING", overdub_pass_count),
        TransitionExpectation("OVERDUBBING", "PLAYING", overdub_pass_count),
    )


def _stream_dense_chromatic(
    out_port: mido.ports.BaseOutput,
    in_port: mido.ports.BaseInput,
    *,
    midi_channel_1based: int,
    root_note: int,
    semitone_span: int,
    duration_s: float,
    note_gap_ms: int,
    gate_ms: int,
    cc_number: int,
    cc_step: int,
    abort: Optional[RunAbort] = None,
) -> tuple[int, int]:
    ch = midi_channel_1based - 1
    start = time.monotonic()
    note_on_count = 0
    cc_count = 0
    i = 0
    cc_val = 0

    while time.monotonic() - start < duration_s:
        if abort is not None and abort.check() is not None:
            break
        note = root_note + (i % semitone_span)
        out_port.send(mido.Message("note_on", channel=ch, note=note, velocity=98))
        note_on_count += 1
        out_port.send(mido.Message("control_change", channel=ch, control=cc_number, value=cc_val))
        cc_count += 1

        time.sleep(max(gate_ms, 1) / 1000.0)
        out_port.send(mido.Message("note_off", channel=ch, note=note, velocity=0))
        time.sleep(max(note_gap_ms, 1) / 1000.0)

        i += 1
        cc_val = (cc_val + cc_step) % 128
        _drain_input_messages(in_port)

    return note_on_count, cc_count


def _stream_overdub_wrap_note_off_test(
    out_port: mido.ports.BaseOutput,
    in_port: mido.ports.BaseInput,
    *,
    midi_channel_1based: int,
    wrap_note: int,
    loop_bars: int,
    target_bars: int,
    phase_start_delay_bars: int,
    phase_start_delay_beats: int,
    max_seconds_guard: float,
    abort: Optional[RunAbort] = None,
) -> tuple[int, int, int, dict[str, float]]:
    """Hold one note across a loop wrap, then release in the head window."""
    if loop_bars <= 0:
        raise ValueError("loop_bars must be > 0")
    if phase_start_delay_bars < 0:
        raise ValueError("phase_start_delay_bars must be >= 0")
    if phase_start_delay_beats < 0:
        raise ValueError("phase_start_delay_beats must be >= 0")

    loop_clocks = loop_bars * MIDI_CLOCKS_PER_BAR
    # Run one extra loop cycle so tail-on and post-wrap head-off both fit.
    target_clocks = max(target_bars, loop_bars + 1) * MIDI_CLOCKS_PER_BAR
    phase_delay_clocks = (phase_start_delay_bars * MIDI_CLOCKS_PER_BAR) + (
        phase_start_delay_beats * 24
    )
    ch = midi_channel_1based - 1
    note_on_sent = False
    note_off_sent = False
    note_on_pos: Optional[int] = None
    phase_clock_count = 0
    clock_count_total = 0
    start = time.monotonic()

    while phase_clock_count < target_clocks:
        if abort is not None and abort.check() is not None:
            break
        if time.monotonic() - start > max_seconds_guard:
            break
        msg = in_port.poll()
        if msg is None:
            time.sleep(0.0005)
            continue
        if msg.type != "clock":
            continue
        clock_count_total += 1
        phase_clock_count += 1
        if phase_clock_count <= phase_delay_clocks:
            continue
        pos_in_loop = (phase_clock_count - phase_delay_clocks - 1) % loop_clocks
        if not note_on_sent and pos_in_loop >= loop_clocks - 24:
            out_port.send(mido.Message("note_on", channel=ch, note=wrap_note, velocity=100))
            note_on_sent = True
            note_on_pos = pos_in_loop
        elif (
            note_on_sent
            and not note_off_sent
            and note_on_pos is not None
            and pos_in_loop < note_on_pos
        ):
            out_port.send(mido.Message("note_off", channel=ch, note=wrap_note, velocity=0))
            note_off_sent = True

    if note_on_sent and not note_off_sent:
        out_port.send(mido.Message("note_off", channel=ch, note=wrap_note, velocity=0))
        note_off_sent = True

    timing = {
        "grid_steps_emitted": 1.0 if note_on_sent else 0.0,
        "max_abs_grid_jitter_clocks": 0.0,
        "mean_abs_grid_jitter_clocks": 0.0,
        "stop_press_sent_during_stream": 0.0,
        "wrap_note_on_sent": 1.0 if note_on_sent else 0.0,
        "wrap_note_off_sent": 1.0 if note_off_sent else 0.0,
    }
    return int(note_on_sent), int(note_off_sent), clock_count_total, timing


def _stream_pattern_for_seconds(
    out_port: mido.ports.BaseOutput,
    *,
    midi_channel_1based: int,
    low_note: int,
    high_note: int,
    step_seconds: float,
    duration_s: float,
    cc_number: int,
    cc_step: int,
    abort: Optional[RunAbort] = None,
) -> tuple[int, int]:
    """Send a note pattern paced by wall-clock duration."""
    if high_note < low_note:
        raise ValueError("high_note must be >= low_note")
    if step_seconds <= 0:
        raise ValueError("step_seconds must be > 0")
    if duration_s <= 0:
        return 0, 0

    ch = midi_channel_1based - 1
    note_range = list(range(low_note, high_note + 1))
    note_index = 0
    note_on_count = 0
    cc_count = 0
    cc_val = 0
    start = time.monotonic()

    while True:
        if abort is not None and abort.check() is not None:
            break
        elapsed = time.monotonic() - start
        if elapsed >= duration_s:
            break
        note = note_range[note_index % len(note_range)]
        out_port.send(mido.Message("note_on", channel=ch, note=note, velocity=98))
        out_port.send(mido.Message("control_change", channel=ch, control=cc_number, value=cc_val))
        note_on_count += 1
        cc_count += 1

        gate_seconds = max(0.005, step_seconds * 0.5)
        time.sleep(gate_seconds)
        out_port.send(mido.Message("note_off", channel=ch, note=note, velocity=0))

        rest = step_seconds - gate_seconds
        if rest > 0:
            time.sleep(rest)

        note_index += 1
        cc_val = (cc_val + cc_step) % 128

    return note_on_count, cc_count


def _count_capture_record_markers(lines: list[str]) -> tuple[int, int]:
    reca = 0
    recs = 0
    for line in lines:
        if "#CAP," in line and ",RECA," in line:
            reca += 1
        if "#CAP," in line and ",RECS," in line:
            recs += 1
    if reca == 0 or recs == 0:
        events = _count_human_log_transition_events(lines)
        if reca == 0:
            reca = events["record_entry"]
        if recs == 0:
            recs = events["recording_stopped"]
    return reca, recs


_CLEAR_RESULTS_EXEMPT_UNDO_PRUNE = frozenset(
    {
        "already_empty_ignored",
        "already_empty_skip",
        "already_empty_after_select_stop",
        "clear_log_confirmed",
        "cleared_without_empty_transition",
        "empty_transition",
    }
)


def _clear_undo_prune_gate_ok(
    clear_precondition_results: list[dict[str, object]],
    clear_undo_prune: dict[str, object],
) -> bool:
    """Pass when clear was confirmed without global-undo prune log, or prune left stack empty."""
    if any(
        str(r.get("result", "")) in _CLEAR_RESULTS_EXEMPT_UNDO_PRUNE
        for r in clear_precondition_results
    ):
        return True
    return bool(clear_undo_prune.get("found")) and bool(clear_undo_prune.get("remaining_zero"))


def _extract_clear_undo_prune(lines: list[str]) -> dict[str, object]:
    pattern = re.compile(
        r"Global undo pruned for slot\s+(?P<slot>\d+):\s+removed=(?P<removed>\d+)\s+remaining=(?P<remaining>\d+)\s+cursor=(?P<cursor>\d+)"
    )
    last_match: Optional[dict[str, int]] = None
    for line in lines:
        m = pattern.search(line)
        if not m:
            continue
        last_match = {
            "slot": int(m.group("slot")),
            "removed": int(m.group("removed")),
            "remaining": int(m.group("remaining")),
            "cursor": int(m.group("cursor")),
        }
    if last_match is None:
        return {
            "found": False,
            "remaining_zero": False,
        }
    return {
        "found": True,
        "remaining_zero": last_match["remaining"] == 0,
        "slot": last_match["slot"],
        "removed": last_match["removed"],
        "remaining": last_match["remaining"],
        "cursor": last_match["cursor"],
    }


def _serial_has_clear_ignored_empty(lines: list[str], *, after_index: int = 0) -> bool:
    for line in lines[after_index:]:
        if "Clear ignored" in line and (
            "track is empty" in line or "selected slot is empty" in line
        ):
            return True
    return False


def _serial_has_clear_aborted(lines: list[str], *, after_index: int = 0) -> bool:
    for line in lines[after_index:]:
        if "Clear aborted" in line:
            return True
    return False


_CLEAR_REFUSED_RE = re.compile(r"Clear refused: deferred save temporarily blocked by ([\w.]+)")

# A temporary refusal is retryable once the owed save settles; bounded so a device that keeps
# refusing still fails visibly (`captures/s4f22-step11-h4`).
CLEAR_REFUSAL_RETRIES = 2
CLEAR_REFUSAL_SAVE_WAIT_S = 30.0


def _serial_clear_refusal(lines: list[str], *, after_index: int = 0) -> Optional[str]:
    """The firmware's **temporary** clear refusal reason, or None when there is none.

    `MidiButtonActions.cpp` distinguishes the two deferred-save outcomes of a clear:

    * `Clear refused: deferred save temporarily blocked by <reason>; slot left untouched, save still
      owed` -- the slot is untouched and the request is retryable once that save settles
      (`post_load_holdoff` is the fresh-boot case: `captures/s4f22-step11-h4` refused the press and
      the run died with `clear_not_confirmed`, because the transition only retries a *disproved*
      request).
    * `Clear aborted: could not complete deferred save first (<reason>)` -- terminal, read by
      `_serial_has_clear_aborted`.

    The newest row wins, so a refusal that a later completed clear superseded is not reported.
    """
    reason: Optional[str] = None
    for line in lines[after_index:]:
        match = _CLEAR_REFUSED_RE.search(line)
        if match:
            reason = match.group(1)
    return reason


def _serial_has_clear_completed(lines: list[str], *, after_index: int = 0) -> bool:
    for line in lines[after_index:]:
        if "MIDI: Clear Track" in line:
            return True
        if "MIDI: Clear selected slot" in line:
            return True
        if "Track cleared @" in line:
            return True
        if "Clear reset non-empty track state to EMPTY" in line:
            return True
    return False


def _count_reca_markers(lines: list[str]) -> int:
    return sum(1 for line in lines if ",RECA," in line and "#CAP," in line)


def _recording_transition_baseline(lines: list[str]) -> int:
    return sum(
        count
        for (from_state, to_state), count in _count_capture_transitions(lines).items()
        if to_state == "RECORDING"
    )


def _armed_transition_baseline(lines: list[str]) -> int:
    return sum(
        count
        for (from_state, to_state), count in _count_capture_transitions(lines).items()
        if to_state == "ARMED"
    )


# Loop-slot row MIDI (Ch.16 notes 50-57): HITL uses slot short press for record arm when
# --loop-slot is set; preview/selected-slot gestures beyond that remain in
# openspec/changes/archive/2026-12-20-slot-performance-interaction/.
LOOP_SELECT_NOTE_BASE = 50  # reserved for slot-performance revert

# The stored-MIDI verification drain only runs while the track is idle, and its first
# slice flattens the whole loop; the five phases measured ~10.2 s end to end
# (`queue_accepted` -> `drain_complete` in `sevt-fix-verify1`). Keep observing past it
# before the take is scored, with headroom for a slower/larger loop.
STORED_VERIFICATION_DRAIN_TIMEOUT_S = 20.0


def _user_track_number(track_index: int) -> int:
    """User-facing track row (1-based). Loop variables use 0-based track_index."""
    return track_index + 1


def _log_loop_slot_report_only(args: Any, *, track_index: int) -> None:
    """Log --loop-slot intent before capture."""
    loop_slot = int(getattr(args, "loop_slot", 0) or 0)
    if loop_slot <= 0:
        return
    track_number = _user_track_number(track_index)
    print(
        f"[info] --loop-slot {loop_slot} on track {track_number} "
        f"(select Loops row note {LOOP_SELECT_NOTE_BASE + loop_slot - 1} before clear; "
        "record/overdub long press clears selected slot)"
    )


def _send_loop_slot_select_press(
    out_port: mido.ports.BaseOutput,
    *,
    loop_slot: int,
    press_ms: int,
) -> None:
    if loop_slot <= 0:
        return
    _send_short_press(
        out_port,
        note=LOOP_SELECT_NOTE_BASE + (loop_slot - 1),
        channel_1based=CONTROL_CHANNEL_1BASED,
        press_ms=press_ms,
    )


def _latest_disp_state(
    lines: list[str],
    *,
    slot_index: Optional[int] = None,
    after_index: int = 0,
) -> Optional[str]:
    """Return transport/capture state from the latest #CAP DISP row."""
    latest_ts = -1
    latest_state: Optional[str] = None
    for line in lines[after_index:]:
        if ",DISP," not in line:
            continue
        parts = line.split(",")
        if len(parts) < 5:
            continue
        try:
            ts = int(parts[1])
            slot = int(parts[3])
            state = parts[4]
        except ValueError:
            continue
        if slot_index is not None and slot != slot_index:
            continue
        if ts >= latest_ts:
            latest_ts = ts
            latest_state = state
    return latest_state


def _recording_currently_active(lines: list[str], *, after_index: int = 0) -> bool:
    """True when the latest ST or DISP row says RECORDING (not historical)."""
    if _latest_track_is(lines, ("RECORDING",), after_index=after_index):
        return True
    return _latest_disp_state(lines, after_index=after_index) == "RECORDING"


def _empty_slot_select_started_recording(
    lines: list[str], *, after_index: int = 0
) -> bool:
    """Empty-slot Loops-row short press arms RECORDING after the tap window.

    [`session_20260909_112010.log`] Loop 1 select-before-clear started capture;
    the following record long-press cleared it (`stopToStopped`) so the seed
    never reached PLAYING.

    Use latest DISP as well as ST: [`session_20260911_092650.log`] flooded
    DISP RECORDING before serial-follow ingested the ST line, so ST-only miss
    let clear long-press run into a live ghost capture.
    """
    return _recording_currently_active(lines, after_index=after_index)


def _arm_already_satisfied(lines: list[str], *, after_index: int = 0) -> bool:
    """True only when the slot is currently ARMED or RECORDING.

    Historical ``RECA`` / "Recording started" after track select must not skip
    a new arm press. [`session_20260910_115153.log`] left latest=STOPPED after
    clear, skipped arm, then aborted the note stream.
    """
    return _latest_track_is(lines, ("ARMED", "RECORDING"), after_index=after_index)


def _stop_live_recording_before_clear(
    out_port: mido.ports.BaseOutput,
    serial_collector: SerialCaptureCollector,
    args: Any,
    *,
    after_index: int,
    abort: RunAbort,
) -> bool:
    """Stop leftover or select-started RECORDING before clear.

    Prior HITL failures can leave the slot RECORDING with no host notes
    ([`session_20260910_115338.log`]). Clear into that state aborts on
    deferred save / stuck drain.
    """
    if not _recording_currently_active(
        serial_collector.snapshot(), after_index=after_index
    ):
        return True
    print(
        "[info] Live RECORDING before clear; "
        "short-press record to stop leftover capture"
    )
    stop_baseline = len(serial_collector.snapshot())
    _send_short_press(
        out_port,
        note=RECORD_BUTTON_NOTE,
        channel_1based=CONTROL_CHANNEL_1BASED,
        press_ms=args.press_ms,
    )
    timeout_s = args.state_sync_timeout_ms / 1000.0
    left_recording = _wait_until_latest_state_not(
        serial_collector,
        states=("RECORDING", "STOPPED_RECORDING"),
        after_index=stop_baseline,
        timeout_s=timeout_s,
        abort=abort,
    )
    if not left_recording:
        print("[error] Timed out waiting for leftover RECORDING to stop before clear")
        return False
    return True


def _selected_slot_disp_empty(
    lines: list[str],
    *,
    loop_slot: int,
    after_index: int = 0,
) -> bool:
    """True when the latest DISP row for ``loop_slot`` reports length 0.

    Used after stopping a select-started empty capture: the slot is already
    empty, so clear long-press is unnecessary ([`session_20260911_093852.log`]).
    """
    if loop_slot <= 0:
        return False
    if _recording_currently_active(lines, after_index=after_index):
        return False
    disp_len = _latest_disp_loop_len(
        lines, slot_index=loop_slot - 1, after_index=after_index
    )
    return disp_len is not None and disp_len == 0


def _selected_slot_provably_empty(
    lines: list[str],
    *,
    loop_slot: int,
    after_index: int = 0,
) -> bool:
    """True when the selected target slot is provably empty.

    The select-before-clear tap starts an empty-slot capture. When that capture is
    stopped, the authoritative ``EMPTY`` state edge lands before the slot's ``DISP``
    row catches up (``sevt-fix-verify4``: ``ST,Track,STOPPED_RECORDING,EMPTY`` at
    35506792us, ``DISP,0,EMPTY,0`` only at 35730735us), so a DISP-only check reads a
    stale ``RECORDING`` length and sends a clear long press that can never confirm.
    Accept the newer state edge; a DISP ``RECORDING`` row that really is the newest
    evidence still counts as live capture.
    """
    if loop_slot <= 0:
        return False
    # `_latest_track_state` already picks the newest of the ST and DISP evidence by
    # timestamp, so a fresh `EMPTY` edge wins over a DISP row that has not caught up.
    if _latest_track_state(lines, after_index=after_index) == "EMPTY":
        return True
    if _recording_currently_active(lines, after_index=after_index):
        return False
    return _track_cleared_for_record(lines, loop_slot=loop_slot, after_index=after_index)


def _await_stored_verification_drain(
    serial_collector: SerialCaptureCollector,
    *,
    after_index: int,
    timeout_s: float,
    abort: RunAbort,
) -> bool:
    """Bounded wait for the stored-MIDI (SEVT) verification drain to finish.

    The drain runs only while the track is idle and its first slice flattens the whole
    loop; the five phases then span idle slices, measuring ~10.2 s
    (`queue_accepted` -> `drain_complete` on `sevt-fix-verify1`) — longer than the
    default state-sync timeout. Reading the stored span before completion scores a
    partial dump, so wait for the drain's own terminal marker or the bound.
    """
    deadline = time.monotonic() + max(timeout_s, 0.0)
    while True:
        suffix = serial_collector.snapshot()[after_index:]
        if any("DIAG,stored_verify,drain_complete" in line for line in suffix):
            return True
        if any("DIAG,stored_verify,drain_reset_" in line for line in suffix):
            return True
        if abort.check() is not None or time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def _await_selected_slot_empty(
    serial_collector: SerialCaptureCollector,
    *,
    loop_slot: int,
    after_index: int,
    timeout_s: float,
    abort: RunAbort,
) -> bool:
    """Bounded wait for ``_selected_slot_provably_empty`` to hold."""
    deadline = time.monotonic() + max(timeout_s, 0.0)
    while True:
        if _selected_slot_provably_empty(
            serial_collector.snapshot(), loop_slot=loop_slot, after_index=after_index
        ):
            return True
        if abort.check() is not None or time.monotonic() >= deadline:
            return False
        time.sleep(0.02)


def _stop_empty_slot_select_recording_before_clear(
    out_port: mido.ports.BaseOutput,
    serial_collector: SerialCaptureCollector,
    args: Any,
    *,
    after_index: int,
    abort: RunAbort,
    watch_s: Optional[float] = None,
) -> bool:
    """Stop a select-before-clear RECORDING so clear does not wipe a live capture.

    Empty-slot arm can land after the first settle; watch briefly so a delayed
    RECORDING is stopped before the clear long-press.

    Returns True when a select-started RECORDING was observed and a stop press
    was sent.
    """
    if watch_s is None:
        # Empty-slot arm can land >1s after the Loops-row tap
        # ([`session_20260910_120733.log`] Recording started ~1.6s before clear abort).
        watch_s = max(2.5, 3.0 * max(args.phase_wait_ms, TRANSPORT_SHORT_DEBOUNCE_MS) / 1000.0)
    deadline = time.monotonic() + max(watch_s, 0.0)
    while time.monotonic() < deadline:
        if abort.check() is not None:
            return False
        if _empty_slot_select_started_recording(
            serial_collector.snapshot(), after_index=after_index
        ):
            break
        time.sleep(0.02)
    if not _empty_slot_select_started_recording(
        serial_collector.snapshot(), after_index=after_index
    ):
        return False
    print(
        "[info] Empty-slot select started RECORDING; "
        "short-press record to stop it before clear"
    )
    stop_baseline = len(serial_collector.snapshot())
    _send_short_press(
        out_port,
        note=RECORD_BUTTON_NOTE,
        channel_1based=CONTROL_CHANNEL_1BASED,
        press_ms=args.press_ms,
    )
    timeout_s = args.state_sync_timeout_ms / 1000.0
    left_recording = _wait_until_latest_state_not(
        serial_collector,
        states=("RECORDING", "STOPPED_RECORDING"),
        after_index=stop_baseline,
        timeout_s=timeout_s,
        abort=abort,
    )
    if not left_recording:
        print("[warn] Timed out waiting for select-started RECORDING to stop before clear")
    return True


def _select_loop_slot_before_record_arm(
    out_port: mido.ports.BaseOutput,
    in_port: Optional[mido.ports.BaseInput],
    serial_collector: Optional[Any],
    args: Any,
    *,
    loop_slot: int,
    abort: RunAbort,
) -> int:
    """Select ``loop_slot`` and prove it empty before a no-clear record arm.

    ``--no-clear-before-record`` authorises skipping the clear, not skipping the
    selection. The clear path selects the Loops row itself
    (:func:`_run_clear_before_record`), so without this step the arm acts on
    whatever slot was already selected — the 2026-09-25 target mismatch
    (configured track 8 slot 4, armed slot 1). Returns the serial baseline index
    taken before the select press, so the caller can prove the target slot from
    device-time evidence emitted after selection.

    Transport is stopped *before* the tap deliberately. Selecting while the
    transport runs starts an empty-slot capture immediately
    ([`session_20260909_112010`]); the later stop then leaves the track ARMED,
    the arm step sees ARMED as satisfied and skips its press, and the resumed
    transport produces a short take that never returns to PLAYING. With the
    transport stopped the tap only arms, and the empty proof plus the S1.6c.2a
    guard keep a stale DISP row from passing for a moved slot.
    """
    if loop_slot <= 0:
        return 0
    should_clear = bool(getattr(args, "clear_before_record", True))
    if not should_clear:
        _ensure_transport_stopped_before_record_arm(
            out_port,
            in_port,
            serial_collector,
            args,
            press_ms=args.press_ms,
            phase_wait_ms=args.phase_wait_ms,
            after_index=0,
        )
    baseline = len(serial_collector.snapshot()) if serial_collector is not None else 0
    print(f"[info] select loop slot {loop_slot} before no-clear record arm")
    _send_loop_slot_select_press(out_port, loop_slot=loop_slot, press_ms=args.press_ms)
    if serial_collector is None:
        time.sleep(max(args.phase_wait_ms, TRANSPORT_SHORT_DEBOUNCE_MS) / 1000.0)
        return baseline
    _stop_empty_slot_select_recording_before_clear(
        out_port,
        serial_collector,
        args,
        after_index=baseline,
        abort=abort,
    )
    settle_s = max(args.phase_wait_ms, TRANSPORT_SHORT_DEBOUNCE_MS) / 1000.0
    time.sleep(settle_s)
    # Slot identity is the oracle, not an EMPTY state: selecting a stopped slot arms
    # it (ARMED/EMPTY are both non-recording), and a DISP row for the target slot can
    # only be emitted once the device's display slot has actually moved. The caller's
    # `_require_observed_record_slot` re-checks this window and fails closed.
    return baseline


def _send_record_clear_long_press(out_port: mido.ports.BaseOutput, *, clear_press_ms: int) -> None:
    """Long-press Record/Overdub (note 36) to clear the selected loop slot."""
    _send_long_press(
        out_port,
        note=RECORD_BUTTON_NOTE,
        channel_1based=CONTROL_CHANNEL_1BASED,
        press_ms=clear_press_ms,
    )


def _stop_transport_before_clear(
    out_port: mido.ports.BaseOutput,
    in_port: mido.ports.BaseInput,
    serial_collector: Optional[Any],
    args: Any,
    *,
    press_ms: int,
    phase_wait_ms: int,
    after_index: int = 0,
) -> bool:
    """Stop global transport before clear (only when serial shows transport running).

    Returns True when a transport-stop press was sent (caller must restart before record).
    """
    lines = serial_collector.snapshot() if serial_collector is not None else []
    if serial_global_transport_running(lines, after_index=after_index):
        print("[info] transport stop before clear long press")
        _send_short_press(
            out_port,
            note=GLOBAL_TRANSPORT_NOTE,
            channel_1based=CONTROL_CHANNEL_1BASED,
            press_ms=press_ms,
        )
        time.sleep(phase_wait_ms / 1000.0)
        return True
    return False


def _prepare_deferred_save_before_clear(
    out_port: mido.ports.BaseOutput,
    in_port: mido.ports.BaseInput,
    serial_collector: Optional[Any],
    args: Any,
    *,
    press_ms: int,
    phase_wait_ms: int,
    after_index: int = 0,
    abort: RunAbort,
) -> bool:
    """Stop the transport before the clear long press.

    Fresh sequencer activity and explicit transport transitions both count as "still running".
    A pending deferred save is **reported**, not waited on: after boot the device is driveable
    immediately and the firmware owns the refusal (`Clear aborted: could not complete deferred
    save first` is read downstream as a clear abort). A transport that is still running after two
    stop attempts still blocks, because a clear cannot drain against an active sequencer.
    """
    del in_port
    if serial_collector is None:
        return True

    from hitl.deferred_save_idle import (
        deferred_save_active_in_suffix,
        deferred_save_active_in_tail,
        persistence_drain_stuck_in_suffix,
    )

    lines = serial_collector.snapshot()
    # A save commonly predates this fixture's capture baseline. Looking only
    # at `after_index` missed that pending writer, so the next Clear fell back
    # to the firmware's bounded synchronous drain and could abort. Keep a
    # recent state window as the wait anchor, while still preferring the
    # fixture suffix when it already contains save activity.
    recent_save_anchor = max(0, len(lines) - 256)
    save_active = (
        deferred_save_active_in_suffix(lines, after_index=after_index)
        or deferred_save_active_in_tail(lines, lookback=256)
    )
    save_wait_anchor = recent_save_anchor if save_active else len(lines)

    if persistence_drain_stuck_in_suffix(lines, after_index=recent_save_anchor):
        print(
            "[warn] persistence drain stuck — clear blocked"
        )
        return False

    # Is the transport running *now*? Answer it from the latest start/stop pair, not only from
    # `after_index`: this fixture starts the transport itself (the base preset passes
    # `--start-transport`) and can then take the clear baseline *after* that press, so an anchored
    # check sees no start and concludes "stopped" while the transport is in fact running. The clear's
    # blocking drain cannot advance while the transport is active, so the long press then fails in
    # firmware with `Clear aborted: could not complete deferred save first` and the whole run dies at
    # its precondition (`captures/sd-fix-persist4`, 2026-09-23). `_ensure_transport_stopped_before_record_arm`
    # already uses this whole-log-first shape for the same reason.
    #   The last term is the honest "transport running" evidence: the wide
    #   `_serial_sequencer_running` counts `#CAP,DFRAME` -- the display-frame monitor a stopped
    #   device emits every ~1.5 s -- so on a stopped device it made this press a *start*
    #   (`captures/live-current-root-entry-t8s4-04`).
    if (serial_global_transport_running(lines, after_index=0)
            or serial_global_transport_running(lines, after_index=after_index)
            or _serial_lines_show_running_transport(lines, after_index=after_index)):
        print("[info] transport stop before clear long press")
        # Window opens at the press; see `_transport_started_since`.
        post_stop_anchor = len(serial_collector.snapshot())
        _send_short_press(
            out_port,
            note=GLOBAL_TRANSPORT_NOTE,
            channel_1based=CONTROL_CHANNEL_1BASED,
            press_ms=press_ms,
        )
        time.sleep(max(phase_wait_ms, TRANSPORT_SHORT_DEBOUNCE_MS) / 1000.0)
        time.sleep(0.35)
        if _transport_started_since(serial_collector.snapshot(), after_index=post_stop_anchor):
            # Transport is a toggle, and the device may already be stopped by the time this
            # runs (an empty-slot select can start and stop a capture on its own). A blind
            # stop press then *starts* it, and blocking clear here aborts the whole fixture
            # before any note is streamed (`captures/successor-wrap-50`:
            # `transport still active after stop; clear blocked`). Press again, exactly as
            # `_ensure_transport_stopped_before_record_arm` already does, and only block if
            # the transport is genuinely still running after the retry.
            print("[info] transport still active after stop; pressing transport again")
            retry_stop_anchor = len(serial_collector.snapshot())
            _send_short_press(
                out_port,
                note=GLOBAL_TRANSPORT_NOTE,
                channel_1based=CONTROL_CHANNEL_1BASED,
                press_ms=press_ms,
            )
            time.sleep(max(phase_wait_ms, TRANSPORT_SHORT_DEBOUNCE_MS) / 1000.0)
            time.sleep(0.35)
            if _transport_started_since(
                serial_collector.snapshot(), after_index=retry_stop_anchor
            ):
                print("[warn] transport still active after stop; clear blocked")
                return False
        # Retain the pre-existing pending marker as well as activity/completion
        # emitted during the stop wait.
        save_wait_anchor = recent_save_anchor
    elif not save_active:
        return True
    else:
        save_wait_anchor = after_index

    if persistence_drain_stuck_in_suffix(
        serial_collector.snapshot(), after_index=save_wait_anchor
    ):
        # Reported, not waited on: the device is driven straight after boot and the firmware owns
        # the refusal (`Clear aborted: could not complete deferred save first` is detected as a
        # clear abort downstream). Blocking here only added latency.
        print("[warn] persistence drain reported stuck; clear proceeds anyway")

    # No wait for deferred-save idle. After boot the device is ready to be driven straight away:
    # clear, arm, record and overdub all work immediately, and the firmware owns the refusal if a
    # save must complete first (detected downstream as a clear abort). Waiting for the save-idle
    # receipt cost up to minutes, aborted setup when the boot restore was slow, and never made the
    # clear more likely to succeed.
    print("[info] clear proceeds without waiting for deferred-save idle")
    return True


def _sleep_until_monotonic(target_mono: float, abort: RunAbort) -> bool:
    while time.monotonic() < target_mono:
        if abort.check() is not None:
            return False
        remaining = target_mono - time.monotonic()
        time.sleep(min(max(remaining, 0.0), 0.005))
    return True

#: One 16th note at 24 PPQN: the grid a step-indexed record fixture is emitted on
#: (`TICKS_PER_16TH_STEP` = 48 ticks), expressed in clocks.
FIXTURE_STEP_CLOCKS: int = RECORD_GRID_STEP_CLOCKS


def _stream_pressed_the_record_stop(timing: Mapping[str, Any]) -> bool:
    """Did the streamer that just ran send the record-stop press itself?

    The streamers report this in their own `timing` evidence (`stop_press_sent_during_stream`), so
    the phase's caller reads the emitter's statement rather than assuming the old shape in which
    the press always came afterwards from wall time. That assumption is what made a stop land past
    its bar boundary: the in-stream press is the one now scheduled on the grid, and a second press
    after the stream would not be a stop at all (the track is already `PLAYING`).
    """
    return float(timing.get("stop_press_sent_during_stream", 0.0) or 0.0) > 0.0


def _record_phase_sent_its_own_stop(
    *,
    rec_timing: Mapping[str, Any],
    edit_fixture: bool,
    fixture_record_stop_sent: bool,
    occupy_record_stop_sent: bool,
) -> bool:
    """Did *this* record phase press its own stop, whichever stream shape ran?

    The composition is one decision per shape -- the edit fixture reports it as a return value, the
    occupy stream and the base grid stream in their `timing` evidence -- and it is kept here rather
    than inline so a reverted branch is a failing test rather than a silent second press on a track
    that is already `PLAYING` again (a second press is not a stop: `MidiButtonActions::
    handleToggleRecordForSlot` would queue a new record or stop playback).
    """
    return bool(
        (edit_fixture and fixture_record_stop_sent)
        or occupy_record_stop_sent
        or _stream_pressed_the_record_stop(rec_timing)
    )


def _run_end_transport_stop(
    out_port: mido.ports.BaseOutput,
    *,
    master: Optional[Any] = None,
    press_ms: int = 120,
) -> str:
    """End the whole run's transport, and say which gesture did it.

    The **final** stop of a run is not a phase stop, and the two are deliberately different gestures:

    * a phase stop (record, overdub) stays on the record button -- it is the gesture the device's own
      control surface owns, its take bounds are settled by the in-stream press, and the phase that
      follows waits on the control-surface receipts that press produces;
    * the run's final stop has nothing timing-critical after it, so when the host owns the clock it is
      delivered as a realtime **Stop**. One byte with no double-tap window and no toggle risk: the
      device applies it at once, and it leaves the stopped state the verification drain requires.
      The clock pump keeps running (`send_realtime_stop`): a transport stop is not a clock-source
      change, and the drain that follows is measured under the conditions the press-based end stop
      produced. Pump retirement stays where it already is -- the pre-arm stop and the loop teardown
      -- because this helper is not a teardown.

    The caller decides *when* the run is over: a multi-track run hands ``master`` only for its last
    leg, so an earlier leg's stop is a mid-run transport transition and keeps the button gesture.

    Returns ``"host_realtime_stop"`` or ``"transport_press"`` for the run's evidence. (The one
    other literal the run writes, ``"transport_press_after_replay"``, is set by the temporary
    post-save replay branch, which restarts the transport *after* this stop.)
    """
    if master is not None:
        master.send_realtime_stop()
        return "host_realtime_stop"
    _send_short_press(
        out_port,
        note=GLOBAL_TRANSPORT_NOTE,
        channel_1based=CONTROL_CHANNEL_1BASED,
        press_ms=press_ms,
    )
    return "transport_press"


def _fixture_first_note_intent_clocks(fixture: tuple[Any, ...], *, step_clocks: int) -> int:
    """The fixture's first emitted step as a *musical* clock position.

    `_emit_fixture_steps_for_clock` emits step ``s`` on the first clock where
    ``ceil(phase_clock / step_clocks) - 1 >= s``, i.e. at ``step_clocks * s + 1``. The musical
    placement is ``step_clocks * s``; the extra clock is the emitter's own ceiling-minus-one
    granularity and stays in the measured latency rather than being declared as intent.
    """
    steps = [int(getattr(note, "step", 0)) for note in fixture]
    return max(min(steps), 0) * step_clocks if steps else 0


def _phase_reached_its_stop(
    clocks_run: int, *, target_bars: int, advance_clocks: int
) -> bool:
    """Did the phase run far enough to have pressed its own record stop?

    The trigger the streamers use: ``target_clocks`` when the advance is negative (the strict mode's
    boundary press), ``target_clocks - advance`` when it is positive, and a phase that broke out
    earlier -- clock dropout, tempo guard -- pressed nothing at all.
    """
    target_clocks = target_bars * MIDI_CLOCKS_PER_BAR
    trigger = target_clocks if advance_clocks <= 0 else max(1, target_clocks - advance_clocks)
    return clocks_run >= trigger


def _host_grid_record_stop_advance_clocks(
    *,
    requested: int,
    bpm: float,
    press_ms: int,
    record_bars: int,
) -> tuple[int, Optional[str]]:
    """The clocks before the record boundary at which the host-grid stop press is emitted.

    Returns ``(advance_clocks, refusal)``; ``refusal`` is a named reason (the run's own
    `abort_reason`) when no press can land the stop's effect on the requested boundary.

    * ``requested <= 0`` (the flag's default) -- the lead is the record button's own latency,
      converted at this tempo by `record_stop_press_advance_clocks`.
    * a positive ``requested`` below that lead is **raised** to it: the flag exists to end the stream
      early enough for the short press to be processed on the boundary, so a value inside the
      button's own latency cannot serve it, and obeying it silently is what re-creates the
      one-bar-long take this path removes (the caller prints the raise).
    * a lead that does not fit inside the phase at all is refused by name: at the top tempos a
      one-bar phase is shorter than the button's latency, and streaming a take whose length cannot
      land is worse than not streaming one.
    """
    minimum = _record_stop_press_advance_clocks(bpm=bpm, press_ms=press_ms)
    if record_bars <= 0:
        return minimum, "a host-grid record phase needs --record-bars"
    advance = minimum if requested <= 0 else max(requested, minimum)
    target_clocks = record_bars * MIDI_CLOCKS_PER_BAR
    if advance >= target_clocks:
        return advance, (
            f"the record stop press lead ({advance} clocks, at least the record button's own "
            f"latency at {bpm:.1f} BPM) does not fit inside a {record_bars}-bar phase "
            f"({target_clocks} clocks); refusing to stream a take whose length cannot land"
        )
    return advance, None


def _stream_fixture_record_wall_scheduled(
    out_port: mido.ports.BaseOutput,
    *,
    fixture: tuple[Any, ...],
    target_bars: int,
    midi_channel_1based: int,
    record_start_mono: float,
    bpm: float,
    stop_press_advance_clocks: int = 0,
    press_ms: int = 120,
    abort: RunAbort,
) -> tuple[int, int, bool, int]:
    """Emit fixture notes on absolute wall-time grid from transport record start.

    Returns ``(note_on_count, clocks, record_stop_sent, first_note_intent_clocks)``. Record stop
    is scheduled at ``target_bars`` minus button debounce lead so the device stops at 2 bars, not
    after. The declared intent is the fixture's own first musical step, so this wall-time shape
    and the clock-paced shapes describe the same placement for the same fixture.
    """
    from hitl.control_constants import TICKS_PER_16TH_STEP, TICKS_PER_BAR
    from hitl.serial_tick_anchor import (
        TICKS_PER_CLOCK,
        record_button_lead_seconds,
        ticks_per_second_from_bpm,
    )

    ch = midi_channel_1based - 1
    tps = ticks_per_second_from_bpm(bpm)
    if tps <= 0:
        return 0, 0, False, 0

    fixture_by_step: dict[int, list[Any]] = {}
    for note in fixture:
        fixture_by_step.setdefault(note.step, []).append(note)
    for step_notes in fixture_by_step.values():
        step_notes.sort(key=lambda n: n.pitch)

    end_tick = target_bars * TICKS_PER_BAR
    if stop_press_advance_clocks > 0:
        end_tick = max(TICKS_PER_CLOCK, end_tick - stop_press_advance_clocks * TICKS_PER_CLOCK)
    stop_lead_s = record_button_lead_seconds(press_ms=press_ms)
    stop_mono = record_start_mono + end_tick / tps - stop_lead_s

    print(
        "[info] Fixture record via transport wall-time schedule "
        f"({bpm:.1f} BPM, stop_at={end_tick} ticks lead={stop_lead_s:.3f}s)."
    )

    note_on_count = 0
    stop_sent = False
    pending_offs: list[tuple[float, int]] = []

    def _emit_due_offs(now_mono: float) -> None:
        nonlocal pending_offs
        still: list[tuple[float, int]] = []
        for off_mono, pitch in pending_offs:
            if now_mono >= off_mono:
                out_port.send(mido.Message("note_off", channel=ch, note=pitch, velocity=0))
            else:
                still.append((off_mono, pitch))
        pending_offs = still

    def _maybe_send_record_stop(now_mono: float) -> None:
        nonlocal stop_sent
        if stop_sent or now_mono < stop_mono:
            return
        _send_short_press(
            out_port,
            note=RECORD_BUTTON_NOTE,
            channel_1based=CONTROL_CHANNEL_1BASED,
            press_ms=press_ms,
        )
        stop_sent = True

    for step in sorted(fixture_by_step):
        step_tick = step * TICKS_PER_16TH_STEP
        target_mono = record_start_mono + step_tick / tps
        if not _sleep_until_monotonic(target_mono, abort):
            break
        now_mono = time.monotonic()
        _emit_due_offs(now_mono)
        for entry in fixture_by_step[step]:
            out_port.send(mido.Message("note_on", channel=ch, note=entry.pitch, velocity=98))
            note_on_count += 1
            gate_ticks = entry.gate_steps * TICKS_PER_16TH_STEP
            pending_offs.append((target_mono + gate_ticks / tps, entry.pitch))
        _maybe_send_record_stop(now_mono)

    if not stop_sent:
        if _sleep_until_monotonic(stop_mono, abort):
            _maybe_send_record_stop(time.monotonic())

    _emit_due_offs(time.monotonic())

    elapsed_s = max(0.0, time.monotonic() - record_start_mono)
    clocks = int(elapsed_s * (bpm / 60.0) * 24.0)
    return (
        note_on_count,
        clocks,
        stop_sent,
        _fixture_first_note_intent_clocks(fixture, step_clocks=FIXTURE_STEP_CLOCKS),
    )


def _stream_fixture_record_serial_anchored(
    out_port: mido.ports.BaseOutput,
    serial_collector: Any,
    *,
    fixture: tuple[Any, ...],
    target_bars: int,
    midi_channel_1based: int,
    reca_start_tick: int,
    bpm: float,
    step_clocks: int = 6,
    stop_press_advance_clocks: int = 0,
    press_ms: int = 120,
    abort: RunAbort,
) -> tuple[int, int, int]:
    """Emit fixture notes paced to Teensy transport via #CAP,BAR tick extrapolation.

    Returns ``(note_on_count, clocks, first_note_intent_clocks)``: the phase's last clock index and
    the fixture's own first musical step, which is what a verifier subtracts from the measured
    first-note offset.
    """
    from host_midi_automation_edit_baseline import _emit_fixture_steps_for_clock

    from hitl.control_constants import TICKS_PER_BAR
    from hitl.serial_tick_anchor import TICKS_PER_CLOCK, TransportTickAnchor

    ch = midi_channel_1based - 1
    fixture_by_step: dict[int, list[Any]] = {}
    for note in fixture:
        fixture_by_step.setdefault(note.step, []).append(note)
    for step_notes in fixture_by_step.values():
        step_notes.sort(key=lambda n: n.pitch)

    target_clocks = target_bars * MIDI_CLOCKS_PER_BAR
    end_transport_tick = reca_start_tick + target_bars * TICKS_PER_BAR
    stop_trigger_clock: Optional[int] = None
    # A zero advance means the stop belongs exactly at the requested device-tick boundary;
    # it must still be emitted in-stream. Leaving this unset makes the outer caller press later
    # from wall time, which can add a bar when the device started recording late.
    stop_trigger_clock = max(1, target_clocks - max(0, stop_press_advance_clocks))

    anchor = TransportTickAnchor.from_collector(
        serial_collector,
        bpm,
        fallback_tick=reca_start_tick,
    )
    phase_clock = 0
    note_on_count = 0
    held: list[tuple[int, int]] = []
    next_emit_step = 0
    immediate_emitted = False
    stop_sent = False

    print(
        "[info] Fixture record via serial transport tick anchor "
        f"(RECA start={reca_start_tick}, {bpm:.1f} BPM)."
    )

    while anchor.estimated_tick() < end_transport_tick:
        if abort.check() is not None:
            break
        anchor.refresh(serial_collector)
        est_tick = anchor.estimated_tick()
        transport_offset = max(0, est_tick - reca_start_tick)
        target_phase_clock = min(target_clocks, transport_offset // TICKS_PER_CLOCK)
        if phase_clock < target_phase_clock:
            phase_clock += 1
            if not immediate_emitted:
                step_notes, next_emit_step, held = _emit_fixture_steps_for_clock(
                    phase_clock=phase_clock,
                    step_clocks=step_clocks,
                    target_bars=target_bars,
                    fixture_by_step=fixture_by_step,
                    next_emit_step=0,
                    out_port=out_port,
                    ch=ch,
                    held=held,
                )
                note_on_count += step_notes
                immediate_emitted = True
            else:
                added, next_emit_step, held = _emit_fixture_steps_for_clock(
                    phase_clock=phase_clock,
                    step_clocks=step_clocks,
                    target_bars=target_bars,
                    fixture_by_step=fixture_by_step,
                    next_emit_step=next_emit_step,
                    out_port=out_port,
                    ch=ch,
                    held=held,
                )
                note_on_count += added

            if (
                stop_trigger_clock is not None
                and not stop_sent
                and phase_clock >= stop_trigger_clock
            ):
                _send_short_press(
                    out_port,
                    note=RECORD_BUTTON_NOTE,
                    channel_1based=CONTROL_CHANNEL_1BASED,
                    press_ms=press_ms,
                )
                stop_sent = True

        time.sleep(0.002)

    for note, _off_at in held:
        out_port.send(mido.Message("note_off", channel=ch, note=note, velocity=0))

    return (
        note_on_count,
        phase_clock,
        _fixture_first_note_intent_clocks(fixture, step_clocks=step_clocks),
    )




def _latest_device_bar_index(lines: list[str]) -> Optional[int]:
    """Newest device ``BAR,<tick>,<index>`` index in the given lines, or None.

    The device's own bar counter is the authority for how much musical time a phase has
    covered; the host's clock-message count and seconds-per-bar estimate both over-ran on
    device (11-34 bars for an 8-bar request).
    """
    latest: Optional[int] = None
    for line in lines:
        if ",BAR," not in line:
            continue
        # Lines may carry a human `[ts] ` prefix before `#CAP,`; normalize first, or the
        # probe silently finds nothing and the stream falls back to its duration.
        cap_index = line.find("#CAP,")
        if cap_index < 0:
            continue
        parts = line[cap_index:].split(",")
        if len(parts) < 5:
            continue
        try:
            latest = int(parts[4])
        except ValueError:
            continue
    return latest



def _device_bar_index_at_record_start(
    lines: list[str], *, after_index: int = 0
) -> Optional[int]:
    """Device bar index at this phase's RECORDING entry, or None.

    The device begins counting at the record boundary, which is earlier than the host's
    first streamed note: a baseline read just before streaming made an 8-bar request
    record 10 bars. Anchor on the device's own RECORDING state row instead.
    """
    record_start_index: Optional[int] = None
    for index in range(max(after_index, 0), len(lines)):
        line = lines[index]
        if ",ST,Track," in line and line.rstrip().endswith(",RECORDING"):
            record_start_index = index
            continue
        if record_start_index is not None and ",BAR," in line:
            return _latest_device_bar_index([line])
    return None


def _device_bar_probe(serial_collector: Any, log_path: Optional[Any] = None):
    """Returns the newest device bar index from the raw session log, else the collector.

    The in-process collector's ring drops or tiers out `BAR` rows while the note stream is
    flowing (``record_device_bar_latest = -1`` on device even though the row exists in the
    session log), and without them the device-bar end condition never fires. The session log
    file is written from the raw stream, so read new lines from it when it is available.
    """

    state = {"cursor": 0, "lines": 0}

    def _from_log() -> Optional[int]:
        try:
            with open(log_path, "r", encoding="utf-8", errors="replace") as handle:
                lines = handle.readlines()
        except (OSError, TypeError):
            return None
        if len(lines) < state["lines"]:
            state["lines"] = 0  # truncated/replaced
        fresh = lines[state["lines"] :]
        state["lines"] = len(lines)
        return _latest_device_bar_index(fresh)

    def _from_collector() -> Optional[int]:
        try:
            lines = serial_collector.snapshot()
        except Exception:
            return None
        cursor = state["cursor"]
        if len(lines) < cursor:
            cursor = 0  # ring wrapped
        latest = _latest_device_bar_index(lines[cursor:])
        state["cursor"] = len(lines)
        return latest

    def _probe() -> Optional[int]:
        if log_path is not None:
            value = _from_log()
            if value is not None:
                return value
        if serial_collector is None:
            return None
        return _from_collector()

    return _probe


def _stream_fixture_record_bars(
    out_port: mido.ports.BaseOutput,
    in_port: mido.ports.BaseInput,
    serial_collector: Optional[Any],
    args: Any,
    *,
    fixture: tuple[Any, ...],
    target_bars: int,
    midi_channel_1based: int,
    abort: RunAbort,
    recording_confirmed_at: Optional[float] = None,
    record_schedule_start_mono: Optional[float] = None,
    skip_clock_preamble: bool = False,
    clock: Optional[Any] = None,
    master: Optional[Any] = None,
) -> tuple[int, int, bool, bool, int]:
    """Bar-synced edit fixture record (shared by base+edit_record_fixture and edit_full).

    Returns ``(note_on_count, clocks, stream_ok, record_stop_sent, first_note_intent_clocks)``,
    where the intent is whatever the stream shape that actually ran declares.

    ``clock``/``master`` are the run's clock source (device grid / host drive). When one is given
    it *is* the readiness proof and the pacing source: the inbound-clock probe below can only race
    a transport that has just started (that race is the whole reason the preamble exists), and the
    wall-clock-scheduled path is skipped because it is exactly the ~300 ms late first note the
    clock-paced phase replaces.
    """
    using_serial_proxy = False
    wall_clock_tempo: Optional[float] = None
    if clock is not None or master is not None:
        # A clock source was handed in and already validated by the caller (it is built from the
        # run's own ports): do not probe the inbound clock again, and do not latch the serial proxy.
        using_serial_proxy = False
        wall_clock_tempo = (
            float(getattr(args, "tempo_bpm", 120.0) or 120.0) if master is not None else None
        )
        clock_ok = True
    elif skip_clock_preamble and serial_collector is not None:
        using_serial_proxy = _use_serial_transport_proxy(
            args,
            serial_collector,
            after_index=_collector_session_start_index(serial_collector),
        )
        if using_serial_proxy:
            wall_clock_tempo = _resolve_wall_tempo_for_proxy(
                serial_collector, args, using_serial_proxy=True
            )
            clock_ok = True
        else:
            clock_ok = _clock_seen_within(in_port, 0.5)
    else:
        clock_ok, using_serial_proxy = _ensure_midi_clock_or_serial_proxy(
            in_port,
            out_port,
            serial_collector,
            args,
            min_clocks=24,
            timeout_s=2.0,
            abort=abort,
        )
        if clock_ok:
            wall_clock_tempo = _resolve_wall_tempo_for_proxy(
                serial_collector, args, using_serial_proxy=using_serial_proxy
            )
    require_midi_clock = bool(getattr(args, "require_midi_clock", False)) or os.environ.get(
        "HITL_REQUIRE_MIDI_CLOCK", ""
    ) == "1"
    if require_midi_clock and using_serial_proxy:
        print(
            "[error] strict MIDI-clock mode refused serial/wall-clock fallback; "
            "connect a MIDI-clock feedback path from the device"
        )
        return 0, 0, False, False, 0
    if not clock_ok:
        print("[error] MIDI clock / serial transport proxy missing before fixture record.")
        return 0, 0, False, False, 0

    proxy_bpm = wall_clock_tempo or float(getattr(args, "tempo_bpm", 120.0) or 120.0)
    # `wall_clock_tempo` is passed to the streamer even when a device clock was seen, and
    # that is deliberate after a failed experiment (2026-09-17): preferring the clock
    # (`wall_clock_tempo_bpm=None`) makes the streamer wait on `in_port` clock messages, and
    # when those do not flow for the whole stream it runs to `max_seconds_guard` - an 8-bar
    # request recorded 20 bars (`BAR,15360,20`, captures/pacing-fix-01), worse than the
    # ~10-12 bars the wall-clock path produces. `clock_ok` (24 preamble clocks) does not
    # prove the clock will pace the stream. The real fix is to end the stream on the device's
    # own serial `BAR` bar index; until then the strict length check stays as a warning only
    # under the serial proxy and as an issue when a device clock was seen.
    # Record the timing source for the verifier: a wall-clock proxy cannot predict the
    # device's own bar grid, so a requested bar count is not an authoritative length
    # expectation in that mode.
    setattr(args, "transport_timing_source",
            "wall_clock_proxy" if using_serial_proxy
            else ("host_clock" if master is not None else "device_clock"))
    if using_serial_proxy:
        print(
            "[info] Bar sync via wall-clock tempo proxy "
            f"({proxy_bpm:.1f} BPM) — Teensy clock not on USB MIDI in; "
            "recorded length is reported, not enforced."
        )

    # S4f.22 recipe fix: prefer the device's **own** record-start receipt over the modelled
    # transport-start wall clock. `record_schedule_start_mono` is
    # `transport_press_sent + modelled debounce`, so a transport that actually begins capturing
    # seconds later puts the whole fixture note stream and the stop press *ahead* of the take.
    # Measured on device (`captures/s4f22-base-device-03`): `Recording started @ tick 0` and the
    # stop press 0.5 s later -- a one-bar take instead of the requested two. The receipt path
    # anchors on the firmware's own `RECA` tick, the same evidence every assertion in this file is
    # read against; the modelled path stays as the fallback for a run with no serial capture.
    # The record phase's stop lead and its take-origin grid: the edit-fixture seed used to take
    # neither, so the record stop came from the caller *after* the stream plus the post-stream
    # settle and the device's own press latency
    # (`captures/i3b-seeded-edit-t8s4-11`: press emitted ~2.12 s into the take, processed at tick
    # 2436 -- `RECS,stop,3,132,0,2436,2304,0` -- i.e. three bars for a two-bar request), and the
    # phase origin was "now" rather than the take origin (its fixture landed at ticks 378-1721).
    # Both are the mechanisms the host-grid record phase already uses:
    # `_host_grid_record_stop_advance_clocks` for the press lead, and `grid_origin_pulse` / the
    # reader's own grid for the origin.
    if require_midi_clock:
        # Strict MIDI-clock mode keeps the boundary press it has always used.
        stop_lead_clocks: int = -1
    else:
        if master is not None:
            phase_tempo = float(getattr(args, "tempo_bpm", 120.0) or 120.0)
        else:
            learned_tempo = clock.bpm() if clock is not None else None
            phase_tempo = float(learned_tempo or proxy_bpm or 120.0)
        stop_lead_clocks, _advance_refusal = _host_grid_record_stop_advance_clocks(
            requested=int(getattr(args, "stop_press_advance_clocks", 0) or 0),
            bpm=phase_tempo,
            press_ms=int(getattr(args, "press_ms", 120) or 120),
            record_bars=target_bars,
        )
        if _advance_refusal is not None:
            # The button's own latency does not fit inside this phase, so there is no lead to take.
            # Fall back to the in-stream boundary press the strict mode uses rather than refusing a
            # phase that used to stream: the take's *length* is judged by the record-seed gate,
            # which is where a length verdict belongs.
            print(f"[warn] {_advance_refusal}; pressing the record stop on the boundary instead")
            stop_lead_clocks = -1
        else:
            print(
                f"[info] fixture record stop pressed {stop_lead_clocks} clocks before the "
                f"{target_bars}-bar boundary ({phase_tempo:.1f} BPM phase tempo)."
            )
    grid_origin_index: Optional[int] = None
    from hitl.legacy_edit_baseline import _master_pump_running

    if _master_pump_running(master):
        # The pulse the realtime `Start` made device tick 0.
        grid_origin_index = master.grid_origin_pulse()
    elif clock is not None and record_schedule_start_mono is not None:
        # Device clock: the reader's grid position at the take origin. `record_schedule_start_mono`
        # is the transport *press* instant, and a control-surface press is processed
        # `record_button_lead_seconds` later -- the same model the stop lead is stated in, and the
        # interval `captures/i3b-seeded-edit-t8s4-11` pins (press 23.543 s, take origin 23.963 s,
        # `RECS,stop,...,2436` from the stop at 26.504 s).
        _period = clock.period()
        if _period:
            _take_origin_mono = record_schedule_start_mono + record_button_lead_seconds(
                press_ms=int(getattr(args, "press_ms", 120) or 120)
            )
            _elapsed = max(0.0, time.monotonic() - _take_origin_mono)
            grid_origin_index = int(round(clock.index_now() - _elapsed / _period))

    if using_serial_proxy and serial_collector is not None:
        from hitl.serial_tick_anchor import parse_record_start_tick

        reca_start = None
        receipt_deadline = time.monotonic() + max(8.0, float(getattr(args, "state_sync_timeout_ms", 8000)) / 1000.0)
        while reca_start is None and time.monotonic() < receipt_deadline:
            reca_start = parse_record_start_tick(serial_collector.snapshot())
            if reca_start is None:
                time.sleep(0.02)
        if reca_start is not None:
            rec_notes, rec_clocks, rec_intent = _stream_fixture_record_serial_anchored(
                out_port,
                serial_collector,
                fixture=fixture,
                target_bars=target_bars,
                midi_channel_1based=midi_channel_1based,
                reca_start_tick=reca_start,
                bpm=proxy_bpm,
                stop_press_advance_clocks=stop_lead_clocks,
                press_ms=args.press_ms,
                abort=abort,
            )
            return rec_notes, rec_clocks, True, _phase_reached_its_stop(
                rec_clocks, target_bars=target_bars, advance_clocks=stop_lead_clocks
            ), rec_intent

    if (
        clock is None
        and master is None
        and record_schedule_start_mono is not None
        and not require_midi_clock
    ):
        rec_notes, rec_clocks, stop_sent, rec_intent = _stream_fixture_record_wall_scheduled(
            out_port,
            fixture=fixture,
            target_bars=target_bars,
            midi_channel_1based=midi_channel_1based,
            record_start_mono=record_schedule_start_mono,
            bpm=proxy_bpm,
            stop_press_advance_clocks=int(getattr(args, "stop_press_advance_clocks", 0) or 0),
            press_ms=args.press_ms,
            abort=abort,
        )
        return rec_notes, rec_clocks, True, stop_sent, rec_intent

    from host_midi_automation_edit_baseline import _stream_fixture_record

    rec_notes, rec_clocks = _stream_fixture_record(
        out_port,
        in_port,
        fixture=fixture,
        target_bars=target_bars,
        midi_channel_1based=midi_channel_1based,
        stop_press_advance_clocks=stop_lead_clocks,
        press_ms=args.press_ms,
        abort=abort,
        wall_clock_tempo_bpm=None if require_midi_clock else wall_clock_tempo,
        emit_immediate_first_step=True,
        stream_start_monotonic=recording_confirmed_at,
        clock=clock,
        master=master,
        grid_origin_index=grid_origin_index,
    )
    return (
        rec_notes,
        rec_clocks,
        True,
        # Owned only when the phase actually reached its trigger: a phase that broke out early
        # (clock dropout, guard) pressed nothing, and the caller must still stop the take.
        (clock is not None or master is not None)
        and _phase_reached_its_stop(
            rec_clocks, target_bars=target_bars, advance_clocks=stop_lead_clocks
        ),
        _fixture_first_note_intent_clocks(fixture, step_clocks=FIXTURE_STEP_CLOCKS),
    )


def _transport_running_before_record_arm(
    lines: list[str], *, after_index: int = 0
) -> bool:
    """True only when serial evidence shows transport/capture already running.

    Do **not** infer "must stop" from host MIDI clock or serial-proxy mode alone.
    [`session_20260910_121508.log`] after clear (STOPPED) the old
    ``start_transport`` + proxy branch toggled play on; arm then saw PLAYING and
    failed before ARMED→play→RECORDING.

    Clear can leave the track STOPPED while the sequencer still runs without a
    fresh ``Transport started`` line ([`session_20260910_123738.log`]): Record
    then jumps STOPPED→RECORDING and skips ARMED.

    Live rows that only a running transport emits (a device `BAR` row, and `BPM` where the
    session-capture BPM sink is enabled) are handled in
    ``_ensure_transport_stopped_before_record_arm`` via ``_serial_lines_show_running_transport``
    so stale rows do not toggle a stopped transport back on. A ``#CAP,DFRAME`` display frame is
    not such a row: the device emits one every ~1.5 s whether or not the transport runs.
    """
    if serial_global_transport_running(lines, after_index=0):
        return True
    if after_index > 0 and serial_global_transport_running(lines, after_index=after_index):
        return True
    latest = _latest_track_state(lines, after_index=after_index) if lines else None
    if latest in ("PLAYING", "OVERDUBBING", "RECORDING", "STOPPED_RECORDING"):
        return True
    # "Did a take reach PLAYING after the last stop?" -- answered in **device time**, because the
    # `ST,Track,…PLAYING` row goes through the evidence ring while `Transport stopped` is a directly
    # printed logger line: comparing their line positions lets a record the ring drained late decide
    # the answer (`captures/s4f22-step11-h2`). Fall back to positions only when either side has no
    # clock, which is what the synthetic fixtures do.
    last_to_playing_us: Optional[int] = None
    last_transport_stopped_us: Optional[int] = None
    last_to_playing = -1
    last_transport_stopped = -1
    for index, line in enumerate(lines):
        if "Transport stopped" in line:
            last_transport_stopped = index
            stopped_us = human_line_device_us(line)
            if stopped_us is not None:
                last_transport_stopped_us = stopped_us
        if "#CAP," not in line or ",ST,Track," not in line:
            continue
        parts = line.split(",")
        # #CAP,ts,ST,Track,FROM,TO
        if len(parts) < 6 or parts[2] != "ST" or parts[3] != "Track":
            continue
        if parts[5].strip() == "PLAYING":
            last_to_playing = index
            playing_us = device_stamp_us(line)
            if playing_us is not None:
                last_to_playing_us = playing_us
    if last_to_playing_us is not None and last_transport_stopped_us is not None:
        return last_to_playing_us > last_transport_stopped_us
    return last_to_playing > last_transport_stopped

#: Track states that only a running transport produces. The companion of our own playback
#: states in `_transport_running_before_record_arm`; `STOPPED_RECORDING` is deliberately absent
#: here because it is the *outcome* of the stop this window is testing for.
_RUNNING_TRACK_STATES = ("PLAYING", "OVERDUBBING", "RECORDING")


def _transport_started_since(lines: list[str], *, after_index: int) -> bool:
    """True when the window shows the transport (re)starting after ``after_index``.

    The wrong direction of a transport **toggle** press is a *start*, so a re-check that asks
    \"did the press do what this call did not want?\" must look for a start edge:
    `serial_global_transport_running` over the window names exactly that (a `Transport started`
    with no later `Transport stopped`), and a track-state row in the window is the same edge when
    the human line did not land. A display frame is not: on `captures/live-current-root-entry-t8s4-04`
    the old wide liveness predicate counted a `#CAP,DFRAME` row arriving 0.35 s after a *correct*
    stop and pressed the toggle again, restarting the transport.

    The window must open **at the press**, not after the settle: the firmware acts on a control
    press at `press_ms` + its own 300 ms debounce (~0.42 s at `press_ms` 120), so a baseline taken
    after `max(phase_wait_ms, 300) ms` opens the window after the device has already answered and
    the mis-press can no longer be seen.
    """
    if serial_global_transport_running(lines, after_index=max(after_index, 0)):
        return True
    return _latest_track_state(lines, after_index=after_index) in _RUNNING_TRACK_STATES



def _ensure_transport_stopped_before_record_arm(
    out_port: mido.ports.BaseOutput,
    in_port: mido.ports.BaseInput,
    serial_collector: Optional[Any],
    args: Any,
    *,
    press_ms: int,
    phase_wait_ms: int,
    after_index: int = 0,
    master: Optional[Any] = None,
) -> bool:
    """Stop transport when evidence shows it running (ARMED→play→RECORDING).

    The stop is the **host's** realtime ``Stop`` when a clock master is driving
    (``--clock-source host``), unconditionally: the host owns that transport, so there is no serial
    evidence to consult -- the device emits none of the master-side ``BPM``/``BAR`` activity rows
    while it is slaved, and the arm must land with the transport **stopped**. Skipping the stop
    because no evidence showed a running transport is what made the arm press land on a running
    sequencer: the device then jumps ``STOPPED -> RECORDING`` (skipping ARMED), the phase streams
    into a take whose bounds are already set, and a second take follows
    (`captures/session_20260930_141936.log`: two ``RECA`` rows 7.4 s apart, the first stopping as
    ``stopToStopped`` at 2304 raw ticks against the requested 1536). A control-surface transport
    press is not the alternative: it would only toggle the device's own sequencer flag while the
    host kept driving.
    """
    del in_port, args  # kept for call-site compatibility; clock/proxy must not toggle play
    if master is not None:
        print("[info] host clock source: realtime Stop before record arm")
        master.stop()
        time.sleep(max(phase_wait_ms, 1) / 1000.0)
        return True
    lines = serial_collector.snapshot() if serial_collector is not None else []
    # The press below is a **toggle**, so it must rest on transport evidence. The wider
    # `_serial_sequencer_running` answers "is the serial link still alive" and counts
    # `#CAP,DFRAME`, the periodic display-frame monitor a stopped device keeps emitting; read as
    # "running" it pressed the toggle onto a stopped device, *starting* the transport, and the
    # following `_restart_transport_after_clear` press stopped it again
    # (`captures/live-current-root-entry-t8s4-04`: a 768-tick, one-note take where the two-bar,
    # eight-note `EDIT_RECORD_FIXTURE` seed was owed).
    transport_live = bool(
        serial_collector is not None
        and _serial_lines_show_running_transport(lines, after_index=after_index)
    )
    if not (
        _transport_running_before_record_arm(lines, after_index=after_index)
        or transport_live
    ):
        return False
    print("[info] transport stop before record arm (control-surface flow)")
    # The re-check window opens **at the press**: the firmware answers a control press at
    # `press_ms` + its 300 ms debounce (~0.42 s at `press_ms` 120), so a baseline taken after
    # `settle_s` would open the window after the device had answered, and this re-check could
    # never see the very mis-press it exists to correct.
    press_baseline = len(serial_collector.snapshot()) if serial_collector is not None else None
    settle_s = max(phase_wait_ms, TRANSPORT_SHORT_DEBOUNCE_MS) / 1000.0
    _send_short_press(
        out_port,
        note=GLOBAL_TRANSPORT_NOTE,
        channel_1based=CONTROL_CHANNEL_1BASED,
        press_ms=press_ms,
    )
    time.sleep(settle_s)
    if serial_collector is not None and press_baseline is not None:
        time.sleep(0.35)
        if _transport_started_since(serial_collector.snapshot(), after_index=press_baseline):
            print(
                "[info] transport still active after stop press; "
                "pressing transport again"
            )
            _send_short_press(
                out_port,
                note=GLOBAL_TRANSPORT_NOTE,
                channel_1based=CONTROL_CHANNEL_1BASED,
                press_ms=press_ms,
            )
            time.sleep(settle_s)
    return True


def _stop_live_capture_if_active_before_arm(
    out_port: mido.ports.BaseOutput,
    serial_collector: Optional[Any],
    args: Any,
    *,
    after_index: int,
    abort: RunAbort,
) -> None:
    """Stop leftover RECORDING so arm can land on ARMED, not extend a live take."""
    if serial_collector is None:
        return
    if not _recording_currently_active(
        serial_collector.snapshot(), after_index=after_index
    ):
        return
    print("[info] Live RECORDING before record arm; short-press record to stop it")
    stop_baseline = len(serial_collector.snapshot())
    _send_short_press(
        out_port,
        note=RECORD_BUTTON_NOTE,
        channel_1based=CONTROL_CHANNEL_1BASED,
        press_ms=args.press_ms,
    )
    _wait_until_latest_state_not(
        serial_collector,
        states=("RECORDING", "STOPPED_RECORDING"),
        after_index=stop_baseline,
        timeout_s=args.state_sync_timeout_ms / 1000.0,
        abort=abort,
    )


def _confirm_recording_after_transport_start(
    serial_collector: Any,
    *,
    transport_baseline_len: int,
    timeout_s: float,
    abort: RunAbort,
) -> bool:
    """Confirm RECORDING using lines captured before transport-start was sent."""
    from hitl.capture_transitions import _serial_has_recording_active, _wait_for_recording_active

    lines = serial_collector.snapshot()
    if _serial_has_recording_active(lines, after_index=transport_baseline_len):
        return True
    return _wait_for_recording_active(
        serial_collector,
        baseline_len=transport_baseline_len,
        timeout_s=timeout_s,
        abort=abort,
    )


def _latest_observed_record_slot(lines: list[str], after_index: int) -> Optional[int]:
    """Latest device-selected slot (1-based) from its device-time DISP rows."""
    latest = None
    for line in lines[after_index:]:
        parts = line.strip().split(",")
        if len(parts) < 5 or parts[0] != "#CAP" or parts[2] != "DISP":
            continue
        try:
            observed = (int(parts[1]), int(parts[3]))
        except ValueError:
            continue
        if latest is None or observed[0] >= latest[0]:
            latest = observed
    return None if latest is None else latest[1] + 1


def _require_observed_record_slot(lines: list[str], loop_slot: int, after_index: int) -> None:
    """No-clear arm acts on the selected slot; configuration is not selection."""
    observed = _latest_observed_record_slot(lines, after_index)
    if observed != loop_slot:
        actual = "unobserved" if observed is None else str(observed)
        raise RuntimeError(
            f"No-clear record target not verified: requested slot {loop_slot}, "
            f"latest observed slot {actual}. No record arm or notes sent."
        )


def _await_observed_record_slot(
    serial_collector: Any,
    *,
    loop_slot: int,
    after_index: int,
    timeout_s: float,
    abort: RunAbort,
) -> None:
    """Bounded wait for the target slot's DISP row, then fail closed.

    The stopped display emits on change, so a fresh DISP row for the selected slot
    is not guaranteed in the same poll as the tap. Wait for it rather than treating
    a quiet display as a mismatch — an unobserved slot still refuses.
    """
    deadline = time.monotonic() + max(timeout_s, 0.0)
    while True:
        if _latest_observed_record_slot(serial_collector.snapshot(), after_index) == loop_slot:
            return
        if abort.check() is not None or time.monotonic() >= deadline:
            break
        time.sleep(0.02)
    _require_observed_record_slot(serial_collector.snapshot(), loop_slot, after_index)


def _run_record_arm_until_capturing(
    out_port: mido.ports.BaseOutput,
    in_port: mido.ports.BaseInput,
    serial_collector: Optional[Any],
    args: Any,
    *,
    track_baseline_len: int,
    record_loop_slot: Optional[int],
    abort: RunAbort,
    wait_for_recording_confirm: bool = True,
    select_loop_slot: Optional[bool] = None,
    master: Optional[Any] = None,
    tempo_bpm: Optional[float] = None,
) -> tuple[bool, Optional[float]]:
    """Stop transport, arm, start transport; optionally confirm RECORDING before note stream.

    ``master`` (a :class:`hitl.midi_clock.MidiClockMaster`) is the host clock source: the transport
    is then the host's realtime ``Stop``/``Start`` around the arm instead of a control-surface
    transport press (see the stop helper).

    Returns ``(reached_recording, record_schedule_start_mono)``. When transport was started,
    ``record_schedule_start_mono`` is the wall-time anchor for fixture grid scheduling
    (transport short-press debounce model). Callers that stream fixture notes immediately
    should pass ``wait_for_recording_confirm=False`` so the grid is not delayed by serial sync.

    ``select_loop_slot=None`` (default) selects and proves the target slot on a no-clear
    arm; callers that already selected it pass ``False`` to avoid a second Loops-row tap.
    """
    from hitl.serial_tick_anchor import transport_record_start_monotonic

    if record_loop_slot and not getattr(args, "clear_before_record", True):
        target_baseline_len = track_baseline_len
        if select_loop_slot is not False:
            target_baseline_len = _select_loop_slot_before_record_arm(
                out_port,
                in_port,
                serial_collector,
                args,
                loop_slot=record_loop_slot,
                abort=abort,
            )
        _await_observed_record_slot(
            serial_collector,
            loop_slot=record_loop_slot,
            after_index=target_baseline_len,
            timeout_s=args.state_sync_timeout_ms / 1000.0,
            abort=abort,
        )

    _stop_live_capture_if_active_before_arm(
        out_port,
        serial_collector,
        args,
        after_index=track_baseline_len,
        abort=abort,
    )
    _ensure_transport_stopped_before_record_arm(
        out_port,
        in_port,
        serial_collector,
        args,
        press_ms=args.press_ms,
        phase_wait_ms=args.phase_wait_ms,
        after_index=track_baseline_len,
        master=master,
    )

    if serial_collector is None:
        _send_record_arm_press(out_port, press_ms=args.press_ms, loop_slot=record_loop_slot)
        time.sleep(args.phase_wait_ms / 1000.0)
        ok, press_sent = _restart_transport_after_clear(
            out_port,
            in_port,
            serial_collector,
            args,
            press_ms=args.press_ms,
            master=master,
            tempo_bpm=tempo_bpm,
            phase_wait_ms=args.phase_wait_ms,
            abort=abort,
        )
        if not ok or press_sent is None:
            return False, None
        schedule = (
            press_sent
            if master is not None
            else transport_record_start_monotonic(press_sent, press_ms=args.press_ms)
        )
        return True, schedule

    timeout_s = args.state_sync_timeout_ms / 1000.0
    grace_s = max(getattr(args, "serial_grace_ms", 0), 0) / 1000.0

    def _arm_already(lines: list[str], _baseline: int) -> bool:
        # Latest state only — historical RECA / "Recording started" from an
        # empty-slot select that was stopped before clear must not skip arm.
        return _arm_already_satisfied(lines, after_index=track_baseline_len)

    def _arm_confirmed(lines: list[str], baseline: int) -> bool:
        # During active transport, state rows stay in the capture ring until a
        # bounded flush point.  The live logger's "Recording started" evidence
        # is therefore the only immediate confirmation for a direct
        # STOPPED->RECORDING entry after a fresh clear.
        return _arm_already_satisfied(lines, after_index=baseline) or _serial_has_recording_active(
            lines, after_index=baseline
        )

    def _arm_disproved(lines: list[str], baseline: int) -> bool:
        # Arm while stopped → ARMED; RECORDING only after play starts. PLAYING is
        # not disproof of arm (premature transport or mid-transition); wait for
        # ARMED/RECORDING or timeout. Only EMPTY/STOPPED prove the arm miss.
        latest = _latest_track_state(lines, after_index=baseline)
        if latest is None:
            return False
        return latest in ("STOPPED", "EMPTY")

    arm_outcome = request_state_transition(
        snapshot=serial_collector.snapshot,
        requested="ARMED_OR_RECORDING",
        already_satisfied=_arm_already,
        confirmed=_arm_confirmed,
        disproved=_arm_disproved,
        send_request=lambda: _send_record_arm_press(
            out_port, press_ms=args.press_ms, loop_slot=record_loop_slot
        ),
        timeout_s=timeout_s,
        max_retries=1,
        abort=abort,
        latest_state=lambda lines, baseline: _latest_track_state(lines, after_index=baseline),
    )
    log_action_outcome(arm_outcome)
    if not arm_outcome.ok:
        return False, None
    arm_baseline_len = arm_outcome.evidence.baseline_index

    if _serial_has_recording_active(
        serial_collector.snapshot(), after_index=arm_baseline_len
    ):
        # The post-clear transport may already be running.  Its fresh record
        # press enters RECORDING directly; do not stop and re-arm that valid
        # take merely because its #CAP state row is retained until a flush.
        print(
            "[info] RECORDING after arm on the fresh cleared slot; "
            "using the active take"
        )
        return True, time.monotonic()

    transport_baseline_len = len(serial_collector.snapshot())
    ok, press_sent = _restart_transport_after_clear(
        out_port,
        in_port,
        serial_collector,
        args,
        press_ms=args.press_ms,
        phase_wait_ms=args.phase_wait_ms,
        abort=abort,
        # Always minimal settle: phase_wait after transport lets RECORDING run
        # before the host note stream and fails first-note latency (max 12 clocks).
        minimal_settle=True,
        master=master,
        tempo_bpm=tempo_bpm,
    )
    if not ok or press_sent is None:
        return False, None
    # The modelled short-press lead only exists for a *button* start. With the host as clock
    # master the start is the host's realtime `Start`, whose downbeat is the instant it was sent
    # (the device resets its tick there), so the grid origin is that instant and not
    # `press_ms + debounce` later -- subtracting a debounce the host never waited for would move
    # the whole host-grid phase off tick 0.
    schedule = (
        press_sent
        if master is not None
        else transport_record_start_monotonic(press_sent, press_ms=args.press_ms)
    )

    if not wait_for_recording_confirm:
        return True, schedule

    confirmed = _confirm_recording_after_transport_start(
        serial_collector,
        transport_baseline_len=transport_baseline_len,
        timeout_s=timeout_s + grace_s,
        abort=abort,
    )
    return confirmed, schedule if confirmed else None


def _restart_transport_after_clear(
    out_port: mido.ports.BaseOutput,
    in_port: mido.ports.BaseInput,
    serial_collector: Optional[Any],
    args: Any,
    *,
    press_ms: int,
    phase_wait_ms: int,
    abort: Optional[RunAbort],
    minimal_settle: bool = False,
    master: Optional[Any] = None,
    tempo_bpm: Optional[float] = None,
) -> tuple[bool, Optional[float]]:
    """Start global transport after record arm so the armed slot begins capturing.

    With a clock master driving (``--clock-source host``) the start is the host's realtime ``Start``
    plus the continuous pump, and the anchor is that ``Start``: the device resets its tick to 0
    there and holds it through the first pulse, so the take begins on the host grid instead of on
    whatever tick the device's own sequencer flag happened to reach. There is no inbound clock to
    wait for (a slaved device emits none) and no transport press (the host owns the transport).
    """
    if master is not None:
        print("[info] host clock source: realtime Start after record arm (pump drives 24 PPQN)")
        started_mono = time.monotonic()
        master.start(bpm=tempo_bpm or getattr(args, "tempo_bpm", 120.0), abort=abort)
        return True, started_mono
    print("[info] transport start after record arm")
    # Serial length before the press: `ensure_transport_clock` may only suppress its own toggle on
    # the acknowledgement of **this** press (see its `started_since_index` note).
    start_press_baseline = (
        len(serial_collector.snapshot()) if serial_collector is not None else None
    )
    _send_short_press(
        out_port,
        note=GLOBAL_TRANSPORT_NOTE,
        channel_1based=CONTROL_CHANNEL_1BASED,
        press_ms=press_ms,
    )
    transport_press_sent_mono = time.monotonic()
    if minimal_settle:
        time.sleep(max(press_ms, 0) / 1000.0)
    else:
        time.sleep(phase_wait_ms / 1000.0)
    clock_ok, using_serial_proxy = _ensure_midi_clock_or_serial_proxy(
        in_port,
        out_port,
        serial_collector,
        args,
        min_clocks=24,
        timeout_s=3.0,
        abort=abort,
        started_since_index=start_press_baseline,
    )
    if not clock_ok:
        print(
            "[error] transport start was not acknowledged and no MIDI clock arrived; refusing to "
            "press transport again, because the helper's press is a toggle and would stop the "
            "transport this press just started."
        )
        return False, None
    if using_serial_proxy:
        proxy_bpm = _resolve_wall_tempo_for_proxy(serial_collector, args, using_serial_proxy=True)
        print(
            "[info] Transport running after clear via wall-clock tempo proxy "
            f"({(proxy_bpm or args.tempo_bpm):.1f} BPM)."
        )
    return True, transport_press_sent_mono


def _send_record_arm_press(
    out_port: mido.ports.BaseOutput,
    *,
    press_ms: int,
    loop_slot: Optional[int] = None,
) -> None:
    """Arm the device-selected empty slot via Record button (transport stopped).

    Control-surface path: ARMED while stopped, then transport start → RECORDING.
    Slot selection is a separate step (clear-before-record Loops row). Do **not**
    re-press notes 50–57 here: empty-slot select starts RECORDING immediately and
    skips ARMED→play, which late first-note timing
    ([`session_20260910_122343.log`] 15 clocks > 12).
    """
    del loop_slot  # kept for call-site compatibility; Loops-row is not the arm press
    _send_short_press(
        out_port,
        note=RECORD_BUTTON_NOTE,
        channel_1based=CONTROL_CHANNEL_1BASED,
        press_ms=press_ms,
    )


def _serial_has_recording_started(lines: list[str], *, after_index: int = 0) -> bool:
    suffix = lines[after_index:]
    if any(",RECA," in line and "#CAP," in line for line in suffix):
        return True
    if any("Recording started" in line for line in suffix):
        return True
    if _suffix_shows_disp_recording(lines, after_index=after_index):
        return True
    latest = _latest_track_state(lines, after_index=after_index)
    if latest == "RECORDING":
        return True
    return False


def _wait_for_recording_started(
    collector: SerialCaptureCollector,
    *,
    baseline_len: int,
    baseline_reca: int,
    baseline_recording_transitions: int,
    baseline_latest_state: Optional[str],
    baseline_armed_transitions: int = 0,
    timeout_s: float,
    serial_grace_s: float = 3.0,
    abort: Optional[RunAbort] = None,
) -> bool:
    """Wait for firmware evidence that record actually started (not play/stop toggle)."""

    def _evidence(lines: list[str]) -> bool:
        suffix = lines[baseline_len:]
        if _count_reca_markers(lines) > baseline_reca:
            return True
        if any("Recording started" in line for line in suffix):
            return True
        if _suffix_shows_disp_recording(lines, after_index=baseline_len):
            return True
        latest = _latest_track_state(lines, after_index=baseline_len)
        if latest == "RECORDING" and baseline_latest_state != "RECORDING":
            return True
        recording_transitions = sum(
            count
            for (from_state, to_state), count in _count_capture_transitions(lines).items()
            if to_state == "RECORDING"
        )
        if recording_transitions > baseline_recording_transitions:
            return True
        return False

    deadline = time.monotonic() + max(timeout_s, 0.0)
    while time.monotonic() < deadline:
        if abort is not None and abort.check() is not None:
            return False
        if _evidence(collector.snapshot()):
            return True
        time.sleep(0.01)

    grace_deadline = time.monotonic() + max(serial_grace_s, 0.0)
    while time.monotonic() < grace_deadline:
        if abort is not None and abort.check() is not None:
            return False
        if _evidence(collector.snapshot()):
            return True
        time.sleep(0.02)
    return False


def _suffix_shows_disp_recording(lines: list[str], *, after_index: int = 0) -> bool:
    for line in lines[after_index:]:
        state = _parse_disp_track_state(line)
        if state == "RECORDING":
            return True
    return False


def _latest_disp_loop_len(
    lines: list[str],
    *,
    slot_index: Optional[int] = None,
    after_index: int = 0,
) -> Optional[int]:
    """Return loop length ticks from the latest #CAP DISP row (optional slot filter)."""
    latest_ts = -1
    latest_len: Optional[int] = None
    for line in lines[after_index:]:
        if ",DISP," not in line:
            continue
        parts = line.split(",")
        if len(parts) < 6:
            continue
        try:
            ts = int(parts[1])
            slot = int(parts[3])
            loop_len = int(parts[5])
        except ValueError:
            continue
        if slot_index is not None and slot != slot_index:
            continue
        if ts >= latest_ts:
            latest_ts = ts
            latest_len = loop_len
    return latest_len


def _serial_suggests_loop_content(
    lines: list[str],
    *,
    loop_slot: int = 0,
    after_index: int = 0,
) -> bool:
    if _extract_revt_note_on_ticks(lines):
        return True
    slot_index = (loop_slot - 1) if loop_slot > 0 else None
    disp_len = _latest_disp_loop_len(lines, slot_index=slot_index, after_index=after_index)
    if disp_len is not None and disp_len > 0:
        return True
    if loop_slot <= 0:
        any_len = _latest_disp_loop_len(lines, after_index=after_index)
        if any_len is not None and any_len > 0:
            return True
    latest = _latest_track_state(lines[after_index:])
    if latest in ("RECORDING", "PLAYING", "OVERDUBBING", "STOPPED_RECORDING"):
        return True
    if latest == "STOPPED":
        for line in lines[after_index:]:
            if ",RECS," in line and "#CAP," in line:
                return True
    return False


def _can_skip_clear_before_record(
    lines: list[str],
    *,
    loop_slot: int = 0,
    after_index: int = 0,
) -> bool:
    """Track already empty/idle — no clear long-press needed.

    When ``loop_slot`` is set, never skip: the target slot must be selected and cleared
    explicitly. Only inspect lines from ``after_index`` so bootstrap tail from prior
  sessions cannot satisfy the precondition.
    """
    if loop_slot > 0:
        return False
    suffix = lines[after_index:]
    if not suffix:
        return False
    latest = _latest_track_state(suffix)
    if latest == "EMPTY":
        return True
    if _serial_has_clear_ignored_empty(suffix):
        return True
    return False


def _track_cleared_for_record(
    lines: list[str],
    *,
    loop_slot: int = 0,
    after_index: int = 0,
) -> bool:
    suffix = lines[after_index:]
    if _serial_has_clear_aborted(suffix):
        return False
    if _serial_has_clear_completed(suffix):
        return True
    latest = _latest_track_state(suffix)
    if latest == "EMPTY":
        return True
    slot_index = (loop_slot - 1) if loop_slot > 0 else None
    disp_len = _latest_disp_loop_len(suffix, slot_index=slot_index)
    if disp_len is not None:
        return disp_len == 0
    if latest == "ARMED":
        return not _serial_suggests_loop_content(suffix, loop_slot=loop_slot)
    return False


def _evaluate_clear_precondition(
    lines: list[str],
    *,
    loop_slot: int,
    after_index: int,
) -> tuple[bool, str]:
    """Return (satisfied, result_code) for clear-before-record."""
    suffix = lines[after_index:]
    if _serial_has_clear_aborted(suffix):
        return False, "clear_aborted"
    if _serial_has_clear_ignored_empty(suffix):
        return True, "already_empty_ignored"
    if _serial_has_clear_completed(suffix):
        return True, "clear_log_confirmed"
    if _track_cleared_for_record(suffix, loop_slot=loop_slot):
        latest = _latest_track_state(suffix)
        if latest == "EMPTY":
            return True, "empty_transition"
        return True, "cleared_without_empty_transition"
    return False, ""


def _run_clear_before_record(
    out_port: mido.ports.BaseOutput,
    in_port: mido.ports.BaseInput,
    serial_collector: Optional[Any],
    args: Any,
    *,
    track_index: int,
    track_baseline_len: int,
    abort: RunAbort,
) -> tuple[bool, str]:
    """Select slot, stop transport, drain deferred save, long-press clear."""
    target_loop_slot = int(getattr(args, "loop_slot", 0) or 0)
    if serial_collector is not None and _can_skip_clear_before_record(
        serial_collector.snapshot(),
        loop_slot=target_loop_slot,
        after_index=track_baseline_len,
    ):
        print("[info] Track already empty or idle; skipping clear long press.")
        return True, "already_empty_skip"

    if serial_collector is not None:
        if not _stop_live_recording_before_clear(
            out_port,
            serial_collector,
            args,
            after_index=track_baseline_len,
            abort=abort,
        ):
            return False, "recording_stop_before_clear_failed"
        if not _prepare_deferred_save_before_clear(
            out_port,
            in_port,
            serial_collector,
            args,
            press_ms=args.press_ms,
            phase_wait_ms=args.phase_wait_ms,
            after_index=track_baseline_len,
            abort=abort,
        ):
            return False, "deferred_save_not_idle"

    select_baseline_len = track_baseline_len
    stopped_select_recording = False
    if target_loop_slot > 0:
        print(
            f"[track {_user_track_number(track_index)}] select loop slot "
            f"{target_loop_slot} before clear"
        )
        select_baseline_len = (
            len(serial_collector.snapshot()) if serial_collector is not None else 0
        )
        _send_loop_slot_select_press(
            out_port,
            loop_slot=target_loop_slot,
            press_ms=args.press_ms,
        )
        settle_ms = max(args.phase_wait_ms, TRANSPORT_SHORT_DEBOUNCE_MS)
        time.sleep(settle_ms / 1000.0)
        if serial_collector is not None:
            stopped_select_recording = _stop_empty_slot_select_recording_before_clear(
                out_port,
                serial_collector,
                args,
                after_index=select_baseline_len,
                abort=abort,
            )
            del stopped_select_recording  # stop attempt is enough; emptiness decides
            # Empty after select (± ghost stop): clear is redundant and aborts when
            # deferred save is stuck ([`session_20260911_093852.log`], [`095928`]).
            # The EMPTY state edge can precede the slot DISP row, so wait briefly for
            # either form of proof instead of reading a stale DISP length once.
            if _await_selected_slot_empty(
                serial_collector,
                loop_slot=target_loop_slot,
                after_index=select_baseline_len,
                timeout_s=min(max(args.state_sync_timeout_ms / 1000.0, 0.0), 2.0),
                abort=abort,
            ):
                print(
                    "[info] Selected slot empty after select-before-clear; "
                    "skipping clear long press"
                )
                return True, "already_empty_after_select_stop"

    print(
        f"[track {_user_track_number(track_index)}] clear selected loop "
        "(long press record/overdub)"
    )

    if not _prepare_deferred_save_before_clear(
        out_port,
        in_port,
        serial_collector,
        args,
        press_ms=args.press_ms,
        phase_wait_ms=args.phase_wait_ms,
        after_index=track_baseline_len,
        abort=abort,
    ):
        return False, "deferred_save_not_idle"

    if serial_collector is not None:
        # Empty-slot RECORDING can land after the first watch (see
        # session_20260910_115338). Stop again immediately before clear.
        _stop_empty_slot_select_recording_before_clear(
            out_port,
            serial_collector,
            args,
            after_index=select_baseline_len,
            abort=abort,
            watch_s=0.0,
        )
        if _empty_slot_select_started_recording(
            serial_collector.snapshot(), after_index=select_baseline_len
        ):
            print(
                "[error] Still RECORDING after select-before-clear stop; "
                "refusing clear long-press into a live capture"
            )
            return False, "recording_active_before_clear"
        if not _prepare_deferred_save_before_clear(
            out_port,
            in_port,
            serial_collector,
            args,
            press_ms=args.press_ms,
            phase_wait_ms=args.phase_wait_ms,
            after_index=select_baseline_len,
            abort=abort,
        ):
            return False, "deferred_save_not_idle"

    if serial_collector is not None:
        def _clear_confirmed(lines: list[str], baseline: int) -> bool:
            satisfied, _code = _evaluate_clear_precondition(
                lines, loop_slot=target_loop_slot, after_index=baseline
            )
            return satisfied

        def _clear_blocked(lines: list[str], baseline: int) -> bool:
            # A failed clear leaves the selected slot's contents unknown.  It
            # must terminate setup; otherwise record/overdub pair and span
            # checks can accidentally consume a prior fixture's MIDI rows.
            return _serial_has_clear_aborted(lines, after_index=baseline)

        def _clear_disproved(lines: list[str], baseline: int) -> bool:
            if _clear_confirmed(lines, baseline):
                return False
            latest = _latest_track_state(lines, after_index=baseline)
            if latest is None:
                return False
            # Successful clear from a ghost RECORDING ends in STOPPED/PLAYING with
            # clear logs and no EMPTY ST ([`session_20260911_092650.log`]). Treating
            # STOPPED/PLAYING/ARMED as disproof retried clear or forced
            # timeout_without_disproof while follow lagged. Only still-live capture
            # proves the clear long-press missed.
            return latest in ("RECORDING", "OVERDUBBING")

        def _send_clear_request() -> None:
            snap = serial_collector.snapshot()
            if _recording_currently_active(snap, after_index=select_baseline_len):
                print(
                    "[info] RECORDING active before clear press; "
                    "short-press record to stop, then retry clear"
                )
                _stop_live_recording_before_clear(
                    out_port,
                    serial_collector,
                    args,
                    after_index=select_baseline_len,
                    abort=abort,
                )
                _prepare_deferred_save_before_clear(
                    out_port,
                    in_port,
                    serial_collector,
                    args,
                    press_ms=args.press_ms,
                    phase_wait_ms=args.phase_wait_ms,
                    after_index=select_baseline_len,
                    abort=abort,
                )
            _send_record_clear_long_press(
                out_port, clear_press_ms=args.clear_press_ms
            )

        def _attempt_clear():
            return request_state_transition(
                snapshot=serial_collector.snapshot,
                requested="EMPTY",
                already_satisfied=lambda lines, _baseline: (
                    _can_skip_clear_before_record(
                        lines, loop_slot=target_loop_slot, after_index=track_baseline_len
                    )
                    # A selected slot that is already provably empty needs no clear long
                    # press: the press cannot confirm on an already-empty slot and the run
                    # otherwise aborts before any genuine record (sevt-fix-verify4).
                    or _selected_slot_provably_empty(
                        lines, loop_slot=target_loop_slot, after_index=select_baseline_len
                    )
                ),
                confirmed=_clear_confirmed,
                disproved=_clear_disproved,
                blocked=_clear_blocked,
                send_request=_send_clear_request,
                timeout_s=args.state_sync_timeout_ms / 1000.0,
                max_retries=2,
                abort=abort,
                latest_state=lambda lines, baseline: _latest_track_state(
                    lines, after_index=baseline
                ),
            )

        clear_outcome = _attempt_clear()
        log_action_outcome(clear_outcome)
        if clear_outcome.kind is ActionResultKind.ALREADY_SATISFIED:
            print("[info] Track already empty or idle; skipping clear long press.")
            return True, "already_empty_skip"
        # A **temporary** refusal is a retryable state, not a failed clear. The firmware leaves the
        # slot untouched and still owes the save (`Clear refused: deferred save temporarily blocked by
        # post_load_holdoff`), and only a *disproved* request is retried by the transition -- so a
        # fresh-boot run pressed once, saw nothing confirm, and died `clear_not_confirmed`
        # (`captures/s4f22-step11-h4`, refused ~17 s after the boot). Wait for the owner of that
        # condition (the save-idle receipt) and press once more, bounded.
        refusal_attempts = 0
        while not clear_outcome.ok and refusal_attempts < CLEAR_REFUSAL_RETRIES:
            refusal = _serial_clear_refusal(
                serial_collector.snapshot(), after_index=clear_outcome.evidence.baseline_index
            )
            if refusal is None:
                break
            refusal_attempts += 1
            print(
                f"[info] clear refused by the firmware ({refusal}); waiting for the owed save, "
                f"then retrying ({refusal_attempts}/{CLEAR_REFUSAL_RETRIES})"
            )
            from hitl.deferred_save_idle import wait_for_deferred_save_idle_if_active

            wait_for_deferred_save_idle_if_active(
                serial_collector,
                after_line_index=clear_outcome.evidence.baseline_index,
                log_prefix="[clear-retry]",
                abort=abort,
                max_timeout_s=CLEAR_REFUSAL_SAVE_WAIT_S,
            )
            clear_outcome = _attempt_clear()
            log_action_outcome(clear_outcome)
        clear_baseline = clear_outcome.evidence.baseline_index
        if not clear_outcome.ok:
            if _serial_has_clear_aborted(
                serial_collector.snapshot(), after_index=clear_baseline
            ):
                print(
                    "[error] Clear aborted in firmware (deferred save); "
                    "the selected slot is not a valid fixture"
                )
                return False, "clear_aborted"
            # Serial-follow can lag the on-disk clear logs under DISP/snapshot_idle
            # flood ([`session_20260911_092650.log`]: timeout state=None, then drain
            # caught Track cleared / Clear selected slot).
            grace_s = max(getattr(args, "serial_grace_ms", 0), 0) / 1000.0
            if (
                clear_outcome.kind is ActionResultKind.EVIDENCE_UNAVAILABLE
                and grace_s > 0.0
            ):
                print(
                    f"[info] Clear confirm grace {grace_s:.1f}s "
                    "for serial-follow catch-up"
                )
                grace_deadline = time.monotonic() + grace_s
                while time.monotonic() < grace_deadline:
                    if abort.check() is not None:
                        break
                    satisfied, grace_result = _evaluate_clear_precondition(
                        serial_collector.snapshot(),
                        loop_slot=target_loop_slot,
                        after_index=clear_baseline,
                    )
                    if satisfied:
                        clear_outcome = ActionOutcome(
                            ActionResultKind.CONFIRMED,
                            ActionEvidence(
                                requested="EMPTY",
                                baseline_index=clear_baseline,
                                latest_state=_latest_track_state(
                                    serial_collector.snapshot(),
                                    after_index=clear_baseline,
                                ),
                                retry_count=clear_outcome.evidence.retry_count,
                                diagnostic="confirmed_after_serial_grace",
                            ),
                        )
                        log_action_outcome(clear_outcome)
                        result = grace_result
                        if result == "already_empty_ignored":
                            print(
                                "[info] Clear ignored on already-empty track; "
                                "treating clear precondition as satisfied."
                            )
                        elif result == "clear_log_confirmed":
                            print(
                                "[info] Clear completed (serial log); "
                                "precondition satisfied"
                            )
                        elif result == "cleared_without_empty_transition":
                            latest = _latest_track_state(
                                serial_collector.snapshot(),
                                after_index=clear_baseline,
                            )
                            print(
                                "[info] Track cleared for record without EMPTY "
                                f"transition (latest={latest})"
                            )
                        return True, result if result else "clear_log_confirmed"
                    time.sleep(0.02)
            refusal = _serial_clear_refusal(
                serial_collector.snapshot(), after_index=clear_baseline
            )
            if refusal is not None:
                # Name the firmware's own reason instead of a bare `clear_not_confirmed`: a temporary
                # refusal that survived the bounded retries means the owed save never settled.
                print(
                    f"[error] Clear still refused by the firmware after "
                    f"{refusal_attempts} retr{'y' if refusal_attempts == 1 else 'ies'} "
                    f"(deferred save blocked by {refusal})"
                )
                return False, f"clear_refused_{refusal}"
            print("[error] Clear precondition did not confirm EMPTY / clear completed.")
            return False, "clear_not_confirmed"
        post_snap = serial_collector.snapshot()
        satisfied, result = _evaluate_clear_precondition(
            post_snap,
            loop_slot=target_loop_slot,
            after_index=clear_baseline,
        )
        if result == "already_empty_ignored":
            print(
                "[info] Clear ignored on already-empty track; "
                "treating clear precondition as satisfied."
            )
        elif result == "clear_log_confirmed":
            print("[info] Clear completed (serial log); precondition satisfied")
        elif result == "cleared_without_empty_transition":
            latest = _latest_track_state(
                post_snap[clear_outcome.evidence.baseline_index :]
            )
            print(
                f"[info] Track cleared for record without EMPTY transition "
                f"(latest={latest})"
            )
        return True, result if result else ("empty_transition" if satisfied else "")

    _send_record_clear_long_press(
        out_port,
        clear_press_ms=args.clear_press_ms,
    )
    return True, "no_serial_capture"


def _clear_tracks_before_transport(
    out_port: mido.ports.BaseOutput,
    in_port: mido.ports.BaseInput,
    serial_collector: Optional[Any],
    args: Any,
    *,
    abort: RunAbort,
    clear_results: list[dict[str, object]],
    precondition_failures: list[dict[str, object]],
) -> tuple[bool, dict[int, str]]:
    """Clear every (track, slot) this run will touch **before** the transport starts.

    Returns ``(ok, cleared)``. ``ok=False`` means the run must not start the transport: the
    reason is already recorded in ``precondition_failures`` (the same rows the per-track path
    appends). ``cleared`` maps a track index to the clear result code, so the per-track path can
    skip a clear it already did instead of long-pressing a slot that is already empty.

    Clearing under a running transport is what pushed the record phase's first note off the
    device's grid: the record press landed while the clear was still settling, so the phase
    anchor drifted by the clear's remaining work and the take ran long
    (`captures/host_midi_automation_baseline_20260930_113640.json`: 15 clocks to the first note,
    a 2-bar request recorded as 3 bars).
    """
    from hitl.edit_mode_precondition import ensure_loop_edit_before_record

    cleared: dict[int, str] = {}
    for idx in range(args.first_track_index, args.first_track_index + args.track_count):
        if abort.check() is not None:
            return False, cleared
        print(f"[track {_user_track_number(idx)}] select for pre-transport clear")
        _send_short_press(
            out_port,
            note=TRACK_SELECT_NOTE_BASE + idx,
            channel_1based=CONTROL_CHANNEL_1BASED,
            press_ms=args.press_ms,
        )
        time.sleep(args.phase_wait_ms / 1000.0)
        track_baseline_len = len(serial_collector.snapshot()) if serial_collector else 0
        # The clear path needs a track that is in LOOP_EDIT (the same precondition the per-track
        # path runs before its clear): outside it the row selects mean geometry editing, and the
        # long-press clear is not the gesture that runs. The precondition proves the mode from the
        # device's own acks and, when the capture holds none, holds the edit button long to land in
        # LOOP_EDIT and reads the ack that press leaves.
        # Tolerant on purpose: the clear is the gesture path that *sets up* the mode for the legs
        # that follow, so a missing proof here must not fail the run. The record/overdub legs still
        # require the proof (they are where a wrong mode changes the gesture's meaning).
        if not ensure_loop_edit_before_record(
            out_port,
            serial_collector,
            phase_wait_ms=args.phase_wait_ms,
            skip=args.no_loop_edit_precondition,
        ):
            print(
                "[warn] LOOP_EDIT not proven before the pre-transport clear; continuing with the "
                "clear gestures unchanged (the record/overdub legs still require the proof)"
            )
        reached_empty, clear_result = _run_clear_before_record(
            out_port,
            in_port,
            serial_collector,
            args,
            track_index=idx,
            track_baseline_len=track_baseline_len,
            abort=abort,
        )
        if reached_empty and clear_result:
            clear_results.append({"track_index": idx, "result": clear_result})
        if not reached_empty:
            print("[warn] Clear precondition did not confirm EMPTY / clear completed.")
            precondition_failures.append(
                {
                    "track_index": idx,
                    "step": "clear_to_empty",
                    "reason": clear_result or "clear_not_confirmed",
                }
            )
            print(
                f"[error] Preconditions failed on track {_user_track_number(idx)}: "
                "clear step did not confirm EMPTY state. Aborting run."
            )
            return False, cleared
        cleared[idx] = clear_result or "cleared_before_transport"
        time.sleep(args.phase_wait_ms / 1000.0)
    return True, cleared


def _verify_phase_note_pairs(
    lines: list[str],
    *,
    midi_channel_1based: int,
    phase_start_ts: Optional[int],
    phase_stop_ts: Optional[int],
    low_note: int,
    high_note: int,
) -> dict[str, object]:
    if phase_start_ts is None or phase_stop_ts is None or phase_stop_ts <= phase_start_ts:
        return {
            "note_on_count": 0,
            "note_off_count": 0,
            "unmatched_open_notes": 0,
            "out_of_range_count": 0,
            "sequence_mismatch_count": 0,
            "phase_missing": True,
        }

    note_on_count = 0
    note_off_count = 0
    out_of_range_count = 0
    sequence_mismatch_count = 0
    active_counts: dict[int, int] = {}
    pitch_sequence: list[int] = []

    for line in lines:
        if ",MI,U," not in line:
            continue
        parts = line.split(",")
        if len(parts) < 8:
            continue
        try:
            ts = int(parts[1])
            msg_type = int(parts[4])
            channel = int(parts[5])
            note = int(parts[6])
        except ValueError:
            continue
        if channel != midi_channel_1based:
            continue
        if ts < phase_start_ts or ts >= phase_stop_ts:
            continue
        if msg_type == 144:
            note_on_count += 1
            active_counts[note] = active_counts.get(note, 0) + 1
            pitch_sequence.append(note)
            if note < low_note or note > high_note:
                out_of_range_count += 1
        elif msg_type == 128:
            note_off_count += 1
            active_counts[note] = max(0, active_counts.get(note, 0) - 1)

    if low_note <= high_note and pitch_sequence:
        expected = pitch_sequence[0]
        span = high_note - low_note + 1
        for observed in pitch_sequence:
            if observed != expected:
                sequence_mismatch_count += 1
                expected = observed
            expected = low_note + ((expected - low_note + 1) % span)

    return {
        "note_on_count": note_on_count,
        "note_off_count": note_off_count,
        "unmatched_open_notes": sum(v for v in active_counts.values() if v > 0),
        "out_of_range_count": out_of_range_count,
        "sequence_mismatch_count": sequence_mismatch_count,
        "phase_missing": False,
    }


def _last_recs_row(recs_lengths: list[dict[str, int]]) -> Optional[dict[str, int]]:
    if not recs_lengths:
        return None
    return recs_lengths[-1]


def _bar_aligned_final_length(raw_length: int, *, ticks_per_bar: int) -> int:
    if ticks_per_bar <= 0:
        return raw_length
    bars = (raw_length + ticks_per_bar - 1) // ticks_per_bar
    return bars * ticks_per_bar


def _scope_recs_lengths_to_phase(
    rows: list[dict[str, int]],
    phase_start_ts: Optional[int],
    phase_stop_ts: Optional[int],
    *,
    tolerance_us: int = 500_000,
) -> list[dict[str, int]]:
    """Keep only the take(s) inside the record phase window.

    `_verify_record_loop_length` reads the **last** RECS row, so any later take is scored as the
    record leg. Measured (`captures/s4f22-step8-e2`): the intended take stopped at tick 2366
    (`length=2304`), a stray re-arm produced a second one-bar take (`length=768`) 2.5 s later, and
    the run reported `record_loop_length_mismatch 768/1536` plus `record_note_span_too_short`
    against a correct take. A take outside its phase window is a different leg, not this one.

    Rows without a usable timestamp keep the previous behaviour (the window cannot judge them), and
    an empty window result returns empty rather than falling back to every row: "no take in this
    phase" is evidence loss, not permission to score a foreign take.
    """
    if phase_start_ts is None or phase_stop_ts is None:
        return rows
    timed = [row for row in rows if int(row.get("timestamp") or 0) > 0]
    if not timed:
        return rows
    low = int(phase_start_ts) - int(tolerance_us)
    high = int(phase_stop_ts) + int(tolerance_us)
    return [row for row in timed if low <= int(row["timestamp"]) <= high]


def _verify_record_loop_length(
    recs_lengths: list[dict[str, int]],
    *,
    record_bars: int,
    ticks_per_bar: int = TICKS_PER_BAR,
    proxy_timed: bool = False,
) -> dict[str, object]:
    if record_bars <= 0:
        return {"phase_disabled": True}
    last = _last_recs_row(recs_lengths)
    if last is None:
        return {
            "phase_disabled": False,
            "recs_missing": True,
            "expected_final_length": record_bars * ticks_per_bar,
            "actual_final_length": None,
            "final_length_ok": False,
        }
    expected = record_bars * ticks_per_bar
    actual = int(last["final_length"])
    raw_length = int(last["raw_length"])
    bar_aligned = _bar_aligned_final_length(raw_length, ticks_per_bar=ticks_per_bar)
    # The firmware reports `final_length` as the loop length quantized up to the next bar
    # from `raw_length`, so `actual == bar_aligned` is true for *any* raw length - it made
    # this assertion vacuous and the requested bar count effectively unenforced. Compare
    # against the request instead, allowing the one bar of stop-time quantization slop that
    # the comment always intended.
    final_length_ok = actual == expected
    if not final_length_ok and ticks_per_bar > 0:
        final_length_ok = (
            actual % ticks_per_bar == 0
            and expected <= actual <= expected + ticks_per_bar
        )
    # Wall-clock proxy: the host paces the stop by its own clock, so the device's bar
    # grid can quantize the loop longer than requested. The length is then a report,
    # not a verdict - any bar-aligned length at or above the request is consistent with
    # a proxy-timed stop, and the mismatch must not read as a firmware/content defect.
    proxy_only_slop = False
    if not final_length_ok and proxy_timed and ticks_per_bar > 0:
        proxy_only_slop = actual % ticks_per_bar == 0 and actual >= expected
        final_length_ok = final_length_ok or proxy_only_slop
    return {
        "phase_disabled": False,
        "recs_missing": False,
        "expected_final_length": expected,
        "actual_final_length": actual,
        "bar_aligned_final_length": bar_aligned,
        "final_length_ok": final_length_ok,
        "proxy_timed": proxy_timed,
        "proxy_only_slop": proxy_only_slop,
        "raw_length": raw_length,
    }


def _verify_record_note_span(
    recs_lengths: list[dict[str, int]],
    *,
    record_bars: int,
    note_on_count: int,
    ticks_per_bar: int = TICKS_PER_BAR,
    ticks_per_step: int = TICKS_PER_16TH_STEP,
    span_min_ratio: float = DEFAULT_RECORD_NOTE_SPAN_MIN_RATIO,
) -> dict[str, object]:
    if record_bars <= 0:
        return {"phase_disabled": True}
    last = _last_recs_row(recs_lengths)
    if last is None:
        return {
            "phase_disabled": False,
            "recs_missing": True,
            "expected_min_raw_length": None,
            "actual_raw_length": None,
            "raw_span_ok": False,
        }
    if note_on_count <= 1:
        return {
            "phase_disabled": False,
            "recs_missing": False,
            "expected_min_raw_length": 0,
            "actual_raw_length": int(last["raw_length"]),
            "raw_span_ok": False,
            "note_on_count": note_on_count,
        }

    expected_span = max(
        (record_bars * 16 - 1) * ticks_per_step,
        (note_on_count - 1) * ticks_per_step,
    )
    expected_min = int(expected_span * span_min_ratio)
    actual = int(last["raw_length"])
    return {
        "phase_disabled": False,
        "recs_missing": False,
        "note_on_count": note_on_count,
        "expected_span_ticks": expected_span,
        "expected_min_raw_length": expected_min,
        "actual_raw_length": actual,
        "raw_span_ok": actual >= expected_min,
    }


def _extract_record_stop_stage_rows(lines: list[str]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for line in lines:
        if ",RECS,stage," not in line:
            continue
        parts = line.split(",")
        if len(parts) < 12:
            continue
        try:
            ts = int(parts[1])
            elapsed_us = int(parts[5])
            duration_us = int(parts[6])
            heap_before = int(parts[7])
            heap_after = int(parts[8])
            event_count = int(parts[9])
            chunk_ref_count = int(parts[10])
        except ValueError:
            continue
        rows.append(
            {
                "timestamp": ts,
                "stage": parts[4].strip(),
                "elapsed_us": elapsed_us,
                "duration_us": duration_us,
                "heap_before": heap_before,
                "heap_after": heap_after,
                "event_count": event_count,
                "chunk_ref_count": chunk_ref_count,
                "outcome": parts[11].strip(),
            }
        )
    return rows


def _summarize_record_stop_stages(
    stage_rows: list[dict[str, object]],
) -> dict[str, object]:
    completed_outcomes = {
        "entered",
        "ok",
        "published",
        "deferred",
        "requested",
        "skipped",
        "skipped_empty",
    }
    by_stage_all: dict[str, list[dict[str, object]]] = {}
    for row in stage_rows:
        stage = str(row.get("stage", ""))
        by_stage_all.setdefault(stage, []).append(row)

    by_stage_completed: dict[str, dict[str, object]] = {}
    for stage, rows in by_stage_all.items():
        for row in rows:
            if str(row.get("outcome", "")) in completed_outcomes:
                by_stage_completed[stage] = row
                break

    # S4f.17: which route the edge took decides which stage set is required. The deferred route is
    # identified by its own evidence -- `finalize` reporting `deferred` -- so this never guesses.
    finalize_row = by_stage_completed.get("finalize")
    deferred_route = (
        finalize_row is not None and str(finalize_row.get("outcome", "")).strip() == "deferred"
    )
    required_sequence = DEFERRED_STOP_STAGE_SEQUENCE if deferred_route else STOP_STAGE_SEQUENCE

    first_missing_stage: Optional[str] = None
    for stage in required_sequence:
        if stage not in by_stage_completed:
            first_missing_stage = stage
            break

    slowest_completed_stage: Optional[dict[str, object]] = None
    completed_rows = [by_stage_completed[s] for s in required_sequence if s in by_stage_completed]
    if completed_rows:
        slowest_completed_stage = max(completed_rows, key=lambda row: int(row.get("duration_us", 0)))

    return {
        "rows": stage_rows,
        "first_missing_stage": first_missing_stage,
        "required_stages": list(required_sequence),
        "deferred_route": deferred_route,
        "slowest_completed_stage": slowest_completed_stage,
    }


def _extract_persistence_rows(lines: list[str]) -> list[dict[str, object]]:
    return extract_persistence_heap_rows(lines)


def _summarize_persistence_handoff(
    persistence_rows: list[dict[str, object]],
    *,
    record_stop_ts: Optional[int],
    lines: Optional[list[str]] = None,
) -> dict[str, object]:
    if record_stop_ts is None:
        return {"phase_disabled": True}

    rows_after_stop = [row for row in persistence_rows if int(row["timestamp"]) >= record_stop_ts]
    by_stage: dict[str, dict[str, object]] = {}
    for stage in PERSISTENCE_STAGE_SEQUENCE:
        for row in rows_after_stop:
            if str(row.get("stage", "")) == stage:
                by_stage[stage] = row
                break

    dispatch_via_work = False
    if "dispatch" not in by_stage and lines is not None:
        for row in extract_persistence_work_rows(lines):
            if int(row["timestamp"]) < record_stop_ts:
                continue
            if str(row.get("outcome", "")) == "ok":
                dispatch_via_work = True
                by_stage["dispatch"] = {
                    "timestamp": int(row["timestamp"]),
                    "stage": "dispatch",
                    "outcome": "ok",
                    "via_work": True,
                }
                break

    first_missing_stage: Optional[str] = None
    for stage in PERSISTENCE_STAGE_SEQUENCE:
        if stage not in by_stage:
            first_missing_stage = stage
            break

    result_row = by_stage.get("result")
    result_ok = result_row is not None and str(result_row.get("outcome", "")) == "ok"
    return {
        "phase_disabled": False,
        "rows": rows_after_stop,
        "first_missing_stage": first_missing_stage,
        "request": by_stage.get("request"),
        "dispatch": by_stage.get("dispatch"),
        "dispatch_via_work": dispatch_via_work,
        "result": result_row,
        "result_ok": result_ok,
    }


def _summarize_ram2_headroom(
    record_stop_stage_rows: list[dict[str, object]],
    persistence_rows: list[dict[str, object]],
) -> dict[str, object]:
    samples: list[dict[str, object]] = []
    for row in record_stop_stage_rows:
        stage_name = str(row.get("stage", ""))
        timestamp = int(row.get("timestamp", 0))
        for key in ("heap_before", "heap_after"):
            if key not in row:
                continue
            samples.append(
                {
                    "source": "record_stop_stage",
                    "stage": stage_name,
                    "field": key,
                    "timestamp": timestamp,
                    "free_ram2_bytes": int(row[key]),
                }
            )
    for row in persistence_rows:
        stage_name = str(row.get("stage", ""))
        timestamp = int(row.get("timestamp", 0))
        for key in ("heap_before", "heap_after"):
            if key not in row:
                continue
            free_ram2 = int(row[key])
            if free_ram2 <= 0:
                continue
            samples.append(
                {
                    "source": "persistence",
                    "stage": stage_name,
                    "field": key,
                    "timestamp": timestamp,
                    "free_ram2_bytes": free_ram2,
                }
            )

    if not samples:
        return {
            "phase_disabled": True,
            "sample_count": 0,
            "min_free_ram2_bytes": None,
            "min_sample": None,
        }

    min_sample = min(samples, key=lambda sample: int(sample["free_ram2_bytes"]))
    return {
        "phase_disabled": False,
        "sample_count": len(samples),
        "min_free_ram2_bytes": int(min_sample["free_ram2_bytes"]),
        "min_sample": min_sample,
    }


def _verify_record_stop_ram2_floor(
    record_stop_stage_rows: list[dict[str, object]],
    *,
    floor_bytes: int,
    warn_bytes: int,
    enabled: bool,
) -> dict[str, object]:
    if not enabled:
        return {
            "phase_disabled": True,
            "enabled": False,
            "floor_bytes": floor_bytes,
            "warn_bytes": warn_bytes,
            "record_stop_heap_before": None,
            "record_stop_heap_after": None,
            "floor_ok": True,
            "warn_ok": True,
            "record_stop_row_missing": False,
        }

    record_stop_row: Optional[dict[str, object]] = None
    for row in record_stop_stage_rows:
        if str(row.get("stage", "")) == "record_stop":
            record_stop_row = row
            break

    if record_stop_row is None:
        return {
            "phase_disabled": False,
            "enabled": True,
            "floor_bytes": floor_bytes,
            "warn_bytes": warn_bytes,
            "record_stop_heap_before": None,
            "record_stop_heap_after": None,
            "floor_ok": floor_bytes <= 0,
            "warn_ok": True,
            "record_stop_row_missing": True,
        }

    record_stop_heap_before = int(record_stop_row["heap_before"])
    record_stop_heap_after = int(record_stop_row["heap_after"])
    floor_ok = floor_bytes <= 0 or record_stop_heap_before >= floor_bytes
    warn_ok = warn_bytes <= 0 or record_stop_heap_before >= warn_bytes
    return {
        "phase_disabled": False,
        "enabled": True,
        "floor_bytes": floor_bytes,
        "warn_bytes": warn_bytes,
        "record_stop_heap_before": record_stop_heap_before,
        "record_stop_heap_after": record_stop_heap_after,
        "floor_ok": floor_ok,
        "warn_ok": warn_ok,
        "record_stop_row_missing": False,
    }


def _verify_long_run_persistence_result(
    persistence_handoff: dict[str, object],
    *,
    enabled: bool,
) -> dict[str, object]:
    if not enabled:
        return {
            "phase_disabled": True,
            "enabled": False,
            "result_present": False,
            "result_ok": True,
            "outcome": None,
            "stage": None,
        }

    result_row = persistence_handoff.get("result")
    result_row_dict = result_row if isinstance(result_row, dict) else None
    result_present = result_row_dict is not None
    result_ok = bool(persistence_handoff.get("result_ok"))
    outcome: Optional[str] = None
    stage: Optional[str] = None
    if result_row_dict is not None:
        outcome_value = result_row_dict.get("outcome")
        stage_value = result_row_dict.get("stage")
        outcome = str(outcome_value) if outcome_value is not None else None
        stage = str(stage_value) if stage_value is not None else None

    return {
        "phase_disabled": False,
        "enabled": True,
        "result_present": result_present,
        "result_ok": result_ok,
        "outcome": outcome,
        "stage": stage,
    }


def _extract_revt_note_on_ticks(lines: list[str]) -> list[int]:
    """Stored note-on ticks of the take that owns the first record stop.

    REVT emission is deferred (idle flush), so lines can appear after RECS,stop — the docstring has
    said so since `373566a7`. A REVT row's `#CAP,<us>` is when `flushOneRevtRecord` wrote it
    (`micros()` at flush), so that stamp is a *flush* clock, not the phase clock, and it cannot bound
    the take: `21b8ca8f` added `ts > recs_stop_ts -> skip` and thereby discarded exactly the deferred
    rows. Every run after it reports `record_stored_revt_missing`
    (`s4f22-step11-h5` has 32 REVT rows at 72.97 s against `recs_stop_ts` 36.65 s; `s4f22-step11-h6`
    likewise), while the *same* rows counted as 32 with `grid_ok` before it
    (`s4f22-step4-a1`, `s4f22-step5-b1`, `s4f22-step8-e3`).

    The take is bounded by its **row span** instead: from its `RECA` to the next take's `RECA` (or the
    end of the log). Deferred rows sit inside that span (measured: REVT always follows its take's
    `RECS` in the same take frame), and a later take's rows stay excluded, which is what `21b8ca8f`
    was for.
    """
    take_start = _record_take_row_index(lines)
    if take_start is None:
        return []
    take_end = _next_record_take_row_index(lines, after_index=take_start)

    ticks: list[int] = []
    for index in range(take_start, len(lines) if take_end is None else take_end):
        line = lines[index]
        if ",REVT," not in line:
            continue
        parts = line.split(",")
        if len(parts) < 6:
            continue
        try:
            tick = int(parts[3])
        except ValueError:
            continue
        ticks.append(tick)
    return ticks


def _verify_stored_record_note_grid(
    lines: list[str],
    *,
    ticks_per_step: int = TICKS_PER_16TH_STEP,
) -> dict[str, object]:
    ticks = _extract_revt_note_on_ticks(lines)
    if len(ticks) < 2:
        return {
            "phase_disabled": False,
            "revt_missing": len(ticks) == 0,
            "note_on_count": len(ticks),
            "grid_ok": False,
        }
    deltas = [ticks[i] - ticks[i - 1] for i in range(1, len(ticks))]
    # Stored spacing follows raw capture ticks (no record quantize); allow one 16th tolerance
    # and a 2x step at pitch-cycle wrap. Long runs may see 1–2 jitter deltas at wrap.
    tol = max(12, ticks_per_step // 2)
    bad = [
        d
        for d in deltas
        if d <= 0
        or (
            abs(d - ticks_per_step) > tol
            and abs(d - 2 * ticks_per_step) > tol
        )
    ]
    bad_budget = max(2, len(deltas) // 400)
    return {
        "phase_disabled": False,
        "revt_missing": False,
        "note_on_count": len(ticks),
        "first_tick": ticks[0],
        "last_tick": ticks[-1],
        "min_delta": min(deltas),
        "max_delta": max(deltas),
        "bad_delta_count": len(bad),
        "bad_delta_budget": bad_budget,
        "grid_ok": len(bad) <= bad_budget,
    }


def _extract_sevt_note_on_ticks(
    lines: list[str],
    *,
    low_note: int,
    high_note: int,
    midi_channel_1based: int,
    after_ts: Optional[int] = None,
    before_ts: Optional[int] = None,
) -> list[int]:
    ticks: list[int] = []
    for line in lines:
        if ",SEVT,N," not in line:
            continue
        parts = line.split(",")
        if len(parts) < 7:
            continue
        try:
            ts = int(parts[1])
            tick = int(parts[4])
            channel = int(parts[5])
            note = int(parts[6])
        except ValueError:
            continue
        if after_ts is not None and ts < after_ts:
            continue
        if before_ts is not None and ts >= before_ts:
            continue
        if channel != midi_channel_1based or note < low_note or note > high_note:
            continue
        ticks.append(tick)
    ticks.sort()
    return ticks


def _extract_overdub_memory_note_count(
    lines: list[str], *, overdub_stop_ts: Optional[int]
) -> Optional[int]:
    if overdub_stop_ts is None:
        return None
    stop_idx: Optional[int] = None
    # The stop may be immediate (OVERDUBBING -> PLAYING) or deferred, in which case the
    # window ends at OVERDUBBING -> OVERDUB_STOPPING.
    markers = (
        f"#CAP,{overdub_stop_ts},ST,Track,OVERDUBBING,PLAYING",
        f"#CAP,{overdub_stop_ts},ST,Track,OVERDUBBING,OVERDUB_STOPPING",
    )
    for i, line in enumerate(lines):
        if any(marker in line for marker in markers):
            stop_idx = i
            break
    if stop_idx is None:
        return None
    last_count: Optional[int] = None
    for line in lines[:stop_idx]:
        m = re.search(r"\[Memory\] notes=(\d+)", line)
        if m:
            last_count = int(m.group(1))
    return last_count


def _verify_stored_overdub_note_span(
    lines: list[str],
    *,
    loop_length_ticks: int,
    overdub_bars: int,
    record_bars: int,
    low_note: int,
    high_note: int,
    midi_channel_1based: int,
    note_on_count: int,
    memory_note_count: Optional[int] = None,
    span_min_ratio: float = DEFAULT_RECORD_NOTE_SPAN_MIN_RATIO,
    grid_step_clocks: int = OVERDUB_GRID_STEP_CLOCKS,
    after_ts: Optional[int] = None,
    before_ts: Optional[int] = None,
) -> dict[str, object]:
    if overdub_bars <= 0 or loop_length_ticks <= 0:
        return {"phase_disabled": True}

    ticks = _extract_sevt_note_on_ticks(
        lines,
        low_note=low_note,
        high_note=high_note,
        midi_channel_1based=midi_channel_1based,
        after_ts=after_ts,
        before_ts=before_ts,
    )
    if grid_step_clocks <= 0:
        grid_step_clocks = OVERDUB_GRID_STEP_CLOCKS
    notes_per_bar = MIDI_CLOCKS_PER_BAR // grid_step_clocks
    expected_note_on_count = max(1, overdub_bars * notes_per_bar - 1)
    step_ticks = grid_step_clocks * TICKS_PER_BAR // MIDI_CLOCKS_PER_BAR
    if len(ticks) < 2:
        return {
            "phase_disabled": False,
            "sevt_missing": len(ticks) == 0,
            "note_on_count": len(ticks),
            "expected_note_on_count": expected_note_on_count,
            "memory_note_count": memory_note_count,
            "count_ok": memory_note_count is not None and memory_note_count >= expected_note_on_count,
            "span_ok": False,
            "bars_match_ok": False,
        }

    first_tick = ticks[0]
    last_tick = ticks[-1]
    span = last_tick - first_tick
    expected_span = max(
        (overdub_bars * notes_per_bar - 1) * step_ticks,
        (note_on_count - 1) * step_ticks,
        (expected_note_on_count - 1) * step_ticks,
    )
    expected_min_span = int(expected_span * span_min_ratio)
    span_ok = span >= expected_min_span and last_tick < loop_length_ticks

    bars_in_loop = loop_length_ticks // TICKS_PER_BAR
    overdub_bars_reached = (last_tick // TICKS_PER_BAR) + 1
    expected_bars = min(overdub_bars, bars_in_loop)
    bars_match_ok = overdub_bars_reached >= max(1, expected_bars - 1)

    if record_bars == overdub_bars:
        revt_ticks = _extract_revt_note_on_ticks(lines)
        if revt_ticks:
            revt_bars_reached = (revt_ticks[-1] // TICKS_PER_BAR) + 1
            bars_match_ok = bars_match_ok and overdub_bars_reached >= max(1, revt_bars_reached - 1)

    count_ok = len(ticks) >= max(1, int(expected_note_on_count * span_min_ratio))
    if memory_note_count is not None:
        count_ok = count_ok and memory_note_count >= max(1, int(expected_note_on_count * span_min_ratio))

    return {
        "phase_disabled": False,
        "sevt_missing": False,
        "note_on_count": len(ticks),
        "expected_note_on_count": expected_note_on_count,
        "memory_note_count": memory_note_count,
        "count_ok": count_ok,
        "first_tick": first_tick,
        "last_tick": last_tick,
        "span_ticks": span,
        "expected_min_span_ticks": expected_min_span,
        "span_ok": span_ok,
        "bars_reached": overdub_bars_reached,
        "expected_bars": expected_bars,
        "bars_match_ok": bars_match_ok,
        "record_bars": record_bars,
        "overdub_bars": overdub_bars,
    }


def _extract_disp_snapshots(lines: list[str], *, after_ts: Optional[int] = None,
                            before_ts: Optional[int] = None) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for line in lines:
        if ",DISP," not in line:
            continue
        parts = line.split(",")
        if len(parts) < 11:
            continue
        try:
            ts = int(parts[1])
            slot = int(parts[3])
            state = parts[4]
            loop_len = int(parts[5])
            epoch_events = int(parts[6])
            visual_notes = int(parts[7])
            frame_notes = int(parts[8])
            buffer_events = int(parts[9])
            published = int(parts[10])
        except ValueError:
            continue
        if after_ts is not None and ts < after_ts:
            continue
        if before_ts is not None and ts > before_ts:
            continue
        rows.append(
            {
                "timestamp": ts,
                "slot": slot,
                "state": state,
                "loop_len": loop_len,
                "epoch_events": epoch_events,
                "visual_notes": visual_notes,
                "frame_notes": frame_notes,
                "buffer_events": buffer_events,
                "published": published,
            }
        )
    return rows


def _first_marker_ts(
    lines: list[str], marker: str, *, after_ts: Optional[int] = None
) -> Optional[int]:
    """First micros timestamp of a human-log marker line, optionally at/after `after_ts`."""
    for index, line in enumerate(lines):
        if marker not in line:
            continue
        ts = _phase_ts_from_marker_line(lines, index)
        if ts is None:
            continue
        if after_ts is not None and ts < after_ts:
            continue
        return ts
    return None


def _last_disp_frame_notes(rows: list[dict[str, object]]) -> Optional[int]:
    for row in reversed(rows):
        if int(row["published"]) != 1:
            continue
        frame_notes = int(row["frame_notes"])
        if frame_notes > 0:
            return frame_notes
    return None


def _peak_disp_frame_notes(rows: list[dict[str, object]]) -> Optional[int]:
    """Steady pre-undo frame: the largest published frame in the window.

    A single overdub session settles to one frame, but after several sessions (or a slow compose)
    the frame in the window can still be ramping up, so the last row understates the content the
    undo must remove (`gus-undo-04`: 144 last vs 176 steady before the undo).
    """
    peak: Optional[int] = None
    for row in rows:
        if int(row["published"]) != 1:
            continue
        frame_notes = int(row["frame_notes"])
        if frame_notes > 0 and (peak is None or frame_notes > peak):
            peak = frame_notes
    return peak


def _verify_undo_redo_display(
    lines: list[str], *, window_us: int = 8_000_000
) -> dict[str, object]:
    """The committed draw-source frame must follow a global undo/redo of a record/overdub entry.

    The display resolves committed notes from `passes`, so an undo that disables the pass must drop
    its rows from the frame, and the redo must bring them back. The stop-oracle only asserted a
    non-empty frame after the overdub stop, so a frame that kept the undone overdub looked green:
    on `captures/content-verify-65` the frame stayed 193 against a record-only committed 180 across
    `Undo` and `Redo` (the sealed capture handoff kept painting the removed pass).
    """
    issues: list[str] = []
    undo_ts = _first_marker_ts(lines, "Undo applied")
    redo_ts = _first_marker_ts(lines, "Redo applied", after_ts=undo_ts)
    result: dict[str, object] = {
        "undo_ts": undo_ts,
        "redo_ts": redo_ts,
        "frame_before_undo": None,
        "frame_after_undo": None,
        "frame_after_redo": None,
        "issues": issues,
    }
    if undo_ts is None or redo_ts is None:
        return result
    frame_before = _peak_disp_frame_notes(_extract_disp_snapshots(lines, before_ts=undo_ts))
    frame_after_undo = _last_disp_frame_notes(
        _extract_disp_snapshots(lines, after_ts=undo_ts, before_ts=redo_ts)
    )
    # With `undo_redo_cycles > 1` the next undo lands inside the window; stop the post-redo sample at
    # it so the comparison is still undo -> redo (`gus-undo-06` ran three cycles).
    next_undo_ts = _first_marker_ts(lines, "Undo applied", after_ts=redo_ts)
    redo_window_end = redo_ts + window_us
    if next_undo_ts is not None and next_undo_ts < redo_window_end:
        redo_window_end = next_undo_ts
    frame_after_redo = _last_disp_frame_notes(
        _extract_disp_snapshots(lines, after_ts=redo_ts, before_ts=redo_window_end)
    )
    result.update(
        frame_before_undo=frame_before,
        frame_after_undo=frame_after_undo,
        frame_after_redo=frame_after_redo,
    )
    if frame_before is not None and frame_after_undo is not None:
        if frame_after_undo >= frame_before:
            issues.append("display_undo_kept_the_overdub")
    if frame_after_undo is not None and frame_after_redo is not None:
        # The redo re-commits the pass the undo removed, so the frame must grow again. Equality
        # across the pair means the display never dropped the rows (the `content-verify-65`
        # regression), even when the pre/post-undo delta happened to be non-zero.
        if frame_after_redo <= frame_after_undo:
            issues.append("display_redo_did_not_restore_the_overdub")
    return result


def _verify_display_snapshots(
    lines: list[str],
    *,
    boundaries: dict[str, Optional[int]],
    loop_length_ticks: int,
    window_us: int = 8_000_000,
) -> dict[str, object]:
    issues: list[str] = []
    overdub_stop_ts = boundaries.get("overdub_stop_ts")
    snapshots_after_overdub: list[dict[str, object]] = []
    snapshots_after_transport_stop: list[dict[str, object]] = []
    transport_stop_ts: Optional[int] = None

    if overdub_stop_ts is not None:
        snapshots_after_overdub = _extract_disp_snapshots(
            lines,
            after_ts=overdub_stop_ts,
            before_ts=overdub_stop_ts + window_us,
        )

    for line in lines:
        if ",ST,Track,PLAYING,STOPPED" not in line:
            continue
        parts = line.split(",")
        if len(parts) < 5:
            continue
        try:
            ts = int(parts[1])
        except ValueError:
            continue
        if overdub_stop_ts is not None and ts < overdub_stop_ts:
            continue
        transport_stop_ts = ts

    if transport_stop_ts is not None:
        snapshots_after_transport_stop = _extract_disp_snapshots(
            lines,
            after_ts=transport_stop_ts,
            before_ts=transport_stop_ts + window_us,
        )

    def _phase_ok(snaps: list[dict[str, object]]) -> bool:
        if loop_length_ticks <= 0:
            return True
        for row in snaps:
            if int(row["loop_len"]) <= 0:
                continue
            if int(row["published"]) != 1:
                continue
            if int(row["frame_notes"]) > 0:
                return True
        return False

    overdub_ok = _phase_ok(snapshots_after_overdub)
    transport_ok = _phase_ok(snapshots_after_transport_stop)

    if overdub_stop_ts is not None and not overdub_ok:
        issues.append("display_empty_after_overdub_stop")
    if transport_stop_ts is not None and not transport_ok:
        issues.append("display_empty_after_transport_stop")

    undo_redo_display = _verify_undo_redo_display(lines, window_us=window_us)
    for issue in undo_redo_display.get("issues", []):
        issues.append(str(issue))

    return {
        "overdub_stop_ts": overdub_stop_ts,
        "transport_stop_ts": transport_stop_ts,
        "snapshots_after_overdub": snapshots_after_overdub[-5:],
        "snapshots_after_transport_stop": snapshots_after_transport_stop[-5:],
        "overdub_ok": overdub_ok,
        "transport_ok": transport_ok,
        "undo_redo": undo_redo_display,
        "issues": issues,
    }


def _extract_wrap_pairs(lines: list[str], *, after_ts: Optional[int] = None) -> list[dict[str, int]]:
    rows: list[dict[str, int]] = []
    for line in lines:
        if ",WRAP," not in line:
            continue
        parts = line.split(",")
        if len(parts) < 7:
            continue
        try:
            ts = int(parts[1])
            on_tick = int(parts[3])
            off_tick = int(parts[4])
            ch = int(parts[5])
            note = int(parts[6])
        except ValueError:
            continue
        if after_ts is not None and ts < after_ts:
            continue
        rows.append(
            {
                "timestamp": ts,
                "on_tick": on_tick,
                "off_tick": off_tick,
                "ch": ch,
                "note": note,
            }
        )
    return rows


def _extract_sevt_events(lines: list[str], *, after_ts: Optional[int] = None) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for line in lines:
        if ",SEVT," not in line:
            continue
        parts = line.split(",")
        if len(parts) < 7:
            continue
        try:
            ts = int(parts[1])
            kind = parts[3]
            tick = int(parts[4])
            ch = int(parts[5])
            note = int(parts[6])
        except ValueError:
            continue
        if after_ts is not None and ts < after_ts:
            continue
        rows.append(
            {
                "timestamp": ts,
                "is_on": kind == "N",
                "tick": tick,
                "ch": ch,
                "note": note,
            }
        )
    return rows


def _verify_overdub_wrap_storage(
    lines: list[str],
    *,
    boundaries: dict[str, Optional[int]],
    loop_length_ticks: int,
    wrap_test_ran: bool,
    wrap_window_ticks: int = TICKS_PER_BAR,
) -> dict[str, object]:
    overdub_stop_ts = boundaries.get("overdub_stop_ts")
    if overdub_stop_ts is None or loop_length_ticks <= 0:
        return {"phase_disabled": True}

    wrap_pairs = _extract_wrap_pairs(lines, after_ts=overdub_stop_ts)
    sevts = _extract_sevt_events(lines, after_ts=overdub_stop_ts)
    if not wrap_test_ran:
        return {
            "phase_disabled": False,
            "wrap_test_ran": False,
            "loop_length_ticks": loop_length_ticks,
            "wrap_pair_count": len(wrap_pairs),
            "sevt_count": len(sevts),
            "pairs_ok": True,
            "wrap_pairs": [],
            "issues": [],
        }

    head_end = min(wrap_window_ticks, loop_length_ticks)
    tail_start = (
        loop_length_ticks - min(wrap_window_ticks, loop_length_ticks)
        if loop_length_ticks > wrap_window_ticks
        else 0
    )
    close_tick = loop_length_ticks - 1

    issues: list[str] = []
    checked_pairs: list[dict[str, object]] = []
    pairs_ok = True

    for pair in wrap_pairs:
        row: dict[str, object] = dict(pair)
        geometry_ok = (
            pair["off_tick"] < head_end
            and pair["on_tick"] >= tail_start
            and pair["on_tick"] < loop_length_ticks
            and pair["off_tick"] < loop_length_ticks
        )
        has_on = any(
            s["is_on"]
            and s["ch"] == pair["ch"]
            and s["note"] == pair["note"]
            and s["tick"] == pair["on_tick"]
            for s in sevts
        )
        has_off = any(
            (not s["is_on"])
            and s["ch"] == pair["ch"]
            and s["note"] == pair["note"]
            and s["tick"] == pair["off_tick"]
            for s in sevts
        )
        synthetic_close = any(
            (not s["is_on"])
            and s["ch"] == pair["ch"]
            and s["note"] == pair["note"]
            and s["tick"] == close_tick
            for s in sevts
        )
        row["geometry_ok"] = geometry_ok
        row["sevt_on_ok"] = has_on
        row["sevt_off_ok"] = has_off
        row["synthetic_loop_end_off"] = synthetic_close
        row_ok = geometry_ok and has_on and has_off and not synthetic_close
        row["ok"] = row_ok
        if not geometry_ok:
            if "overdub_wrap_pair_geometry_bad" not in issues:
                issues.append("overdub_wrap_pair_geometry_bad")
            if pair["on_tick"] >= loop_length_ticks or pair["off_tick"] >= loop_length_ticks:
                issues.append("overdub_wrap_tick_out_of_range")
        if not has_on or not has_off:
            issues.append("overdub_wrap_pair_sevt_missing")
        if synthetic_close:
            issues.append("overdub_wrap_synthetic_loop_end_off")
        if not row_ok:
            pairs_ok = False
        checked_pairs.append(row)

    if wrap_test_ran and not wrap_pairs:
        issues.append("overdub_wrap_test_no_wrap_pair")
        pairs_ok = False

    return {
        "phase_disabled": False,
        "wrap_test_ran": wrap_test_ran,
        "loop_length_ticks": loop_length_ticks,
        "wrap_pair_count": len(wrap_pairs),
        "sevt_count": len(sevts),
        "pairs_ok": pairs_ok and not issues,
        "wrap_pairs": checked_pairs,
        "issues": issues,
    }


def _extract_capture_cleanup_rows(lines: list[str]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for line in lines:
        if ",CLN," not in line:
            continue
        parts = line.strip().split(",")
        if len(parts) < 6 or parts[0] != "#CAP" or parts[2] != "CLN":
            continue
        try:
            ts = int(parts[1])
            phase = parts[3]
            kind = parts[4]
            count = int(parts[5])
        except ValueError:
            continue
        rows.append({"ts": ts, "phase": phase, "kind": kind, "count": count})
    return rows


def _summarize_capture_cleanup_by_phase_kind(
    rows: list[dict[str, object]],
) -> dict[str, dict[str, int]]:
    totals: dict[str, dict[str, int]] = {}
    for row in rows:
        phase = str(row["phase"])
        kind = str(row["kind"])
        totals.setdefault(phase, {})
        totals[phase][kind] = totals[phase].get(kind, 0) + int(row["count"])
    return totals


def _verify_capture_cleanup(
    lines: list[str],
    args: argparse.Namespace,
    per_track_stats: Optional[list[dict[str, object]]] = None,
) -> dict[str, object]:
    rows = _extract_capture_cleanup_rows(lines)
    by_phase_kind = _summarize_capture_cleanup_by_phase_kind(rows)

    dedup_total = sum(phase_totals.get("dedup", 0) for phase_totals in by_phase_kind.values())
    minlen_total = sum(phase_totals.get("minlen", 0) for phase_totals in by_phase_kind.values())
    wrap_synth_total = sum(
        phase_totals.get("wrap_synth", 0) for phase_totals in by_phase_kind.values()
    )

    issues: list[str] = []
    max_dedup = int(getattr(args, "max_capture_dedup_events", 0))
    if dedup_total > max_dedup:
        issues.append("capture_dedup_exceeded")

    max_minlen = getattr(args, "max_capture_minlen_pairs", None)
    if max_minlen is not None and minlen_total > int(max_minlen):
        issues.append("capture_minlen_exceeded")

    reconciliation: list[dict[str, object]] = []
    if per_track_stats:
        track = per_track_stats[0]
        phase_sent = {
            "record": int(track.get("record_notes_sent", 0)),
            "overdub": int(track.get("overdub_notes_sent", 0))
            + int(track.get("second_overdub_notes_sent", 0)),
        }
        for phase, notes_sent in phase_sent.items():
            cleanup = by_phase_kind.get(phase, {})
            reconciliation.append(
                {
                    "phase": phase,
                    "notes_sent": notes_sent,
                    "dedup_events": cleanup.get("dedup", 0),
                    "minlen_pairs": cleanup.get("minlen", 0),
                    "wrap_synth_offs": cleanup.get("wrap_synth", 0),
                }
            )

    return {
        "rows": rows,
        "by_phase_kind": by_phase_kind,
        "dedup_total": dedup_total,
        "minlen_pairs_total": minlen_total,
        "wrap_synth_total": wrap_synth_total,
        "max_dedup_events": max_dedup,
        "max_minlen_pairs": max_minlen,
        "reconciliation": reconciliation,
        "issues": issues,
        "ok": len(issues) == 0,
    }


def _runtime_stats_pass_baseline(
    per_track_stats: list[dict[str, object]],
    args: argparse.Namespace,
) -> bool:
    if not per_track_stats:
        return False
    for row in per_track_stats:
        rec_notes = int(row.get("record_notes_sent", 0) or 0)
        od_notes = int(row.get("overdub_notes_sent", 0) or 0)
        rec_clocks = int(row.get("record_clock_pulses_seen", 0) or 0)
        od_clocks = int(row.get("overdub_clock_pulses_seen", 0) or 0)
        od2_notes = int(row.get("second_overdub_notes_sent", 0) or 0)
        od2_clocks = int(row.get("second_overdub_clock_pulses_seen", 0) or 0)
        if args.record_bars and args.bar_sync_from_midi_clock:
            if getattr(args, "edit_record_fixture", False):
                from host_midi_automation_edit_baseline import EDIT_RECORD_FIXTURE

                expected_record_notes_min = len(EDIT_RECORD_FIXTURE)
            else:
                expected_record_notes_min = max(1, args.record_bars * 16 - 1)
            expected_record_clocks = args.record_bars * MIDI_CLOCKS_PER_BAR
            if rec_clocks <= 0 or rec_notes < expected_record_notes_min or rec_clocks != expected_record_clocks:
                return False
        if (not args.record_only) and args.overdub_bars and args.bar_sync_from_midi_clock:
            expected_overdub_notes_min = _expected_overdub_notes_min(args.overdub_bars, args.overdub_step_clocks)
            expected_overdub_clocks = args.overdub_bars * MIDI_CLOCKS_PER_BAR
            if od_clocks <= 0 or od_notes < expected_overdub_notes_min or od_clocks != expected_overdub_clocks:
                return False
        if getattr(args, "second_overdub_bars", 0) and args.bar_sync_from_midi_clock:
            expected_second_overdub_notes_min = _expected_overdub_notes_min(
                args.second_overdub_bars, args.second_overdub_step_clocks
            )
            expected_second_overdub_clocks = args.second_overdub_bars * MIDI_CLOCKS_PER_BAR
            if (
                od2_clocks <= 0
                or od2_notes < expected_second_overdub_notes_min
                or od2_clocks != expected_second_overdub_clocks
            ):
                return False
    return True



REENTRY_WINDOW_MARKER = "Reentry window open"
REENTRY_RELEASE_MARKER = "Reentry released"


def _human_log_micros(line: str) -> Optional[int]:
    """Device micros from a human log line's `[<seconds>.<ms>]` prefix (millis-based)."""
    match = re.match(r"^\[(\d+)\.(\d{3})\]", line)
    if match is None:
        return None
    return (int(match.group(1)) * 1000 + int(match.group(2))) * 1000


def _marker_micros(lines: list[str], marker: str, *, after_ts: int = 0) -> Optional[int]:
    """First device time at or after `after_ts` on a line containing `marker`, else None."""
    from hitl.serial.protocol import parse_cap_micros

    for line in lines:
        if marker not in line:
            continue
        ts = parse_cap_micros(line)
        if ts is None:
            ts = _human_log_micros(line)
        if ts is not None and ts >= after_ts:
            return ts
    return None


def _await_collector_marker(collector: Any, marker: str, *, baseline: int, timeout_s: float,
                            poll_s: float = 0.002) -> Optional[float]:
    """Host monotonic time when the collector first showed `marker` at or after `baseline`.

    Prefers the collector's cheap single-marker scan: the deferred stop floods the stream, so
    a full `snapshot()` per poll is what made the old anchor wait burn its whole timeout
    (`successor-reentry-18`). Collectors that expose no scan fall back to a bounded snapshot
    walk so a probe degrades instead of silently never seeing the edge.
    """
    deadline = time.monotonic() + max(timeout_s, 0.0)
    find_line = getattr(collector, "find_line", None)
    while True:
        found: Optional[int] = None
        try:
            if callable(find_line):
                found = find_line(marker, after_index=baseline)
            else:
                lines = collector.snapshot()
                found = next(
                    (index for index in range(max(baseline, 0), len(lines))
                     if marker in lines[index]),
                    None,
                )
        except Exception:  # noqa: BLE001 - a collector read must never abort the probe
            found = None
        if found is not None:
            return time.monotonic()
        if time.monotonic() >= deadline:
            return None
        time.sleep(max(poll_s, 0.0))


# A successor stop refused while the predecessor's deferred job still owns the finalization
# resources. Two firmware vintages phrase the same denial differently, and both are the contract:
# the DEC-070 build refuses through `Track::stopOverdubbing`'s reason list (the head job is still
# pending), while the DEC-067 build logged the frozen-role occupancy directly. Accepting only the
# older string made every current-firmware run report `successor_reentry_stop_not_denied` while the
# device log carried the refusal (`captures/successor-ownership-03`).
REENTRY_DENIAL_MARKERS = (
    "Overdub stop refused: stop_job_pending",
    # 2026-10-27 wording: the press is accepted and retained (DEC-078), so naming it a refusal was wrong;
    # the reason list is unchanged.
    "Overdub stop retained (capacity): stop_job_pending",
    "Overdub stop deferred: deferred/frozen admission role is occupied",
)


def _first_marker_micros(lines: list[str], markers: tuple[str, ...], *, after_ts: int = 0) -> Optional[int]:
    """Earliest device time matching any of `markers`, or None."""
    stamps = [ts for marker in markers for ts in _marker_micros_list(lines, marker, after_ts=after_ts)]
    return min(stamps) if stamps else None


def _marker_micros_list(lines: list[str], marker: str, *, after_ts: int = 0) -> list[int]:
    """Every device time at or after `after_ts` on a line containing `marker`."""
    from hitl.serial.protocol import parse_cap_micros

    stamps: list[int] = []
    for line in lines:
        if marker not in line:
            continue
        ts = parse_cap_micros(line)
        if ts is None:
            ts = _human_log_micros(line)
        if ts is not None and ts >= after_ts:
            stamps.append(ts)
    return stamps


def _verify_successor_reentry(
    lines: list[str],
    *,
    requested_delay_ms: int,
    requested_stop_delay_ms: int,
) -> dict[str, object]:
    """Evidence that the successor reentry overlapped its predecessor's deferred job.

    DEC-067 contract, read from the prompt human channel first because the `#CAP` tiers can
    be shed during the deferred stop's flood (`successor-reentry-22` carried neither an
    `ST,Track,PLAYING,OVERDUBBING` row nor any `OVERDUBBING` row at all, while every human
    marker was present):

      * A stop -> ``Reentry window open`` (predecessor owns the frozen role, live role free)
      * B start -> ``Overdubbing started``, before ``Reentry released``  => overlap
      * B quick stop -> a refusal on the prompt channel => the denial, with B still recording and
        no stop edge. Both firmware wordings count: ``Overdub stop refused: stop_job_pending``
        (DEC-070 and later) and the older
        ``Overdub stop deferred: deferred/frozen admission role is occupied`` (DEC-067).
      * ``Reentry released`` -> B's stop admitted afterwards (its own deferred admission, or
        an ``Overdubbing stopped`` line) => the admitted stop

    ``#CAP`` transitions are used when present, but nothing in the verdict depends on them.
    """
    from hitl.serial.protocol import track_transitions

    result: dict[str, object] = {
        "probe_requested": requested_delay_ms > 0,
        "delay_ms": requested_delay_ms,
        "stop_delay_ms": requested_stop_delay_ms,
        "predecessor_stop_ts": None,
        "reentry_window_ts": None,
        "predecessor_ready_ts": None,
        "finalization_released_ts": None,
        "successor_start_ts": None,
        "denied_stop_ts": None,
        "admitted_stop_ts": None,
        "successor_retirement_ts": None,
        "retirement_ok": None,
        "stop_after_successor_ts": None,
        "overlap_ok": None,
        "denied_stop_ok": None,
        "evidence_source": None,
    }
    if requested_delay_ms <= 0:
        return result

    transitions = track_transitions(lines)
    overdub_starts = [ts for ts, edge in transitions if edge == ("PLAYING", "OVERDUBBING")]
    overdub_stop_entries = [
        ts for ts, edge in transitions if edge == ("OVERDUBBING", "OVERDUB_STOPPING")
    ]
    human_starts = _marker_micros_list(lines, "Overdubbing started @ tick")
    evidence_source = "human_markers"
    if len(overdub_starts) >= 2 and overdub_stop_entries:
        starts = overdub_starts
        evidence_source = "cap_transitions"
    else:
        starts = human_starts
    if len(starts) < 2:
        return result

    successor_start_ts = starts[-1]
    predecessor_start_ts = starts[-2]
    window_ts = _marker_micros(lines, REENTRY_WINDOW_MARKER, after_ts=predecessor_start_ts)
    ready_ts = _marker_micros(lines, "ODUB,stop,bridge_ready,", after_ts=predecessor_start_ts)
    released_ts = _marker_micros(lines, REENTRY_RELEASE_MARKER, after_ts=predecessor_start_ts)
    denied_ts = _first_marker_micros(lines, REENTRY_DENIAL_MARKERS, after_ts=successor_start_ts)
    # The predecessor's stop edge: the CAP entry when present, else the window marker (the
    # same admission, logged on the prompt channel).
    earlier_stops = [ts for ts in overdub_stop_entries if ts < successor_start_ts]
    predecessor_stop_ts = earlier_stops[-1] if earlier_stops else window_ts
    finalization_end_ts = released_ts if released_ts is not None else ready_ts
    # B's admitted stop: its own `Reentry window open` admission after the release, an
    # `Overdubbing stopped` line, or the first CAP stop entry after the successor start.
    later_window_markers = [ts for ts in _marker_micros_list(
        lines, REENTRY_WINDOW_MARKER, after_ts=successor_start_ts)
        if finalization_end_ts is None or ts > finalization_end_ts]
    admitted_stop_ts = later_window_markers[0] if later_window_markers else None
    # DEC-068: when the successor's own stop deferred, it must retire on its own edge too --
    # one release marker per retired job, so a second one after that stop proves B's job left
    # the ring (a leaked descriptor never emits it).
    successor_retirement_ts: Optional[int] = None
    retirement_ok: Optional[bool] = None
    if admitted_stop_ts is not None and later_window_markers:
        successor_retirement_ts = next(
            (ts for ts in _marker_micros_list(lines, REENTRY_RELEASE_MARKER,
                                              after_ts=admitted_stop_ts)),
            None,
        )
        retirement_ok = successor_retirement_ts is not None
    if admitted_stop_ts is None:
        admitted_stop_ts = _marker_micros(lines, "Overdubbing stopped", after_ts=successor_start_ts)
    stop_after_successor = next(
        (ts for ts in overdub_stop_entries if ts > successor_start_ts), None
    )
    if admitted_stop_ts is None:
        admitted_stop_ts = stop_after_successor

    overlap_ok: Optional[bool] = None
    if finalization_end_ts is not None:
        overlap_ok = successor_start_ts < finalization_end_ts
    elif window_ts is not None:
        # Supersession can retire the predecessor without a bridge/release row.
        overlap_ok = successor_start_ts >= window_ts
    denied_stop_ok: Optional[bool] = None
    if requested_stop_delay_ms > 0:
        admitted_after_release = (
            admitted_stop_ts is None or finalization_end_ts is None
            or admitted_stop_ts > finalization_end_ts
        )
        denied_stop_ok = bool(denied_ts is not None) and admitted_after_release
    result.update(
        {
            "predecessor_stop_ts": predecessor_stop_ts,
            "reentry_window_ts": window_ts,
            "predecessor_ready_ts": ready_ts,
            "finalization_released_ts": released_ts,
            "successor_start_ts": successor_start_ts,
            "denied_stop_ts": denied_ts,
            "admitted_stop_ts": admitted_stop_ts,
            "successor_retirement_ts": successor_retirement_ts,
            "retirement_ok": retirement_ok,
            "successor_start_delay_ms": (
                None if predecessor_stop_ts is None
                else (successor_start_ts - predecessor_stop_ts) / 1000.0
            ),
            "successor_start_before_release_ms": (
                None if finalization_end_ts is None
                else (finalization_end_ts - successor_start_ts) / 1000.0
            ),
            "stop_after_successor_ts": stop_after_successor,
            "overlap_ok": overlap_ok,
            "denied_stop_ok": denied_stop_ok,
            "evidence_source": evidence_source,
        }
    )
    return result


def _probe_press_delays(
    *,
    probe_delay_ms: int,
    press_ms: int,
    stop_delay_ms: int,
) -> tuple[int, int]:
    """Delay of the successor press from the go-ahead line, and the denial delay after it.

    The device reads the two probe presses as separate short presses only when the second
    lands after its gesture window, which closes ``press_ms + 300`` ms after the stop press
    starts; a press inside it is a double press. The requested delay therefore has a floor.
    """
    successor_delay_ms = max(int(probe_delay_ms), int(press_ms) + 380)
    denial_delay_ms = max(int(stop_delay_ms), 0)
    return successor_delay_ms, denial_delay_ms


def _spawn_probe_press(
    *,
    midi_out: str,
    note: int,
    channel_1based: int,
    press_ms: int,
    successor_delay_ms: int,
    denial_delay_ms: int,
) -> Optional[subprocess.Popen]:
    """Start the press helper (stdin-triggered), or return None.

    Returns ``None`` when the helper cannot start (or no port name is known); the caller then
    falls back to pressing from this process, which is late under the deferred stop's serial
    flood but still exercises the interaction.
    """
    if not midi_out:
        return None
    helper_path = Path(__file__).resolve().parents[1] / "hitl" / "probe_press.py"
    command = [
        sys.executable,
        str(helper_path),
        "--midi-out",
        midi_out,
        "--note",
        str(int(note)),
        "--channel",
        str(int(channel_1based)),
        "--press-ms",
        str(int(press_ms)),
        "--successor-delay-ms",
        str(int(successor_delay_ms)),
    ]
    if denial_delay_ms > 0:
        command += ["--denial-delay-ms", str(int(denial_delay_ms))]
    try:
        return subprocess.Popen(
            command,
            cwd=str(Path(__file__).resolve().parents[2]),
            stdin=subprocess.PIPE,
            text=True,
        )
    except OSError as exc:  # noqa: BLE001 - a helper failure must degrade, not abort
        print(f"[warn] successor reentry press helper did not start: {exc}")
        return None
#: The per-track row keys that carry each phase's streamer-declared first-note intent. One constant
#: serves the writer (`run()`) and the reader (`_first_note_intents`) so a rename on either side
#: cannot silently degrade every phase to `run_default`.
#: cannot silently degrade every phase to `run_default`.
FIRST_NOTE_INTENT_ROW_KEYS: dict[str, str] = {
    "record": "record_first_note_intent_clocks",
    "overdub": "overdub_first_note_intent_clocks",
    "second_overdub": "second_overdub_first_note_intent_clocks",
}


@dataclass(frozen=True)
class FirstNoteIntent:
    """Where one phase's first note was *meant* to sound, and which owner said so."""

    clocks: int
    #: ``"streamer"`` when the stream shape that actually ran declared its own placement, and
    #: ``"run_default"`` when it declares nothing (the occupy/wrap fallbacks) so the run's own
    #: ``--*start-delay-bars/beats`` is the only statement of intent. Never inferred from the
    #: measured offset: that is exactly how real lateness would be folded into intent.
    source: str


def _declared_intent_clocks(value: Any) -> int:
    """A streamer's declared first-note intent in clocks, or ``-1`` when it declared none."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return -1


def _agreed_declared_intent(per_track_stats: Optional[list[dict[str, object]]], key: str) -> int:
    """One phase's declaration across the run's tracks, or ``-1`` when they do not agree.

    All the tracks of a run normally stream the same shape, so they declare the same placement and
    the value is unambiguous. When they disagree -- or any row declares nothing -- the row that
    owns the verified phase window cannot be identified from the rows alone (the layered
    `verify/capture.py` path passes no `phase_after_index` at all), so the answer falls back to the
    run-declared delay instead of subtracting another track's placement.
    """
    declared = {_declared_intent_clocks(row.get(key)) for row in (per_track_stats or [])}
    if len(declared) != 1:
        return -1
    return next(iter(declared))


def _first_note_intents(
    *,
    args: argparse.Namespace,
    per_track_stats: Optional[list[dict[str, object]]] = None,
) -> dict[str, FirstNoteIntent]:
    """The per-phase first-note intent the verification subtracts from the measured offset.

    The streamer that ran owns the declaration (`first_note_intent_clocks` in its own timing
    evidence, carried into `per_track_stats` under `FIRST_NOTE_INTENT_ROW_KEYS`), which is the whole
    point: a generator that emits its first note a step into the bar describes *that* placement
    instead of leaving the verifier to guess from the CLI. A phase whose streamer declares nothing --
    or whose tracks disagree -- keeps the run's own declared delay, which is what the verifier used
    before the declaration existed.
    """
    keys = (
        ("record", 0, 0),
        (
            "overdub",
            int(getattr(args, "overdub_start_delay_bars", 0) or 0),
            int(getattr(args, "overdub_start_delay_beats", 0) or 0),
        ),
        (
            "second_overdub",
            int(getattr(args, "second_overdub_start_delay_bars", 0) or 0),
            int(getattr(args, "second_overdub_start_delay_beats", 0) or 0),
        ),
    )
    intents: dict[str, FirstNoteIntent] = {}
    for phase, delay_bars, delay_beats in keys:
        declared = _agreed_declared_intent(per_track_stats, FIRST_NOTE_INTENT_ROW_KEYS[phase])
        if declared < 0:
            intents[phase] = FirstNoteIntent(
                clocks=_phase_start_delay_clocks(delay_bars=delay_bars, delay_beats=delay_beats),
                source="run_default",
            )
        else:
            intents[phase] = FirstNoteIntent(clocks=declared, source="streamer")
    return intents


def _build_serial_verification(
    lines: list[str],
    args: argparse.Namespace,
    *,
    per_track_stats: Optional[list[dict[str, object]]] = None,
    phase_after_index: Optional[int] = None,
    first_note_intent_clocks: Optional[Mapping[str, FirstNoteIntent]] = None,
) -> dict[str, object]:
    first_note_intents = first_note_intent_clocks or _first_note_intents(
        args=args, per_track_stats=per_track_stats
    )
    record_only = bool(getattr(args, "record_only", False))
    phase_report = _extract_phase_sessions(
        lines, after_index=phase_after_index, midi_channel_1based=getattr(args, 'midi_channel', None))
    boundaries = phase_report.boundaries()
    record_stop_stage_rows = _extract_record_stop_stage_rows(lines)
    record_stop_stage_trace = _summarize_record_stop_stages(record_stop_stage_rows)
    persistence_rows = _extract_persistence_rows(lines)
    persistence_handoff = _summarize_persistence_handoff(
        persistence_rows,
        record_stop_ts=boundaries.get("record_stop_ts"),
        lines=lines,
    )
    deferred_persist_nonblocking = summarize_deferred_persist_nonblocking(
        lines,
        record_stop_ts=boundaries.get("record_stop_ts"),
    )
    deferred_persist_large_loop_bounds = summarize_deferred_persist_large_loop_bounds(
        lines,
        record_stop_ts=boundaries.get("record_stop_ts"),
    )
    midi_boundary_timing = summarize_midi_boundary_timing(
        lines,
        after_index=phase_report.after_index,
        repo_root=Path(__file__).resolve().parents[2],
    )
    is_long_record_run = bool(args.record_bars and args.record_bars >= args.long_run_bar_threshold)
    ram2_headroom = _summarize_ram2_headroom(record_stop_stage_rows, persistence_rows)
    record_stop_ram2_floor = _verify_record_stop_ram2_floor(
        record_stop_stage_rows,
        floor_bytes=args.record_stop_min_free_ram2_bytes,
        warn_bytes=args.record_stop_min_free_ram2_warn_bytes,
        enabled=is_long_record_run,
    )
    long_run_persistence_result = _verify_long_run_persistence_result(
        persistence_handoff,
        enabled=is_long_record_run,
    )
    record = _verify_phase_note_pairs(
        lines,
        midi_channel_1based=args.midi_channel,
        phase_start_ts=boundaries["record_start_ts"],
        phase_stop_ts=boundaries["record_stop_ts"],
        low_note=args.record_low_note,
        high_note=args.record_high_note,
    )
    if record_only:
        overdub = {
            "phase_disabled": True,
            "phase_missing": False,
            "note_on_count": 0,
            "note_off_count": 0,
            "unmatched_open_notes": 0,
            "out_of_range_count": 0,
            "sequence_mismatch_count": 0,
            "out_of_range_examples": [],
            "sequence_examples": [],
        }
    else:
        overdub = _verify_phase_note_pairs(
            lines,
            midi_channel_1based=args.midi_channel,
            phase_start_ts=boundaries["overdub_start_ts"],
            phase_stop_ts=boundaries["overdub_stop_ts"],
            low_note=args.overdub_low_note,
            high_note=args.overdub_high_note,
        )
    recs_lengths = extract_recs_stop_lengths(lines)
    if not recs_lengths:
        recs_lengths = _extract_recs_lengths_from_human_logs(lines)
    # Score the take that belongs to the record phase; a later stray take is a different leg.
    recs_lengths = _scope_recs_lengths_to_phase(
        recs_lengths, boundaries.get("record_start_ts"), boundaries.get("record_stop_ts")
    )
    record_loop_length: Optional[dict[str, object]] = None
    record_note_span: Optional[dict[str, object]] = None
    stored_record_grid: Optional[dict[str, object]] = None
    if args.record_bars and args.bar_sync_from_midi_clock:
        record_loop_length = _verify_record_loop_length(
            recs_lengths,
            record_bars=args.record_bars,
            proxy_timed=getattr(args, "transport_timing_source", "") == "wall_clock_proxy",
        )
        record_note_span = _verify_record_note_span(
            recs_lengths,
            record_bars=args.record_bars,
            note_on_count=int(record["note_on_count"]),
        )
        stored_record_grid = _verify_stored_record_note_grid(lines)
    record_first_note_offset = _extract_first_note_offset(
        lines,
        midi_channel_1based=args.midi_channel,
        phase_start_ts=boundaries["record_start_ts"],
        phase_stop_ts=boundaries["record_stop_ts"],
        fallback_bpm=args.tempo_bpm,
        phase_start_delay_clocks=first_note_intents["record"].clocks,
    )
    record_first_note_offset["intent_source"] = first_note_intents["record"].source
    if record_only:
        overdub_first_note_offset = {
            "offset_us": None,
            "offset_ms": None,
            "offset_clocks": None,
            "phase_missing": True,
        }
    else:
        overdub_first_note_offset = _extract_first_note_offset(
            lines,
            midi_channel_1based=args.midi_channel,
            phase_start_ts=boundaries["overdub_start_ts"],
            phase_stop_ts=boundaries["overdub_stop_ts"],
            fallback_bpm=args.tempo_bpm,
            phase_start_delay_clocks=first_note_intents["overdub"].clocks,
        )
        overdub_first_note_offset["intent_source"] = first_note_intents["overdub"].source
    issues: list[str] = []
    timing_warnings: list[str] = []
    # TEMPORARY (2026-09-16): the stored-MIDI (SEVT) dump is not reliably armed by
    # the canonical base flow. Bugfix #2 (an ineligible queue call no longer cancels
    # a pending dump) is landed, but the transport-stop arming path (#1) is frozen
    # pending a device rerun. Until the canonical flow deterministically emits SEVT
    # and that is device-verified, a missing SEVT dump must not by itself turn an
    # otherwise valid run into INCONCLUSIVE_CAPTURE. See CURRENT_WORK.
    # Set to True (and remove this block) when the rerun is deterministic.
    sevt_gate_required = False
    advisory_issues: list[str] = []
    if record["phase_missing"] or (not record_only and overdub["phase_missing"]):
        issues.append("missing_phase_boundaries")
    if record["unmatched_open_notes"] > 0 and not getattr(args, "occupy_paint_pattern", False):
        issues.append("record_unmatched_open_notes")
    if not record_only and overdub["unmatched_open_notes"] > 0:
        issues.append("overdub_unmatched_open_notes")
    if record["out_of_range_count"] > 0:
        issues.append("record_out_of_range_notes")
    if not record_only and overdub["out_of_range_count"] > 0:
        issues.append("overdub_out_of_range_notes")
    record_offset_clocks = record_first_note_offset.get("capture_latency_clocks")
    if record_offset_clocks is None:
        record_offset_clocks = record_first_note_offset["offset_clocks"]
    overdub_offset_clocks = overdub_first_note_offset.get("capture_latency_clocks")
    if overdub_offset_clocks is None:
        overdub_offset_clocks = overdub_first_note_offset["offset_clocks"]
    if record_offset_clocks is None:
        issues.append("record_first_note_missing")
    elif record_offset_clocks > args.record_first_note_max_clocks:
        # Advisory only: host stream anchors on transport press + 300ms debounce
        # while verify anchors on ST→RECORDING; skew routinely exceeds 12 clocks.
        timing_warnings.append("record_first_note_too_late")
    if not record_only:
        overdub_latency_max = args.overdub_first_note_max_clocks
        # Serial #CAP ST vs MI,U skew can add a few clocks after grid-delay subtraction.
        if any(",BAR," in line or ",DFRAME," in line for line in lines):
            overdub_latency_max += 4
        if overdub_offset_clocks is None:
            issues.append("overdub_first_note_missing")
        elif overdub_offset_clocks > overdub_latency_max:
            timing_warnings.append("overdub_first_note_too_late")
    if record_loop_length is not None:
        if record_loop_length.get("recs_missing"):
            if "record_recs_missing" not in issues:
                issues.append("record_recs_missing")
        elif not record_loop_length.get("final_length_ok", False):
            issues.append("record_loop_length_mismatch")
        elif record_loop_length.get("proxy_only_slop"):
            timing_warnings.append(
                "record_loop_length_proxy_timed:"
                f"{record_loop_length.get('actual_final_length')}/"
                f"{record_loop_length.get('expected_final_length')}"
            )
    if record_note_span is not None:
        if record_note_span.get("recs_missing"):
            if "record_recs_missing" not in issues:
                issues.append("record_recs_missing")
        elif not record_note_span.get("raw_span_ok", False) and not getattr(
            args, "occupy_paint_pattern", False
        ):
            issues.append("record_note_span_too_short")
    if stored_record_grid is not None and not record_only:
        if stored_record_grid.get("revt_missing") and not getattr(
            args, "occupy_paint_pattern", False
        ):
            issues.append("record_stored_revt_missing")
        elif not stored_record_grid.get("grid_ok", False) and not getattr(
            args, "occupy_paint_pattern", False
        ):
            issues.append("record_stored_note_grid_bad")
    first_missing_stage = record_stop_stage_trace.get("first_missing_stage")
    if first_missing_stage is not None:
        trailing_save_request = (
            first_missing_stage == "save_request"
            and not persistence_handoff.get("phase_disabled")
            and persistence_handoff.get("result_ok")
        )
        if not trailing_save_request:
            issues.append(f"record_stop_stage_missing:{first_missing_stage}")
    if not persistence_handoff.get("phase_disabled"):
        persistence_missing_stage = persistence_handoff.get("first_missing_stage")
        from hitl.deferred_save_idle import persistence_drain_stuck_in_suffix

        if persistence_missing_stage is not None:
            if persistence_drain_stuck_in_suffix(lines):
                # Drain stuck aborts sync save; missing PERS result is expected and
                # must not fail membership/base validation when clear ignored drain.
                timing_warnings.append(
                    f"persistence_stage_missing:{persistence_missing_stage}"
                )
            else:
                issues.append(f"persistence_stage_missing:{persistence_missing_stage}")
        elif not persistence_handoff.get("result_ok", False):
            if persistence_drain_stuck_in_suffix(lines):
                timing_warnings.append("persistence_result_failed")
            else:
                issues.append("persistence_result_failed")
        issues.extend(deferred_persist_nonblocking_issues(deferred_persist_nonblocking))
        issues.extend(
            deferred_persist_large_loop_bounds_issues(deferred_persist_large_loop_bounds)
        )
    issues.extend(midi_boundary_timing_issues(midi_boundary_timing))
    # RC-MEM-7: Tier-A text displaced by newer Tier-A text is the ring's documented behaviour at
    # long run length -- the newest timing windows are kept -- so it degrades the trace rather
    # than invalidating the session. Surface it as an advisory so a reader can down-weight the
    # timing verdict instead of reading a clean pass, and keep it out of `issues` on purpose.
    if midi_boundary_timing.get("tier_a_degraded"):
        timing_warnings.append(
            "capture_tier_a_evicted:{}".format(
                int(midi_boundary_timing.get("tier_a_evicted_count", 0) or 0)
            )
        )
    if not record_stop_ram2_floor.get("phase_disabled", True):
        if record_stop_ram2_floor.get("record_stop_row_missing", False):
            issues.append("record_stop_ram2_heap_missing")
        elif int(record_stop_ram2_floor.get("floor_bytes", 0)) > 0 and not record_stop_ram2_floor.get(
            "floor_ok", False
        ):
            issues.append("record_stop_ram2_heap_below_floor")
    if not long_run_persistence_result.get("phase_disabled", True):
        if not long_run_persistence_result.get("result_present", False):
            issues.append("long_run_persistence_result_missing")
        elif not long_run_persistence_result.get("result_ok", False):
            issues.append("long_run_persistence_result_failed")
    overdub_wrap_storage: Optional[dict[str, object]] = None
    stored_overdub_span: Optional[dict[str, object]] = None
    loop_length_ticks = 0
    if record_loop_length and record_loop_length.get("actual_final_length") is not None:
        loop_length_ticks = int(record_loop_length["actual_final_length"])
    if (not record_only) and loop_length_ticks > 0 and args.overdub_bars and args.bar_sync_from_midi_clock:
        memory_note_count = _extract_overdub_memory_note_count(
            lines, overdub_stop_ts=boundaries.get("overdub_stop_ts")
        )
        stored_overdub_span = _verify_stored_overdub_note_span(
            lines,
            loop_length_ticks=loop_length_ticks,
            overdub_bars=args.overdub_bars,
            record_bars=args.record_bars or 0,
            low_note=args.overdub_low_note,
            high_note=args.overdub_high_note,
            midi_channel_1based=args.midi_channel,
            note_on_count=int(overdub["note_on_count"]),
            memory_note_count=memory_note_count,
            grid_step_clocks=args.overdub_step_clocks,
        )
    if (not record_only) and loop_length_ticks > 0:
        overdub_wrap_storage = _verify_overdub_wrap_storage(
            lines,
            boundaries=boundaries,
            loop_length_ticks=loop_length_ticks,
            wrap_test_ran=bool(getattr(args, "overdub_wrap_note_off_test", False)),
        )
        if not overdub_wrap_storage.get("phase_disabled"):
            for issue in overdub_wrap_storage.get("issues", []):
                if issue not in issues:
                    issues.append(str(issue))
    if stored_overdub_span is not None and not stored_overdub_span.get("phase_disabled"):
        if not getattr(args, "occupy_paint_pattern", False):
            if stored_overdub_span.get("sevt_missing"):
                if sevt_gate_required:
                    issues.append("overdub_stored_sevt_missing")
                else:
                    advisory_issues.append("overdub_stored_sevt_missing")
            elif not stored_overdub_span.get("count_ok", False):
                issues.append("overdub_stored_count_short")
            elif not stored_overdub_span.get("span_ok", False):
                issues.append("overdub_stored_span_too_short")
            elif not stored_overdub_span.get("bars_match_ok", False):
                issues.append("overdub_stored_bars_short")

    second_overdub: Optional[dict[str, object]] = None
    second_overdub_first_note_offset: Optional[dict[str, object]] = None
    stored_second_overdub_span: Optional[dict[str, object]] = None
    if (not record_only) and getattr(args, "second_overdub_bars", 0) and args.bar_sync_from_midi_clock:
        second_overdub = _verify_phase_note_pairs(
            lines,
            midi_channel_1based=args.midi_channel,
            phase_start_ts=boundaries.get("second_overdub_start_ts"),
            phase_stop_ts=boundaries.get("second_overdub_stop_ts"),
            low_note=args.second_overdub_low_note,
            high_note=args.second_overdub_high_note,
        )
        second_overdub_first_note_offset = _extract_first_note_offset(
            lines,
            midi_channel_1based=args.midi_channel,
            phase_start_ts=boundaries.get("second_overdub_start_ts"),
            phase_stop_ts=boundaries.get("second_overdub_stop_ts"),
            fallback_bpm=args.tempo_bpm,
            phase_start_delay_clocks=first_note_intents["second_overdub"].clocks,
        )
        second_overdub_first_note_offset["intent_source"] = first_note_intents[
            "second_overdub"
        ].source
        if second_overdub.get("phase_missing"):
            issues.append("second_overdub_missing_phase_boundaries")
        if int(second_overdub.get("unmatched_open_notes", 0)) > 0 and not getattr(
            args, "occupy_paint_pattern", False
        ):
            issues.append("second_overdub_unmatched_open_notes")
        if int(second_overdub.get("out_of_range_count", 0)) > 0:
            issues.append("second_overdub_out_of_range_notes")
        second_offset_clocks = second_overdub_first_note_offset.get("capture_latency_clocks")
        if second_offset_clocks is None:
            second_offset_clocks = second_overdub_first_note_offset.get("offset_clocks")
        if second_offset_clocks is None:
            issues.append("second_overdub_first_note_missing")
        elif second_offset_clocks > args.overdub_first_note_max_clocks:
            timing_warnings.append("second_overdub_first_note_too_late")
        if loop_length_ticks > 0:
            memory_note_count = _extract_overdub_memory_note_count(
                lines, overdub_stop_ts=boundaries.get("second_overdub_stop_ts")
            )
            stored_second_overdub_span = _verify_stored_overdub_note_span(
                lines,
                loop_length_ticks=loop_length_ticks,
                overdub_bars=args.second_overdub_bars,
                record_bars=args.record_bars or 0,
                low_note=args.second_overdub_low_note,
                high_note=args.second_overdub_high_note,
                midi_channel_1based=args.midi_channel,
                note_on_count=int(second_overdub.get("note_on_count", 0)),
                memory_note_count=memory_note_count,
                grid_step_clocks=args.second_overdub_step_clocks,
            )
            if (
                stored_second_overdub_span is not None
                and not stored_second_overdub_span.get("phase_disabled")
                and not getattr(args, "occupy_paint_pattern", False)
            ):
                if stored_second_overdub_span.get("sevt_missing"):
                    if sevt_gate_required:
                        issues.append("second_overdub_stored_sevt_missing")
                    else:
                        advisory_issues.append("second_overdub_stored_sevt_missing")
                elif not stored_second_overdub_span.get("count_ok", False):
                    issues.append("second_overdub_stored_count_short")
                elif not stored_second_overdub_span.get("span_ok", False):
                    issues.append("second_overdub_stored_span_too_short")
                elif not stored_second_overdub_span.get("bars_match_ok", False):
                    issues.append("second_overdub_stored_bars_short")
    successor_reentry = _verify_successor_reentry(
        lines,
        requested_delay_ms=int(getattr(args, "successor_reentry_delay_ms", 0) or 0),
        requested_stop_delay_ms=int(getattr(args, "successor_reentry_stop_delay_ms", 0) or 0),
    )
    if successor_reentry.get("probe_requested"):
        if not successor_reentry.get("overlap_ok"):
            issues.append("successor_reentry_not_overlapping")
        if (
            int(successor_reentry.get("stop_delay_ms") or 0) > 0
            and successor_reentry.get("denied_stop_ok") is False
        ):
            issues.append("successor_reentry_stop_not_denied")
    display_verification: Optional[dict[str, object]] = None
    if not record_only and loop_length_ticks > 0:
        display_verification = _verify_display_snapshots(
            lines,
            boundaries=boundaries,
            loop_length_ticks=loop_length_ticks,
        )
        for issue in display_verification.get("issues", []):
            if issue not in issues:
                issues.append(str(issue))
    cap_sparse = _serial_capture_sparse_for_verification(lines)
    runtime_ok = _runtime_stats_pass_baseline(per_track_stats or [], args)
    verification_mode = "cap_full"
    if cap_sparse:
        verification_mode = "runtime_human_log"
        # Sparse capture stays inconclusive. Do not drop CAP-only issues to fake a pass.
    return {
        "boundaries": boundaries,
        "phase_sessions": {
            "after_index": phase_report.after_index,
            "ambiguities": [str(item) for item in phase_report.ambiguities],
            "diagnostics": list(phase_report.diagnostics),
        },
        "record_phase": record,
        "overdub_phase": overdub,
        "successor_reentry": successor_reentry,
        "record_loop_length": record_loop_length,
        "record_note_span": record_note_span,
        "stored_record_grid": stored_record_grid,
        "record_stop_stage_trace": record_stop_stage_trace,
        "persistence_handoff": persistence_handoff,
        "deferred_persist_nonblocking": deferred_persist_nonblocking,
        "deferred_persist_large_loop_bounds": deferred_persist_large_loop_bounds,
        "midi_boundary_timing": midi_boundary_timing,
        "ram2_headroom": ram2_headroom,
        "record_stop_ram2_floor": record_stop_ram2_floor,
        "long_run_persistence_result": long_run_persistence_result,
        "overdub_wrap_storage": overdub_wrap_storage,
        "stored_overdub_span": stored_overdub_span,
        "display_verification": display_verification,
        "record_first_note_offset": record_first_note_offset,
        "overdub_first_note_offset": overdub_first_note_offset,
        "second_overdub_phase": second_overdub,
        "second_overdub_first_note_offset": second_overdub_first_note_offset,
        "stored_second_overdub_span": stored_second_overdub_span,
        "recs_lengths": recs_lengths,
        "verification_mode": verification_mode,
        "cap_sparse": cap_sparse,
        "runtime_stats_ok": runtime_ok,
        "issues": issues,
        "advisory_issues": advisory_issues,
        "timing_warnings": timing_warnings,
        "ok": len(issues) == 0 and not cap_sparse,
    }


# Removed with the setup wait: the clear no longer waits for deferred-save idle (see
# `_prepare_deferred_save_before_clear`). Kept as a named constant so the intent -- and the measured
# reason the wait was dropped -- is not silently reintroduced.


def _expected_overdub_notes_min(overdub_bars: int, step_clocks: int) -> int:
    if overdub_bars <= 0 or step_clocks <= 0:
        return 0
    notes_per_bar = MIDI_CLOCKS_PER_BAR // step_clocks
    return max(1, overdub_bars * notes_per_bar - 1)


# The markers that end the *preceding* pass, and the receipts that say its deferred stop has
# finished publishing/retiring. A successor start is only admitted after the receipt; pressing
# before it is not a late start but a different gesture, so a missing receipt refuses the leg
# (see `_await_successor_start_receipt`).
SUCCESSOR_PREDECESSOR_STOP_MARKERS: tuple[str, ...] = (
    "Recording stopped",
    "Reentry window open",
)
SUCCESSOR_ADMISSION_RECEIPT_MARKERS: tuple[str, ...] = (
    "Record pass undo reset for slot",
    "Reentry released slot=",
    "PERS,result,",
)


def _await_successor_start_receipt(
    serial_collector: Optional[Any],
    *,
    timeout_s: float,
    abort: Optional[RunAbort] = None,
    pass_label: str = "overdub",
) -> Optional[str]:
    """Wait for the preceding stop's completion receipt before pressing a successor start.

    A successor start is admitted only once the deferred stop has published and retired. Pressing
    while the stop is still finalizing is consumed with no diagnostic and no state change:
    `captures/s4f22-base-device-11` pressed Record/Overdub 1.007 s after the Record stop, the
    device's `Record pass undo reset for slot 0` landed 89 ms *after* that press, and
    `PLAYING->OVERDUBBING` never happened -- the run aborted with "overdub transition not
    confirmed", no overdub was ever recorded, and every overdub assertion was therefore empty.
    The order that works is in `captures/s4f22-base-device-05`: stop 34.747 ->
    `Record pass undo reset` 35.746 -> `Overdubbing started` 35.996.

    The readiness is read from the device's own log, so this replaces a modelled delay with the
    device's evidence. A receipt that never arrives is a bounded **refusal**: pressing without it
    does not surface as a transition failure, it produces a *different* gesture. Measured
    (`captures/s4f22-step8-e2`): the intended record leg completed correctly at two bars
    (`length=2304`), the overdub-start phase then pressed transport with the track STOPPED after
    this wait timed out, and that press started an empty-slot capture -- a second, unplanned
    one-bar take (`length=768`) which the verifier then scored as the record leg. Returns the
    receipt marker, or ``None`` when the caller must not press.
    """
    if serial_collector is None:
        return None
    deadline = time.monotonic() + max(timeout_s, 0.0)
    while True:
        lines = serial_collector.snapshot()
        stop_index = -1
        for index, line in enumerate(lines):
            if any(marker in line for marker in SUCCESSOR_PREDECESSOR_STOP_MARKERS):
                stop_index = index
        receipt: Optional[str] = None
        receipt_index = -1
        for index, line in enumerate(lines):
            if index <= stop_index:
                continue
            for marker in SUCCESSOR_ADMISSION_RECEIPT_MARKERS:
                if marker in line:
                    receipt = marker
                    receipt_index = index
        if receipt_index > stop_index:
            print(f"[info] {pass_label} start admitted after stop receipt: {receipt!r}")
            return receipt
        abort_reason = abort.check() if abort is not None else None
        if abort_reason is not None:
            # Name the abort, do not claim the receipt. This branch used to return silently, so the caller
            # reported "no predecessor stop-completion receipt" for a run that its own abort had already ended
            # -- and the receipt was often *in* the capture. That misdirection cost a session's investigation
            # (`captures/s4b9-cross-track-10`: `RING,shed` dropped the record evidence, which set
            # `SERIAL_INCOMPLETE`, which ended the run before the receipt was ever considered).
            print(
                f"[error] {pass_label} start refused: the run already ended ({abort_reason}); the "
                "stop-completion receipt was not the decider."
            )
            return None
        if time.monotonic() >= deadline:
            print(
                f"[error] {pass_label} start refused: no stop-completion receipt within "
                f"{timeout_s:.1f}s. A press here is not a late start -- with the track stopped it "
                "starts a new capture (captures/s4f22-step8-e2). Waiting is the safe action."
            )
            return None
        time.sleep(0.02)


def _successor_start_proved_absent(lines: list[str], baseline: int) -> bool:
    """True when a successor start press can be shown to have produced nothing.

    A start press on a PLAYING track is proven lost when the track is still PLAYING, **and** when
    the device produced no state row at all after the press -- that second shape is the common one
    on this path, and treating it as "not disproved" ended the request after a single press with
    `EVIDENCE_UNAVAILABLE / timeout_without_disproof` and `retries=0`
    (`captures/s4f22-base-device-12`: the second overdub start never reached the device, so
    `PLAYING->OVERDUBBING` was never issued a second time and the run aborted with no overdub).

    `request_state_transition` only consults this **after** its confirmation poll, so a press that
    did land is confirmed first and is never re-pressed; the retry is bounded by `max_retries`.
    """
    latest = _latest_track_state(lines, after_index=baseline)
    return latest in (None, "PLAYING")


def _run_overdub_pass(
    idx: int,
    out_port: mido.ports.BaseOutput,
    in_port: mido.ports.BaseInput,
    serial_collector: Optional[Any],
    abort: Optional[RunAbort],
    args: argparse.Namespace,
    *,
    overdub_bars: int,
    low_note: int,
    high_note: int,
    step_clocks: int,
    gate_clocks: int,
    phase_start_delay_bars: int,
    phase_start_delay_beats: int,
    pass_label: str,
    seconds_per_bar: float,
    clock: Optional[Any] = None,
    master: Optional[Any] = None,
) -> tuple[Optional[str], int, int, int, dict[str, float], bool]:
    """Start overdub, stream pattern, stop overdub.

    ``clock``/``master`` are the run's single clock source, handed to the note streamer so this
    phase is timed from a clock (device grid or host drive) instead of the wall-clock proxy.
    """

    print(f"[track {_user_track_number(idx)}] {pass_label} start")
    reached_overdub = serial_collector is None
    if serial_collector is not None:
        timeout_s = args.state_sync_timeout_ms / 1000.0
        # Do not press into the predecessor's finalization window: the successor start is only
        # admitted once that stop has published/retired, and a press without that receipt is not a
        # late start -- it is a different gesture (a new capture when the track is stopped). A
        # missing receipt therefore refuses the leg by name instead of pressing.
        successor_receipt = _await_successor_start_receipt(
            serial_collector,
            timeout_s=max(timeout_s, 3.0),
            abort=abort,
            pass_label=pass_label,
        )
        if successor_receipt is None:
            return (
                f"{pass_label} start refused: no predecessor stop-completion receipt",
                0,
                0,
                0,
                {},
                False,
            )
        od_start = request_state_transition(
            snapshot=serial_collector.snapshot,
            requested="OVERDUBBING",
            already_satisfied=lambda lines, _baseline: _latest_track_state(lines) == "OVERDUBBING",
            confirmed=lambda lines, baseline: _serial_has_overdubbing_after(
                lines, after_index=baseline
            ),
            disproved=lambda lines, baseline: _successor_start_proved_absent(lines, baseline),
            send_request=lambda: _send_short_press(
                out_port,
                note=RECORD_BUTTON_NOTE,
                channel_1based=CONTROL_CHANNEL_1BASED,
                press_ms=args.press_ms,
            ),
            timeout_s=timeout_s,
            max_retries=2,
            abort=abort,
            latest_state=lambda lines, baseline: _latest_track_state(
                lines, after_index=baseline
            ),
        )
        log_action_outcome(od_start)
        reached_overdub = od_start.ok
        if not reached_overdub:
            print(f"[error] PLAYING->OVERDUBBING not confirmed ({pass_label}).")
            return (
                f"{pass_label} transition not confirmed",
                0,
                0,
                0,
                {},
                False,
            )
    else:
        _send_short_press(
            out_port,
            note=RECORD_BUTTON_NOTE,
            channel_1based=CONTROL_CHANNEL_1BASED,
            press_ms=args.press_ms,
        )
    if serial_collector is not None and reached_overdub:
        time.sleep(0.0)
    else:
        time.sleep(min(args.phase_wait_ms, 120) / 1000.0)

    od_clock_count = 0
    od_fallback_seconds = False
    od_timing: dict[str, float] = {
        "grid_steps_emitted": 0.0,
        "max_abs_grid_jitter_clocks": 0.0,
        "mean_abs_grid_jitter_clocks": 0.0,
        "stop_press_sent_during_stream": 0.0,
    }
    od_notes = 0
    od_cc = 0

    if serial_collector is not None and not reached_overdub:
        return (
            f"{pass_label} transition not confirmed",
            od_notes,
            od_cc,
            od_clock_count,
            od_timing,
            od_fallback_seconds,
        )

    if overdub_bars and args.bar_sync_from_midi_clock:
        if master is not None:
            # Host clock source: the device slaves to the host drive, so it emits no clock of its
            # own and an inbound-clock guard can only fail. The stream below is the clock.
            clock_ok, using_serial_proxy = True, False
        else:
            clock_ok, using_serial_proxy = _ensure_midi_clock_or_serial_proxy(
                in_port,
                out_port,
                serial_collector,
                args,
                min_clocks=24,
                timeout_s=2.0,
                abort=abort,
            )
            if not clock_ok:
                return "midi clock missing before overdub phase", od_notes, od_cc, od_clock_count, od_timing, od_fallback_seconds
        wall_clock_tempo = _resolve_wall_tempo_for_proxy(
            serial_collector, args, using_serial_proxy=using_serial_proxy
        )
        # The phase is timed by a clock whenever one is available: the caller decided that once
        # (it probes the port for the device clock and hands the reader in only when pulses were
        # actually seen). The wall-clock proxy stays the fallback for a run with no USB clock.
        phase_clock = clock
        phase_master = master
        if phase_master is not None:
            # In host mode this field carries the pinned tempo the host drives (see the record
            # phase); the streamer does not sleep on it in master mode.
            wall_clock_tempo = float(getattr(args, "tempo_bpm", 120.0) or 120.0)
        guard = max(10.0, overdub_bars * seconds_per_bar * 3.0)
        overdub_stop_advance_clocks = args.stop_press_advance_clocks
        if overdub_stop_advance_clocks <= 0:
            overdub_stop_advance_clocks = 0
        if args.overdub_wrap_note_off_test and pass_label != "overdub":
            return "wrap test incompatible with multi-pass overdub", od_notes, od_cc, od_clock_count, od_timing, od_fallback_seconds
        if getattr(args, "occupy_paint_pattern", False) and pass_label == "overdub":
            from hitl.flows.occupy_paint import stream_occupy_source_phrase

            if not args.record_bars:
                return "occupy pattern requires record-bars", od_notes, od_cc, od_clock_count, od_timing, od_fallback_seconds
            occupy_bpm = wall_clock_tempo if wall_clock_tempo is not None else args.tempo_bpm
            od_notes, od_cc, od_clock_count, od_timing = stream_occupy_source_phrase(
                out_port,
                in_port,
                serial_collector,
                midi_channel_1based=args.midi_channel,
                loop_bars=args.record_bars,
                tempo_bpm=float(occupy_bpm),
                max_seconds_guard=guard,
                abort=abort,
            )
        elif getattr(args, "occupy_paint_pattern", False) and pass_label == "second overdub":
            from hitl.flows.occupy_paint import stream_occupy_overdub_laps

            if not args.record_bars:
                return "occupy pattern requires record-bars", od_notes, od_cc, od_clock_count, od_timing, od_fallback_seconds
            occupy_bpm = wall_clock_tempo if wall_clock_tempo is not None else args.tempo_bpm
            od_notes, od_cc, od_clock_count, od_timing = stream_occupy_overdub_laps(
                out_port,
                in_port,
                serial_collector,
                midi_channel_1based=args.midi_channel,
                loop_bars=args.record_bars,
                tempo_bpm=float(occupy_bpm),
                max_seconds_guard=guard,
                abort=abort,
            )
        elif args.overdub_wrap_note_off_test:
            if not args.record_bars:
                return "wrap test requires record-bars", od_notes, od_cc, od_clock_count, od_timing, od_fallback_seconds
            od_notes, od_cc, od_clock_count, od_timing = _stream_overdub_wrap_note_off_test(
                out_port,
                in_port,
                midi_channel_1based=args.midi_channel,
                wrap_note=args.overdub_fixed_note,
                loop_bars=args.record_bars,
                target_bars=overdub_bars,
                phase_start_delay_bars=0,
                phase_start_delay_beats=0,
                max_seconds_guard=guard,
                abort=abort,
            )
        else:
            od_notes, od_cc, od_clock_count, od_timing = _stream_pattern_for_bars(
                out_port,
                in_port,
                midi_channel_1based=args.midi_channel,
                low_note=low_note,
                high_note=high_note,
                step_clocks=step_clocks,
                gate_clocks=gate_clocks,
                target_bars=overdub_bars,
                cc_number=args.cc_number,
                cc_step=args.cc_step,
                pitch_cycle_bars=args.pitch_cycle_bars,
                phase_start_delay_bars=phase_start_delay_bars,
                phase_start_delay_beats=phase_start_delay_beats,
                max_seconds_guard=guard,
                stop_press_advance_clocks=(
                    -1
                    if (getattr(args, "require_midi_clock", False) or os.environ.get("HITL_REQUIRE_MIDI_CLOCK", "") == "1")
                    else overdub_stop_advance_clocks
                ),
                fixed_note=args.overdub_fixed_note if args.fixed_grid_notes else None,
                stop_press_note=RECORD_BUTTON_NOTE,
                stop_press_channel_1based=CONTROL_CHANNEL_1BASED,
                stop_press_press_ms=args.press_ms,
                abort=abort,
                emit_immediate_first_step=True,
                wall_clock_tempo_bpm=(
                    None
                    if (getattr(args, "require_midi_clock", False) or os.environ.get("HITL_REQUIRE_MIDI_CLOCK", "") == "1")
                    else wall_clock_tempo
                ),
                clock=phase_clock,
                master=phase_master,
                device_bar_probe=(
                    _device_bar_probe(serial_collector, getattr(args, "follow_serial_log", None)) if serial_collector is not None else None
                ),
                device_bar_baseline=(
                    _latest_device_bar_index(serial_collector.snapshot()[-400:])
                    if serial_collector is not None
                    else None
                ),
            )
    else:
        od_notes, od_cc = _stream_dense_chromatic(
            out_port,
            in_port,
            midi_channel_1based=args.midi_channel,
            root_note=args.root_note + ((idx + 5) % 12),
            semitone_span=args.semitone_span,
            duration_s=args.overdub_seconds,
            note_gap_ms=args.note_gap_ms,
            gate_ms=args.gate_ms,
            cc_number=args.cc_number,
            cc_step=args.cc_step,
            abort=abort,
        )
        od_fallback_seconds = True

    if abort is not None and abort.check() is not None:
        return abort.check(), od_notes, od_cc, od_clock_count, od_timing, od_fallback_seconds

    time.sleep(max(args.post_stream_settle_ms, 0) / 1000.0)
    print(f"[track {_user_track_number(idx)}] {pass_label} stop")
    stop_sent_in_stream = _stream_pressed_the_record_stop(od_timing)
    if serial_collector is None:
        if not stop_sent_in_stream:
            _send_short_press(
                out_port,
                note=RECORD_BUTTON_NOTE,
                channel_1based=CONTROL_CHANNEL_1BASED,
                press_ms=args.press_ms,
            )
        time.sleep(args.phase_wait_ms / 1000.0)
        return None, od_notes, od_cc, od_clock_count, od_timing, od_fallback_seconds

    stop_presses = {"count": 0}
    def _send_overdub_stop() -> None:
        if stop_sent_in_stream and stop_presses["count"] == 0:
            stop_presses["count"] += 1
            return
        stop_presses["count"] += 1
        _send_short_press(
            out_port,
            note=RECORD_BUTTON_NOTE,
            channel_1based=CONTROL_CHANNEL_1BASED,
            press_ms=args.press_ms,
        )


    # With the reentry probe enabled the successor must be pressed inside the predecessor's
    # ~1-2 s deferred window, so do not spend the whole state-sync budget confirming the
    # stop first; a timeout here is already non-fatal for this phase.
    stop_confirm_timeout_s = args.state_sync_timeout_ms / 1000.0
    if pass_label == "overdub" and getattr(args, "successor_reentry_delay_ms", 0) > 0:
        stop_confirm_timeout_s = min(stop_confirm_timeout_s, 1.2)
    probe_delay_ms = max(int(getattr(args, "successor_reentry_delay_ms", 0) or 0), 0)
    probe_stop_delay_ms = max(int(getattr(args, "successor_reentry_stop_delay_ms", 0) or 0), 0)
    probe_enabled = pass_label == "overdub" and probe_delay_ms > 0
    if probe_enabled:
        # DEC-067 sequencing, driven by the firmware's prompt human-log markers:
        #   1. stop A -> A's deferred job owns the frozen role and frees the live role
        #      ("Reentry window open"), so B START is admitted while A is still pending;
        #   2. B records; a quick stop press must be refused (A still owns the
        #      finalization resources) and B keeps recording;
        #   3. "Reentry released" says those resources are admitted again, so B's stop
        #      is admitted and finalizes exactly once.
        # Markers are human log lines on purpose: the `#CAP` tiers queue behind the
        # deferred stop's flood and arrive seconds late (successor-reentry-18/-19).
        press_ms = max(int(getattr(args, "press_ms", 120) or 120), 1)
        successor_delay_ms, denial_delay_ms = _probe_press_delays(
            probe_delay_ms=probe_delay_ms, press_ms=press_ms, stop_delay_ms=probe_stop_delay_ms
        )
        baseline = serial_collector.line_count()
        _send_overdub_stop()
        window_at = _await_collector_marker(
            serial_collector, REENTRY_WINDOW_MARKER, baseline=baseline,
            timeout_s=min(2.0, max(stop_confirm_timeout_s, 1.0)),
        )
        if window_at is None:
            # Degraded path (older firmware or a marker lost to pressure): schedule the
            # presses in their own process against fixed delays, as before.
            print(
                f"[track {_user_track_number(idx)}] successor reentry: window marker not "
                f"seen; scheduling +{successor_delay_ms} ms successor press"
            )
            probe_press_helper = _spawn_probe_press(
                midi_out=getattr(out_port, "name", None) or getattr(args, "midi_out", ""),
                note=RECORD_BUTTON_NOTE,
                channel_1based=CONTROL_CHANNEL_1BASED,
                press_ms=press_ms,
                successor_delay_ms=successor_delay_ms,
                denial_delay_ms=denial_delay_ms,
            )
            if probe_press_helper is not None and probe_press_helper.stdin is not None:
                try:
                    probe_press_helper.stdin.write("go\n")
                    probe_press_helper.stdin.flush()
                except OSError as exc:  # noqa: BLE001
                    print(f"[warn] successor reentry press helper lost its stdin: {exc}")
        else:
            print(
                f"[track {_user_track_number(idx)}] successor reentry start "
                f"(+{(time.monotonic() - window_at) * 1000:.0f} ms after the window marker)"
            )
            _send_short_press(
                out_port,
                note=RECORD_BUTTON_NOTE,
                channel_1based=CONTROL_CHANNEL_1BASED,
                press_ms=press_ms,
            )
            # TEMPORARY VARIANT (DEC-069 acceptance): the successor must own rows *before* its loop
            # crossing for the deferred wrap commit to be observable. The canonical flow stops
            # streaming when the predecessor's pass ends, so B would always cross empty.
            successor_stream_bars = int(getattr(args, "successor_reentry_stream_bars", 0) or 0)
            if successor_stream_bars > 0:
                print(
                    f"[track {_user_track_number(idx)}] successor reentry: streaming "
                    f"{successor_stream_bars} bar(s) into the live successor interval"
                )
                _stream_pattern_for_bars(
                    out_port,
                    in_port,
                    midi_channel_1based=args.midi_channel,
                    low_note=low_note,
                    high_note=high_note,
                    step_clocks=step_clocks,
                    gate_clocks=gate_clocks,
                    target_bars=successor_stream_bars,
                    cc_number=args.cc_number,
                    cc_step=args.cc_step,
                    pitch_cycle_bars=args.pitch_cycle_bars,
                    phase_start_delay_bars=0,
                    phase_start_delay_beats=0,
                    max_seconds_guard=max(10.0, successor_stream_bars * seconds_per_bar * 3.0),
                    fixed_note=args.overdub_fixed_note if args.fixed_grid_notes else None,
                    stop_press_note=None,
                    abort=abort,
                    emit_immediate_first_step=True,
                    wall_clock_tempo_bpm=wall_clock_tempo,
                    clock=phase_clock,
                    master=phase_master,
                )
            if denial_delay_ms > 0:
                # Anchor the denial press on B going live rather than on a fixed delay: the
                # predecessor's remaining window scales with the loop (8 bars ~2.1 s, 4 bars
                # ~0.2 s), so a fixed delay can land after the release and test nothing
                # (`successor-reentry-24`).
                started_at = _await_collector_marker(
                    serial_collector, "Overdubbing started @ tick", baseline=baseline,
                    timeout_s=min(1.5, max(stop_confirm_timeout_s, 1.0)),
                )
                if started_at is None:
                    time.sleep(denial_delay_ms / 1000.0)
                print(
                    f"[track {_user_track_number(idx)}] successor reentry stop attempt "
                    "(predecessor still pending; must be refused)"
                )
                _send_short_press(
                    out_port,
                    note=RECORD_BUTTON_NOTE,
                    channel_1based=CONTROL_CHANNEL_1BASED,
                    press_ms=press_ms,
                )
            released_at = _await_collector_marker(
                serial_collector, REENTRY_RELEASE_MARKER, baseline=baseline, timeout_s=3.0
            )
            if released_at is None:
                print(
                    f"[track {_user_track_number(idx)}] successor reentry: release marker "
                    "not seen; leaving the stop to the state-sync wait"
                )
            else:
                print(
                    f"[track {_user_track_number(idx)}] successor reentry admitted stop "
                    f"(+{(time.monotonic() - released_at) * 1000:.0f} ms after the release marker)"
                )
                # DEC-068: the successor's own deferred stop retires on its own edge; one
                # release marker per retired job, so a marker after this press proves its
                # descriptor left the ring (a leaked descriptor never emits it).
                retirement_baseline = serial_collector.line_count()
                _send_short_press(
                    out_port,
                    note=RECORD_BUTTON_NOTE,
                    channel_1based=CONTROL_CHANNEL_1BASED,
                    press_ms=press_ms,
                )
                successor_retired_at = _await_collector_marker(
                    serial_collector, REENTRY_RELEASE_MARKER, baseline=retirement_baseline,
                    timeout_s=4.0,
                )
                print(
                    f"[track {_user_track_number(idx)}] successor reentry: successor job "
                    + ("retired (release marker observed)" if successor_retired_at is not None
                       else "release marker NOT seen (retirement unproven)")
                )
    od_stop = request_state_transition(
        snapshot=serial_collector.snapshot,
        requested="PLAYING_AFTER_OVERDUB_STOP",
        already_satisfied=lambda lines, _baseline: _latest_track_state(lines) in (
            "PLAYING",
            "STOPPED",
        ),
        confirmed=lambda lines, baseline: _serial_has_overdubbing_stopped(
            lines, after_index=baseline
        )
        or _latest_track_state(lines, after_index=baseline) == "PLAYING",
        disproved=lambda lines, baseline: (
            _latest_track_state(lines, after_index=baseline) == "OVERDUBBING"
        ),
        send_request=(lambda: None) if probe_enabled else _send_overdub_stop,
        timeout_s=stop_confirm_timeout_s,
        max_retries=1,
        abort=abort,
        latest_state=lambda lines, baseline: _latest_track_state(lines, after_index=baseline),
    )
    log_action_outcome(od_stop)
    if not od_stop.ok:
        # The deferred overdub-stop completion can leave the track state unobservable
        # while the stored-MIDI verification drain flattens the whole loop; a timeout
        # without disproof is an observation gap, not a failed stop. Keep the capture
        # alive so the final transport stop can reach idle and the drain can finish
        # (the acceptance criterion is that the press does not end observation).
        # Only a genuine disproof (device still OVERDUBBING) fails the phase.
        if od_stop.kind is ActionResultKind.EVIDENCE_UNAVAILABLE:
            print(
                f"[warn] {pass_label} stop state not confirmed within "
                f"{args.state_sync_timeout_ms / 1000.0:.1f}s; continuing so the "
                "stored-MIDI verification drain stays observable"
            )
        else:
            return (
                f"{pass_label} stop not confirmed",
                od_notes,
                od_cc,
                od_clock_count,
                od_timing,
                od_fallback_seconds,
            )
    time.sleep(args.phase_wait_ms / 1000.0)
    return None, od_notes, od_cc, od_clock_count, od_timing, od_fallback_seconds


_STUCK_CAPTURE_STATES = frozenset({"RECORDING", "OVERDUBBING"})


@contextmanager
def _managed_record_evidence_cleanup(out_port, result: dict):
    """Keep MIDI/capture open through Record retrieval and verified persistence before reporting."""
    from hitl.managed_capture import active_managed_capture

    session = active_managed_capture()
    try:
        yield
    finally:
        if session is not None:
            try:
                result.update(session.drain_record_evidence(
                    lambda: out_port.send(mido.Message("stop"))))
            except Exception as exc:
                # Preserve the original leg exception; retrieval failure is explicit.
                result.update(complete=False, reason=f"Record evidence cleanup failed: {exc}")
            # Record-family retrieval does not attest persistence. Finish the
            # canonical drain here, before the report snapshots this same log.
            # The outer managed session still owns its every-exit safety drain.
            try:
                from hitl.device_shutdown import DeviceSession
                log = session.session_log
                if log is None:
                    raise RuntimeError("managed persistence log unavailable")
                with DeviceSession(
                    capture_log_getter=lambda: session.session_log,
                    send_transport_stop=lambda: out_port.send(mido.Message("stop")),
                    out_dir=Path(log).parent, context="baseline-report-cleanup",
                ) as shutdown:
                    pass
                result["persistence_shutdown"] = shutdown.result.as_dict()
                if not shutdown.result.ok:
                    result.update(complete=False, reason=shutdown.result.detail)
            except Exception as exc:
                result.update(complete=False, reason=(
                    f"{result.get('reason', '')}; persistence cleanup failed: {exc}"))
            print(f"[hitl-capture] {result.get('reason', 'Record evidence drain incomplete')}")


def _collector_capture_integrity(collector: Any | None) -> CaptureIntegrity:
    if collector is None:
        return CaptureIntegrity.UNKNOWN
    getter = getattr(collector, "capture_integrity", None)
    if callable(getter):
        return getter()
    return CaptureIntegrity.UNKNOWN


def _stimulus_valid_for_baseline(lines: list[str], args: argparse.Namespace) -> bool:
    from hitl.stimuli import stimulus_for_base_preset
    from hitl.stimuli.validate import validate_stimulus_header

    spec = stimulus_for_base_preset(getattr(args, "preset", None))
    require_header = bool(getattr(args, "require_stimulus_header", False))
    if spec is None:
        return not require_header
    header = validate_stimulus_header(lines, spec, require_header=require_header)
    if header.get("header_present"):
        return bool(header.get("ok"))
    if require_header:
        return False
    return True


def _baseline_hitl_report(
    *,
    serial_active: bool,
    serial_error: str,
    abort_reason: Optional[str],
    verification_lines: list[str],
    serial_verification: Optional[dict[str, object]],
    integrity: CaptureIntegrity,
    setup_unconfirmed: bool,
    stimulus_valid: bool,
) -> Any:
    sparse = bool(serial_verification and serial_verification.get("cap_sparse"))
    capture_complete = bool(
        serial_active
        and verification_lines
        and not serial_error
        and integrity is CaptureIntegrity.COMPLETE
        and abort_reason is None
    )
    issues = tuple(str(item) for item in (serial_verification or {}).get("issues") or [])
    # An issue whose rows are simply absent from the capture is not the device asserting the
    # opposite. It must stay non-PASS -- the claim is unproven -- but it must not be reported as a
    # firmware contradiction, or a take that was never emitted/drained reads as a behavior defect
    # and hides the real one. Only positive inconsistencies remain contradictions.
    if capture_complete and not sparse:
        evidence_gaps = tuple(issue for issue in issues if serial_issue_is_evidence_absent(issue))
        contradictions = tuple(issue for issue in issues if issue not in evidence_gaps)
    else:
        evidence_gaps, contradictions = (), ()
    setup_ok = capture_complete and not setup_unconfirmed and not evidence_gaps
    firmware_issues = contradictions if capture_complete and not sparse else ()
    return report_hitl_run(
        capture_complete=capture_complete,
        stimulus_valid=stimulus_valid,
        setup_transitions_confirmed=setup_ok,
        firmware_contradiction=bool(firmware_issues),
        firmware_assertions_pass=not firmware_issues and not evidence_gaps,
        capture_integrity=integrity if serial_active else CaptureIntegrity.UNKNOWN,
        sparse_capture=sparse,
        reason="EVIDENCE_MISSING" if evidence_gaps and not firmware_issues else "",
        issues=issues,
    )


def _collector_session_start_index(collector: Any | None) -> int:
    if collector is None:
        return 0
    getter = getattr(collector, "session_start_index", None)
    if callable(getter):
        return int(getter())
    return 0


def _wait_for_serial_transport_proxy(
    args: argparse.Namespace,
    serial_collector: Any | None,
    *,
    timeout_s: float = 5.0,
    after_index: int = 0,
) -> bool:
    if serial_collector is None or not _serial_capture_active(args):
        return False
    deadline = time.monotonic() + max(timeout_s, 0.0)
    while time.monotonic() < deadline:
        if _use_serial_transport_proxy(args, serial_collector, after_index=after_index):
            return True
        time.sleep(0.1)
    return False


def _should_reset_transport_for_recovery(
    *,
    clock_present: bool,
    serial_lines: Optional[list[str]],
    serial_proxy_active: bool = False,
    serial_capture_active: bool = False,
    after_index: int = 0,
) -> bool:
    """Run stop→start transport recovery only when clock is missing or capture is stuck."""
    if serial_proxy_active:
        return False
    if serial_capture_active and serial_lines is not None:
        if _serial_lines_show_transport_activity(serial_lines, after_index=after_index):
            return False
    if not clock_present:
        return True
    if serial_lines is not None:
        latest = _latest_track_state(serial_lines, after_index=after_index)
        if latest in _STUCK_CAPTURE_STATES:
            return True
    return False


def run() -> int:
    parser = argparse.ArgumentParser(description="Host-side MIDI automation baseline")
    parser.add_argument("--midi-out", default="Teensy", help="MIDI output port substring")
    parser.add_argument("--midi-in", default="Teensy", help="MIDI input port substring")
    parser.add_argument("--serial-port", default="", help="Optional Teensy USB serial port (capture build)")
    parser.add_argument(
        "--follow-current-session",
        action="store_true",
        help="Tail captures/.current_session log from external capture_session.py (no USB serial open)",
    )
    parser.add_argument(
        "--follow-serial-log",
        type=Path,
        default=None,
        help="Tail an external capture log during the run (from capture_session.py)",
    )
    parser.add_argument("--serial-baud", type=int, default=115200, help="USB serial baud")
    parser.add_argument("--serial-log-path", type=Path, default=None, help="Optional path to save raw serial lines")
    parser.add_argument(
        "--verify-serial-log",
        type=Path,
        default=None,
        help="Optional external serial log for verification when --serial-port is not used",
    )
    parser.add_argument("--out-dir", type=Path, default=Path("captures"), help="Run report output directory")
    parser.add_argument("--start-transport", action="store_true", help="Press global transport once at start")
    parser.add_argument(
        "--record-only",
        action="store_true",
        help="Run only through record stop (skip overdub and second overdub phases)",
    )
    parser.add_argument(
        "--edit-record-fixture",
        action="store_true",
        help="Record EDIT_RECORD_FIXTURE notes (edit_minimal) instead of chromatic grid",
    )
    parser.add_argument(
        "--stop-after-overdub",
        action="store_true",
        default=True,
        help="Press global transport after overdub stop to end playback (default: enabled)",
    )
    parser.add_argument(
        "--no-stop-after-overdub",
        action="store_false",
        dest="stop_after_overdub",
        help="Do not press global transport after overdub stop",
    )
    parser.add_argument("--track-count", type=int, default=8, help="How many tracks to run (1-8)")
    parser.add_argument("--first-track-index", type=int, default=0, help="Start track index (0-based)")
    parser.add_argument(
        "--track",
        "--track-number",
        dest="track_number",
        type=int,
        default=0,
        metavar="N",
        help="Run baseline on a single track (1-8, user-facing track number). "
        "Overrides --track-count/--first-track-index. "
        "Defaults --midi-channel to N when channel is omitted.",
    )
    parser.add_argument(
        "--loop-slot",
        type=int,
        default=0,
        metavar="N",
        help="Target loop slot 1-8 for record arm (Loops row notes 50-57). "
        "0 = Record button (36) on device-selected slot.",
    )
    parser.add_argument("--record-seconds", type=float, default=3.0, help="Dense stream duration for record phase")
    parser.add_argument("--overdub-seconds", type=float, default=2.0, help="Dense stream duration for overdub phase")
    parser.add_argument(
        "--record-bars",
        type=int,
        choices=[1, 2, 4, 5, 8, 16, 24, 32, 48, 64, 128],
        default=0,
        help="Record duration in bars (overrides --record-seconds)",
    )
    parser.add_argument(
        "--overdub-bars",
        type=int,
        choices=[1, 2, 4, 5, 8, 12, 16, 24, 32, 48, 64, 128],
        default=0,
        help="Overdub duration in bars (overrides --overdub-seconds)",
    )
    parser.add_argument("--tempo-bpm", type=float, default=120.0, help="Tempo used for bar-to-seconds conversion")
    parser.add_argument(
        "--bar-sync-from-midi-clock",
        action="store_true",
        default=True,
        help="When using --record-bars/--overdub-bars, follow incoming MIDI clock pulses (default: enabled)",
    )
    parser.add_argument(
        "--no-bar-sync-from-midi-clock",
        action="store_false",
        dest="bar_sync_from_midi_clock",
        help="Disable MIDI clock bar sync and use tempo-based seconds conversion",
    )
    parser.add_argument(
        "--require-midi-clock",
        action="store_true",
        help=(
            "Refuse serial/wall-clock pacing and require incoming MIDI Clock pulses "
            "for bar-synchronised record/overdub fixtures"
        ),
    )
    parser.add_argument(
        "--clock-source",
        choices=("device", "host"),
        default="device",
        help=(
            "device: pace the note streams off the USB MIDI clock the device emits while its own "
            "transport runs (default). host: the host drives its own 24 PPQN clock plus a realtime "
            "Start and the device slaves to it (it emits no clock while slaved)"
        ),
    )
    parser.add_argument(
        "--clear-before-record",
        action="store_true",
        default=True,
        help="Long-press record button to clear selected loop before recording (default: enabled)",
    )
    parser.add_argument(
        "--no-clear-before-record",
        action="store_false",
        dest="clear_before_record",
        help="Disable clear-before-record step",
    )
    parser.add_argument(
        "--no-loop-edit-precondition",
        action="store_true",
        help="Skip NOTE_EDIT exit before record (default: no-op unless serial shows NOTE_EDIT)",
    )
    parser.add_argument(
        "--clear-press-ms",
        type=int,
        default=900,
        help="Long-press duration for clear command (milliseconds)",
    )
    parser.add_argument(
        "--post-save-play-wait-ms",
        type=int,
        default=0,
        help=(
            "TEMPORARY VARIANT (display regression): after the transport-stop save drain, press "
            "global transport again (play from STOPPED) and observe for this many ms. 0 disables."
        ),
    )
    parser.add_argument(
        "--deferred-save-wait-ms",
        type=int,
        default=120000,
        help=(
            "Max wait for deferred CurrentSet save to finish before clear long press "
            "(transport stop queues persistence)"
        ),
    )
    parser.add_argument(
        "--phase-wait-ms",
        type=int,
        default=320,
        help="Wait after each short press (should match short-press window + small margin)",
    )
    parser.add_argument(
        "--final-wait-ms",
        type=int,
        default=1200,
        help="Final wait before exit so delayed short-press actions are captured",
    )
    parser.add_argument("--press-ms", type=int, default=85, help="Button press duration (short press)")
    parser.add_argument(
        "--undo-redo-after-overdub-stop",
        action="store_true",
        default=True,
        help="After overdub stop, wait then Undo (double-press), wait, then Redo (triple-press)",
    )
    parser.add_argument(
        "--no-undo-redo-after-overdub-stop",
        action="store_false",
        dest="undo_redo_after_overdub_stop",
        help="Skip undo/redo presses after overdub stop",
    )
    parser.add_argument(
        "--undo-redo-delay-ms",
        type=int,
        default=3000,
        help=(
            "Wait after overdub stop before undo, and between undo and redo "
            "(default: 3000 — long loops need deferred save to finish first)"
        ),
    )
    parser.add_argument(
        "--undo-redo-cycles",
        type=int,
        default=1,
        help="Undo double-presses, then the same number of redo triple-presses (default: 1)",
    )
    parser.add_argument(
        "--occupy-paint-pattern",
        action="store_true",
        help=(
            "Record a seed loop; first overdub writes the half-bar phrase; "
            "second overdub occupies it (same-start hide, +1/4 shorten, -1/2 hide)"
        ),
    )
    parser.add_argument(
        "--midi-channel",
        type=int,
        default=None,
        help="Dense input MIDI channel (1-15). Defaults to --track when set, else 1",
    )
    parser.add_argument("--root-note", type=int, default=60, help="Chromatic root note")
    parser.add_argument("--semitone-span", type=int, default=12, help="Chromatic span size")
    parser.add_argument("--note-gap-ms", type=int, default=20, help="Gap between note-offs and next note-ons")
    parser.add_argument("--gate-ms", type=int, default=20, help="Note-on gate duration")
    parser.add_argument(
        "--post-stream-settle-ms",
        type=int,
        default=120,
        help="Delay after each note stream before stop press, to flush trailing note-offs",
    )
    parser.add_argument("--cc-number", type=int, default=74, help="CC number for dense CC lane")
    parser.add_argument("--cc-step", type=int, default=9, help="CC step per sent note")
    parser.add_argument(
        "--max-capture-dedup-events",
        type=int,
        default=0,
        help="Fail when live capture dedup drops exceed this total (CLN dedup sum)",
    )
    parser.add_argument(
        "--max-capture-minlen-pairs",
        type=int,
        default=None,
        help="Fail when NoteMinLength hot-stop pair removals exceed this (default: no limit)",
    )
    parser.add_argument(
        "--fixed-grid-notes",
        action="store_true",
        default=False,
        help="Use fixed pitch per phase for strict drift assertions (default: disabled)",
    )
    parser.add_argument(
        "--no-fixed-grid-notes",
        action="store_false",
        dest="fixed_grid_notes",
        help="Use chromatic moving notes instead of fixed per-phase pitch",
    )
    parser.add_argument("--record-fixed-note", type=int, default=60, help="Fixed record-phase note (default C4)")
    parser.add_argument("--overdub-fixed-note", type=int, default=36, help="Fixed overdub-phase note (default C2)")
    parser.add_argument(
        "--stop-press-advance-clocks",
        type=int,
        default=0,
        help="End stream this many MIDI clocks early so short-press action lands on target boundary",
    )
    parser.add_argument(
        "--max-run-seconds",
        type=float,
        default=0.0,
        help="Optional hard timeout for the full script run (0 disables; prefer serial heartbeat)",
    )
    parser.add_argument(
        "--serial-heartbeat-timeout-seconds",
        type=float,
        default=20.0,
        help="Abort when serial capture has no lines for this long (0 disables; requires --serial-port)",
    )
    parser.add_argument(
        "--state-sync-timeout-ms",
        type=int,
        default=8000,
        help="Max wait for serial-confirmed state transitions before phase stream starts",
    )
    parser.add_argument(
        "--serial-grace-ms",
        type=int,
        default=3000,
        help="Extra serial poll after state-sync timeout (PSRAM capture flush lag)",
    )
    parser.add_argument(
        "--serial-close-drain-ms",
        type=int,
        default=10000,
        help=(
            "Mode A (--serial-port): max wait after final_wait for trailing serial "
            "before closing USB (firmware TX ring / deferred #CAP flush)"
        ),
    )
    parser.add_argument(
        "--serial-close-idle-ms",
        type=int,
        default=750,
        help=(
            "Mode A: stop serial close drain when no new lines for this many ms "
            "(within --serial-close-drain-ms cap)"
        ),
    )
    parser.add_argument(
        "--dnte-src-dump-drain-ms",
        type=int,
        default=0,
        help=(
            "After final_wait, keep serial open until occupy-sized effective / "
            "frame DNTE dumps complete (RC1b). Leftover 352/1430 dumps are ignored. "
            "0 = idle drain only."
        ),
    )
    parser.add_argument(
        "--boot-settle-ms",
        type=int,
        default=0,
        help="Wait after opening USB serial before MIDI actions (Teensy resets on connect)",
    )
    parser.add_argument(
        "--overdub-start-delay-bars",
        type=int,
        default=0,
        help="Delay overdub note stream by this many bars after entering overdub (default: 0)",
    )
    parser.add_argument(
        "--overdub-start-delay-beats",
        type=int,
        default=1,
        help="Delay overdub note stream by this many beats after entering overdub (default: 1)",
    )
    parser.add_argument(
        "--record-first-note-max-clocks",
        type=int,
        default=12,
        help=(
            "Advisory max MIDI clocks from RECORDING entry to first record note-on "
            "(default: 12). Exceeding this emits a timing warning only — it does not fail the run "
            "(host stream vs ST skew / 300ms transport debounce)."
        ),
    )
    parser.add_argument(
        "--overdub-first-note-max-clocks",
        type=int,
        default=12,
        help=(
            "Advisory max MIDI clocks from OVERDUBBING entry to first overdub note-on "
            "after grid-delay subtraction (default: 12). Exceeding this is a timing warning only."
        ),
    )
    parser.add_argument(
        "--long-run-bar-threshold",
        type=int,
        default=DEFAULT_LONG_RUN_BAR_THRESHOLD,
        help="Treat runs with --record-bars >= this value as long runs (default: 48)",
    )
    parser.add_argument(
        "--record-stop-min-free-ram2-bytes",
        type=int,
        default=DEFAULT_RECORD_STOP_RAM2_FLOOR_BYTES,
        help="Long-run FAIL gate: minimum RAM2 free heap at record_stop (default: 0 = telemetry only)",
    )
    parser.add_argument(
        "--record-stop-min-free-ram2-warn-bytes",
        type=int,
        default=DEFAULT_RECORD_STOP_RAM2_WARN_BYTES,
        help="Long-run JSON warn when record_stop heap below this (default: 12288; 0 disables)",
    )
    parser.add_argument("--record-low-note", type=int, default=48, help="Record phase lowest note (default C3)")
    parser.add_argument("--record-high-note", type=int, default=79, help="Record phase highest note (default G5)")
    parser.add_argument("--overdub-low-note", type=int, default=24, help="Overdub phase lowest note (default C1)")
    parser.add_argument("--overdub-high-note", type=int, default=39, help="Overdub phase highest note (default D#2)")
    parser.add_argument(
        "--overdub-step-clocks",
        type=int,
        default=OVERDUB_GRID_STEP_CLOCKS,
        help="Overdub grid step in MIDI clocks (default 12)",
    )
    parser.add_argument(
        "--overdub-gate-clocks",
        type=int,
        default=OVERDUB_GRID_STEP_CLOCKS,
        help="Overdub note gate in MIDI clocks (default 12)",
    )
    parser.add_argument(
        "--second-overdub-bars",
        type=int,
        choices=[0, 1, 2, 4, 5, 8, 16, 24, 32, 48, 64, 128],
        default=2,
        help="Second overdub pass length in bars (default 2; 0 disables)",
    )
    parser.add_argument(
        "--second-overdub-low-note",
        type=int,
        default=12,
        help="Second overdub lowest note (default C0 / MIDI 12)",
    )
    parser.add_argument(
        "--second-overdub-high-note",
        type=int,
        default=35,
        help="Second overdub highest note (default B1 / MIDI 35)",
    )
    parser.add_argument(
        "--second-overdub-step-clocks",
        type=int,
        default=MIDI_CLOCKS_PER_BEAT,
        help="Second overdub grid step in MIDI clocks (default 24 = 1 beat)",
    )
    parser.add_argument(
        "--second-overdub-gate-clocks",
        type=int,
        default=MIDI_CLOCKS_PER_BEAT,
        help="Second overdub note gate in MIDI clocks (default 24 = 1 beat)",
    )
    parser.add_argument(
        "--second-overdub-start-delay-bars",
        type=int,
        default=0,
        help="Delay second overdub note stream by this many bars after entering overdub",
    )
    parser.add_argument(
        "--successor-reentry-delay-ms",
        type=int,
        default=0,
        help=(
            "Probe only: after the first overdub stop (state already PLAYING, deferred job "
            "pending), press the record button again after this delay to open a successor "
            "interval inside the predecessor's window. Keep it above the button tap window "
            "(300 ms). 0 disables the probe."
        ),
    )
    parser.add_argument(
        "--successor-reentry-stream-bars",
        type=int,
        default=0,
        help=(
            "TEMPORARY VARIANT (DEC-069 acceptance): after the successor start press, stream this "
            "many bars of the same pattern into the live successor interval, so its loop crossing "
            "carries rows. The canonical base preset streams nothing once the predecessor's stream "
            "ends, which makes every successor crossing empty."
        ),
    )
    parser.add_argument(
        "--successor-reentry-stop-delay-ms",
        type=int,
        default=0,
        help=(
            "Probe only: after the successor start, press the button again after this delay "
            "to attempt a stop while the predecessor still owns the frozen role (expect a "
            "denial). 0 sends no successor stop."
        ),
    )
    parser.add_argument(
        "--second-overdub-start-delay-beats",
        type=int,
        default=1,
        help="Delay second overdub note stream by this many beats after entering overdub",
    )
    parser.add_argument(
        "--pitch-cycle-bars",
        type=int,
        default=2,
        help="Reset chromatic pitch progression every N bars (default: 2)",
    )
    parser.add_argument(
        "--overdub-wrap-note-off-test",
        action="store_true",
        help="Overdub: hold one note across loop wrap and release in head window; require WRAP/SEVT serial verify",
    )
    args = parser.parse_args()

    if args.track_number:
        if not (1 <= args.track_number <= 8):
            raise SystemExit("--track must be in [1, 8]")
        args.first_track_index = args.track_number - 1
        args.track_count = 1
    else:
        if not (1 <= args.track_count <= 8):
            raise SystemExit("--track-count must be in [1, 8]")
        if not (0 <= args.first_track_index <= 7):
            raise SystemExit("--first-track-index must be in [0, 7]")
        if args.first_track_index + args.track_count > 8:
            raise SystemExit("first-track-index + track-count exceeds 8 tracks")

    if args.midi_channel is None:
        args.midi_channel = args.track_number if args.track_number else 1

    if args.loop_slot and not (1 <= args.loop_slot <= 8):
        raise SystemExit("--loop-slot must be in [1, 8]")

    if args.record_only:
        args.second_overdub_bars = 0
        args.undo_redo_after_overdub_stop = False

    if args.edit_record_fixture and not args.record_bars:
        raise SystemExit("--edit-record-fixture requires --record-bars")

    if not (1 <= args.midi_channel <= 16):
        raise SystemExit("--midi-channel must be in [1, 16]")
    if args.midi_channel == CONTROL_CHANNEL_1BASED:
        raise SystemExit("--midi-channel 16 is excluded from recording; choose 1-15")
    if args.tempo_bpm <= 0:
        raise SystemExit("--tempo-bpm must be > 0")
    if args.max_run_seconds < 0:
        raise SystemExit("--max-run-seconds must be >= 0 (0 disables)")
    if args.serial_heartbeat_timeout_seconds < 0:
        raise SystemExit("--serial-heartbeat-timeout-seconds must be >= 0 (0 disables)")
    if args.record_first_note_max_clocks < 0:
        raise SystemExit("--record-first-note-max-clocks must be >= 0")
    if args.overdub_first_note_max_clocks < 0:
        raise SystemExit("--overdub-first-note-max-clocks must be >= 0")
    if args.long_run_bar_threshold < 0:
        raise SystemExit("--long-run-bar-threshold must be >= 0")
    if args.record_stop_min_free_ram2_bytes < 0:
        raise SystemExit("--record-stop-min-free-ram2-bytes must be >= 0")
    if args.record_stop_min_free_ram2_warn_bytes < 0:
        raise SystemExit("--record-stop-min-free-ram2-warn-bytes must be >= 0")
    if args.overdub_start_delay_beats < 0:
        raise SystemExit("--overdub-start-delay-beats must be >= 0")
    if args.serial_port and _serial_follow_active(args):
        raise SystemExit("--serial-port is mutually exclusive with --follow-current-session / --follow-serial-log")
    if args.undo_redo_after_overdub_stop and not (
        _serial_capture_active(args) or args.verify_serial_log
    ):
        raise SystemExit(
            "--undo-redo-after-overdub-stop requires --serial-port, "
            "--follow-current-session, --follow-serial-log, or --verify-serial-log"
        )

    seconds_per_bar = (60.0 / args.tempo_bpm) * 4.0
    if args.record_bars and not args.bar_sync_from_midi_clock:
        args.record_seconds = args.record_bars * seconds_per_bar
    if args.overdub_bars and not args.bar_sync_from_midi_clock:
        args.overdub_seconds = args.overdub_bars * seconds_per_bar

    midi_out_name = _find_midi_port(args.midi_out, is_input=False)
    midi_in_name = _find_midi_port(args.midi_in, is_input=True)
    print(f"MIDI out: {midi_out_name}")
    print(f"MIDI in : {midi_in_name}")
    if args.bar_sync_from_midi_clock and (args.record_bars or args.overdub_bars):
        print(
            f"Durations: bar-synced from MIDI clock "
            f"(record-bars={args.record_bars or 'off'} overdub-bars={args.overdub_bars or 'off'})"
        )
    else:
        print(
            f"Durations: record={args.record_seconds:.2f}s overdub={args.overdub_seconds:.2f}s "
            f"(tempo={args.tempo_bpm:.2f} BPM)"
        )

    serial_collector: Optional[Any] = None
    serial_active = _serial_capture_active(args)
    if args.serial_port:
        serial_collector = SerialCaptureCollector(args.serial_port, args.serial_baud)
        serial_collector.start()
        boot_ms = max(getattr(args, "boot_settle_ms", 0), 0)
        if boot_ms > 0:
            print(f"Serial boot settle: {boot_ms}ms (Teensy resets when serial opens)")
            time.sleep(boot_ms / 1000.0)
        else:
            time.sleep(1.5)  # Teensy serial can reset on open.
        print(f"Serial capture enabled: {args.serial_port}")
    elif _serial_follow_active(args):
        from hitl.serial_follow import ExternalSerialFollowCollector

        follow_path = (
            ExternalSerialFollowCollector.resolve_current_session_path(args.out_dir)
            if args.follow_current_session
            else args.follow_serial_log
        )
        if follow_path is None:
            raise SystemExit("--follow-serial-log requires a path")
        serial_collector = ExternalSerialFollowCollector(follow_path, out_dir=args.out_dir)
        serial_collector.start()
        time.sleep(0.15)
        print(f"Serial follow enabled: {follow_path}")
    else:
        print("Serial capture disabled (no #CAP assertions).")

    # The device's own boot handoff must finish before the first control-surface gesture. The leg
    # starts while a fresh boot is still inside its display/loop handoff (first host press at
    # ~7.4 s, `DisplayManager: Boot setup complete` ~15-17 s, `boot_commit` ~17.5 s in
    # `captures/i3a-edge-effect-boot-rerun-t8s4-03`), and gesturing into the unfinished boot is
    # what the owner saw as the display hanging after boot. Row evidence, not a sleep; the gate
    # reads the captured lines only (see `hitl.boot_handoff`) and returns immediately for a run
    # that attached to an already-booted device.
    if serial_collector is not None:
        handoff = wait_for_boot_handoff(serial_collector)
        print(f"[hitl] boot handoff: {handoff}")
        if handoff == "timeout":
            print(
                "[error] device boot handoff not observed within 30.0s (DisplayManager: Boot "
                "setup complete / boot_commit missing): refusing to send control gestures into "
                "an unfinished boot",
                file=sys.stderr,
            )
            raise SystemExit(3)

    run_started = datetime.now()
    run_deadline = (
        time.monotonic() + args.max_run_seconds if args.max_run_seconds > 0 else None
    )
    abort = RunAbort(
        run_deadline=run_deadline,
        serial_collector=serial_collector,
        heartbeat_timeout_s=args.serial_heartbeat_timeout_seconds if serial_active else 0.0,
    )
    if serial_active and args.serial_heartbeat_timeout_seconds > 0:
        print(
            "Serial heartbeat enabled: "
            f"abort after {args.serial_heartbeat_timeout_seconds:.0f}s without serial lines"
        )
    per_track_stats: list[dict[str, int]] = []
    # Which gesture ended the whole run's transport, and nothing about the per-track phases: the
    # phase stops stay on the record button, so this is the one reading that says whether the
    # host-owned realtime `Stop` was the run's last transport gesture (`_run_end_transport_stop`).
    run_end_stop_gesture = ""
    midi_in_messages = 0
    abort_reason: Optional[str] = None
    precondition_failures: list[dict[str, object]] = []
    clear_precondition_results: list[dict[str, object]] = []
    session_after_index = _collector_session_start_index(serial_collector)
    track_baseline_len = session_after_index
    capture_integrity_snapshot = CaptureIntegrity.UNKNOWN
    capture_drain_result: dict = {}

    try:
        # Say so before the blocking call: a stalled port open used to leave stdout silent with the
        # last line being the run metadata, which reads as a harness hang with no cause
        # (`captures/s4f22-step9-f1` after an upload-triggered re-enumeration).
        print(f"[info] opening MIDI ports out={midi_out_name!r} in={midi_in_name!r}", flush=True)
        with mido.open_output(midi_out_name) as out_port, mido.open_input(midi_in_name) as in_port, \
                _managed_record_evidence_cleanup(out_port, capture_drain_result):
            # One clock object per run, shared by every phase: the reader is the device's own grid
            # (`--clock-source device`, default) and the master is the single host drive the device
            # slaves to (`--clock-source host`).
            clock_source_mode = str(getattr(args, "clock_source", "device") or "device")
            clock_reader = _MidiClockReader(in_port) if clock_source_mode != "host" else None
            # Start each run with no declared port owner: a reader from a previous run (the
            # harness runs scenarios in-process) must not answer the clock guards for this one.
            _set_active_clock_reader(None)
            clock_master = _MidiClockMaster(out_port) if clock_source_mode == "host" else None
            if clock_master is not None:
                print(
                    "[info] clock source host: the host drives 24 PPQN and owns the transport; "
                    "the device emits no clock while it is slaved."
                )

            # Every slot the run will touch is cleared *before* the transport starts: a clear that
            # is still settling under a running transport is what pushed the record phase's first
            # note off the device grid (15 clocks late, a 2-bar request recorded as 3 bars --
            # `captures/host_midi_automation_baseline_20260930_113640.json`).
            cleared_before_transport: dict[int, str] = {}
            clear_before_transport_ok = True
            if args.clear_before_record:
                (
                    clear_before_transport_ok,
                    cleared_before_transport,
                ) = _clear_tracks_before_transport(
                    out_port,
                    in_port,
                    serial_collector,
                    args,
                    abort=abort,
                    clear_results=clear_precondition_results,
                    precondition_failures=precondition_failures,
                )
                if not clear_before_transport_ok and abort_reason is None:
                    # Prefer the abort's own reason: the pass stops early on an abort, and then it
                    # is the abort that explains the run, not the clear.
                    abort_reason = (
                        abort.check() or "clear before transport start failed"
                    )
            if clear_before_transport_ok and args.start_transport:
                # Ensure transport is running without blindly toggling it off.
                if clock_master is not None:
                    # Host clock source: the master owns the transport. A press here would toggle
                    # *off* the run the realtime Start begins, and an inbound-clock wait can only
                    # fail (a device slaving to the host emits no clock of its own). The pump
                    # starts with it: the device leaves `CLOCK_EXTERNAL` 500 ms after the last
                    # pulse (`ClockManager::midiClockTimeout`), so a host that only sends pulses
                    # inside a phase does not own the grid the arm and the take are timed on.
                    clock_master.start(
                        bpm=float(getattr(args, "tempo_bpm", 0.0) or 120.0), abort=abort
                    )
                    print(
                        "[info] host clock source: realtime Start sent, continuous pump driving "
                        "24 PPQN (no transport press)."
                    )
                elif _use_serial_transport_proxy(
                    args, serial_collector, after_index=session_after_index
                ):
                    print(
                        "[info] Serial #CAP,BPM/BAR shows transport running; "
                        "skipping transport start presses (a press would toggle it off)."
                    )
                elif not _clock_seen_within(in_port, 0.5):
                    clock_started = False
                    for attempt in range(1, 4):
                        _send_short_press(
                            out_port,
                            note=GLOBAL_TRANSPORT_NOTE,
                            channel_1based=CONTROL_CHANNEL_1BASED,
                            press_ms=args.press_ms,
                        )
                        time.sleep(args.phase_wait_ms / 1000.0)
                        device_running = (
                            serial_collector is not None
                            and serial_global_transport_running(
                                serial_collector.snapshot(), after_index=session_after_index
                            )
                        )
                        if _clock_seen_within(in_port, 1.0) or device_running:
                            clock_started = True
                            break
                        # A press is a toggle, so the confirmation above is device-led: the clock
                        # alone is not enough here. Host USB MIDI in misses this device's clock
                        # often enough that the repo records it as the norm ("Host USB MIDI in
                        # often misses Teensy clock", `baseline_loop_inventory.
                        # base_report_record_seed_ok`), and that miss is what made this retry press
                        # a second time and toggle the transport back off:
                        # `captures/live-current-root-entry-t8s4-13` shows `Transport started`
                        # 2078.300 -> `Transport stopped` 2079.030 from its own two presses, then
                        # `recording not confirmed before note stream`. The device's own
                        # `Transport started` line is immediate and unambiguous, so it ends the
                        # retry loop on its own.
                        # before pressing again: either a device clock pulse or a current
                        # #CAP,BAR/BPM row ends the retry loop.
                        # Wait briefly for #CAP,BAR/BPM before the next press.
                        if serial_collector is not None and _use_serial_transport_proxy(
                            args, serial_collector, after_index=session_after_index
                        ):
                            clock_started = True
                            print(
                                "[info] Serial transport proxy active after transport "
                                f"start press (attempt {attempt}/3)."
                            )
                            break
                        print(f"[warn] No MIDI clock observed after transport start press (attempt {attempt}/3).")
                    if not clock_started and serial_collector is not None:
                        proxy_deadline = time.monotonic() + 3.0
                        while time.monotonic() < proxy_deadline:
                            if _use_serial_transport_proxy(
                                args, serial_collector, after_index=session_after_index
                            ):
                                clock_started = True
                                print(
                                    "[info] Serial transport proxy became active after "
                                    "transport start retries."
                                )
                                break
                            time.sleep(0.1)
                    if not clock_started:
                        print("[warn] MIDI clock still missing after transport retries.")

            for idx in range(args.first_track_index, args.first_track_index + args.track_count):
                if not clear_before_transport_ok:
                    # The pre-transport clear failed: its reason is already in
                    # `precondition_failures`, and the transport was never started, so no track
                    # may be touched at all.
                    break
                if (reason := abort.check()) is not None:
                    abort_reason = reason
                    break
                print(f"[track {_user_track_number(idx)}] select")
                _send_short_press(
                    out_port,
                    note=TRACK_SELECT_NOTE_BASE + idx,
                    channel_1based=CONTROL_CHANNEL_1BASED,
                    press_ms=args.press_ms,
                )
                time.sleep(args.phase_wait_ms / 1000.0)
                track_baseline_len = len(serial_collector.snapshot()) if serial_collector else 0

                _log_loop_slot_report_only(args, track_index=idx)

                from hitl.edit_mode_precondition import ensure_loop_edit_before_record

                left_note_edit = ensure_loop_edit_before_record(
                    out_port,
                    serial_collector,
                    phase_wait_ms=args.phase_wait_ms,
                    # The mode is proved from the device's acks, and the capture attaches after the
                    # boot's `Edit session: LOOP_EDIT` row, so the precondition holds the edit
                    # button long (its exit action) and reads the ack that press leaves. The outcome
                    # is reported rather than made fatal for the leg (see
                    # `docs/Guides/HITL_CONTENT_VERIFICATION.md`).
                    skip=args.no_loop_edit_precondition,
                )
                if not left_note_edit:
                    print(
                        "[warn] LOOP_EDIT not proven before the record leg; continuing, because a "
                        "failing proof here would abort a run whose gestures are otherwise already "
                        "committed. Investigate before trusting a wrong-mode result."
                    )

                # Recover from a prior aborted run: stop then restart transport so
                # USB MIDI clock reaches the host again (stuck RECORDING can mute it).
                # With managed serial capture, accept wall-clock serial proxy (Mode B).
                if args.start_transport:
                    serial_snap = serial_collector.snapshot() if serial_collector is not None else None
                    # The reader is the clock evidence when it is in use: it owns the port, so an
                    # `in_port` probe cannot see the pulses it already drained.
                    if clock_reader is not None:
                        clock_reader.poll()
                    clock_present = (
                        # Host clock source: the master owns the transport, so there is nothing to
                        # recover, and an inbound-clock probe can only fail while the device slaves.
                        clock_master is not None
                        # **Recency, not history.** `pulse_seen()` is sticky: once the reader has
                        # ever taken a pulse it answers True for the rest of the run, so this block
                        # skipped its start presses for a device that was standing still. The
                        # module's own `_active_reader_sees_clock` records that exact bug ("a sticky
                        # check kept answering True after the record-arm step had stopped the
                        # transport, which suppressed the transport restart the record leg needs
                        # (`record on/off 0/0`, a 1-bar take)"). With the attach no longer stopping
                        # the device, this skip became fatal: `captures/live-current-root-entry-t8s4-12`
                        # logged `MIDI clock active; skipping transport reset recovery`, sent
                        # `transport_press_count 0`, and then aborted with `midi clock missing
                        # before record phase` and zero seed notes.
                        or (clock_reader is not None and clock_reader.recent_pulse())
                        or _clock_seen_within(in_port, 0.5)
                    )
                    serial_proxy = _use_serial_transport_proxy(
                        args, serial_collector, after_index=track_baseline_len
                    )
                    if serial_proxy:
                        print(
                            "[info] Serial transport proxy active; skipping transport reset recovery."
                        )
                    elif _should_reset_transport_for_recovery(
                        clock_present=clock_present,
                        serial_lines=serial_snap,
                        serial_proxy_active=serial_proxy,
                        serial_capture_active=_serial_capture_active(args),
                        after_index=track_baseline_len,
                    ):
                        _send_short_press(
                            out_port,
                            note=GLOBAL_TRANSPORT_NOTE,
                            channel_1based=CONTROL_CHANNEL_1BASED,
                            press_ms=args.press_ms,
                        )
                        time.sleep(args.phase_wait_ms / 1000.0)
                        clock_ok, using_serial_proxy = _ensure_midi_clock_or_serial_proxy(
                            in_port,
                            out_port,
                            serial_collector,
                            args,
                            min_clocks=24,
                            timeout_s=2.0,
                            abort=abort,
                        )
                        if not clock_ok:
                            print(
                                "[warn] MIDI clock / serial proxy missing after transport stop; "
                                "retrying transport start."
                            )
                        _send_short_press(
                            out_port,
                            note=GLOBAL_TRANSPORT_NOTE,
                            channel_1based=CONTROL_CHANNEL_1BASED,
                            press_ms=args.press_ms,
                        )
                        time.sleep(args.phase_wait_ms / 1000.0)
                        clock_ok, using_serial_proxy = _ensure_midi_clock_or_serial_proxy(
                            in_port,
                            out_port,
                            serial_collector,
                            args,
                            min_clocks=24,
                            timeout_s=2.0,
                            abort=abort,
                        )
                        if not clock_ok:
                            clock_ok = _wait_for_serial_transport_proxy(
                                args,
                                serial_collector,
                                timeout_s=5.0,
                                after_index=track_baseline_len,
                            )
                            using_serial_proxy = clock_ok
                        if not clock_ok:
                            print(
                                "[error] MIDI clock unavailable after transport reset; "
                                "aborting track run."
                            )
                            abort_reason = "midi clock unavailable after transport reset"
                            break
                        if using_serial_proxy:
                            print(
                                "[info] Transport recovery via serial wall-clock proxy "
                                "(device clock not observed; the proxy carries the pacing)."
                            )
                    elif clock_present:
                        print("[info] MIDI clock active; skipping transport reset recovery.")
                    elif (
                        serial_collector is not None
                        and _serial_capture_active(args)
                        and serial_snap is not None
                        # Anchored at this track's baseline: a row the ring drained late carries an
                        # older device stamp than the run's own start and is not current activity
                        # (`captures/s4f22-step11-h2`).
                        and _serial_lines_show_transport_activity(
                            serial_snap, after_index=track_baseline_len
                        )
                    ):
                        print(
                            "[info] Serial #CAP,BAR/DFRAME shows live transport activity; "
                            "skipping transport reset recovery (a press would toggle it off)."
                        )

                if args.clear_before_record and idx in cleared_before_transport:
                    # This track's slot was already cleared before the transport start (see
                    # `_clear_tracks_before_transport`) and its evidence row is recorded. A second
                    # clear would long-press a slot the pre-pass already emptied, which the device
                    # refuses as an already-empty slot.
                    print(
                        f"[info] Track {_user_track_number(idx)} cleared before transport start "
                        f"(result={cleared_before_transport[idx]}); skipping the in-loop clear."
                    )
                elif args.clear_before_record:
                    if (reason := abort.check()) is not None:
                        abort_reason = reason
                        break
                    reached_empty, clear_result = _run_clear_before_record(
                        out_port,
                        in_port,
                        serial_collector,
                        args,
                        track_index=idx,
                        track_baseline_len=track_baseline_len,
                        abort=abort,
                    )
                    if reached_empty and clear_result:
                        clear_precondition_results.append(
                            {
                                "track_index": idx,
                                "result": clear_result,
                            }
                        )
                    if not reached_empty:
                        print("[warn] Clear precondition did not confirm EMPTY / clear completed.")
                        precondition_failures.append(
                            {
                                "track_index": idx,
                                "step": "clear_to_empty",
                                "reason": clear_result or "clear_not_confirmed",
                            }
                        )
                        print(
                            f"[error] Preconditions failed on track {_user_track_number(idx)}: "
                            "clear step did not confirm EMPTY state. Aborting run."
                        )
                        break
                    time.sleep(args.phase_wait_ms / 1000.0)
                    if precondition_failures:
                        break

                print(f"[track {_user_track_number(idx)}] record start")
                recording_confirmed_at: Optional[float] = None
                record_schedule_start: Optional[float] = None
                record_baseline_len = len(serial_collector.snapshot()) if serial_collector else 0
                record_loop_slot = args.loop_slot if args.loop_slot > 0 else None
                edit_fixture = getattr(args, "edit_record_fixture", False)

                reached_recording, record_schedule_start = _run_record_arm_until_capturing(
                    out_port,
                    in_port,
                    serial_collector,
                    args,
                    track_baseline_len=track_baseline_len,
                    record_loop_slot=record_loop_slot,
                    abort=abort,
                    # Host clock source (grid-anchored): the realtime `Start` *is* the record's
                    # tick 0 -- the armed slot starts at `currentTick == 0` on it
                    # (`TrackManager::handlePendingRecordStart`) -- so the phase must be streamed
                    # from that instant, not after the host has observed the device's `RECORDING`
                    # row. Confirming first would put the phase origin, and with it every note, one
                    # serial-observation delay late; the device's own rows still evidence the take
                    # in the capture, they are simply not the anchor.
                    wait_for_recording_confirm=(
                        not edit_fixture and clock_master is None
                    ),
                    # Host clock source: the transport around the arm is the host's realtime
                    # Stop/Start and the pump carries the grid across it (`--clock-source host`).
                    master=clock_master,
                    tempo_bpm=float(getattr(args, "tempo_bpm", 0.0) or 120.0),
                )
                if serial_collector is not None and reached_recording and not edit_fixture:
                    recording_confirmed_at = time.monotonic()
                if clock_master is not None:
                    # The phase anchor is the realtime `Start` itself: `record_schedule_start` is
                    # the instant `master.start()` returned, so the stream begins on the grid the
                    # device made tick 0 rather than after a serial round trip. Set *after* the
                    # generic assignment above, which is the observation this replaces.
                    recording_confirmed_at = record_schedule_start
                if serial_collector is not None and not reached_recording:
                    print(
                        "[error] Record phase did not confirm RECORDING in serial capture; "
                        "aborting track run (notes would start before capture)."
                    )
                    precondition_failures.append(
                        {
                            "track_index": idx,
                            "step": "record_start",
                            "reason": "recording_not_confirmed",
                        }
                    )
                    abort_reason = "recording not confirmed before note stream"
                    break
                if serial_collector is not None and reached_recording:
                    # Serial state sync confirms capture is active; start stream immediately.
                    time.sleep(0.0)
                elif serial_collector is None:
                    time.sleep(min(args.phase_wait_ms, 120) / 1000.0)

                rec_clock_count = 0
                rec_fallback_seconds = False
                fixture_record_stop_sent = False
                occupy_record_stop_sent = False
                rec_timing = {
                    "grid_steps_emitted": 0.0,
                    "max_abs_grid_jitter_clocks": 0.0,
                    "mean_abs_grid_jitter_clocks": 0.0,
                }
                if args.record_bars and args.bar_sync_from_midi_clock:
                    if clock_master is not None:
                        # Host clock source: the device slaves to the host drive, so it emits no
                        # clock of its own and an inbound-clock guard can only fail. The master's
                        # realtime Start is the transport and the note stream below is the clock.
                        clock_ok, using_serial_proxy = True, False
                    else:
                        clock_ok, using_serial_proxy = _ensure_midi_clock_or_serial_proxy(
                            in_port,
                            out_port,
                            serial_collector,
                            args,
                            min_clocks=24,
                            timeout_s=2.0,
                            abort=abort,
                        )
                        if not clock_ok:
                            print(
                                "[error] no MIDI clock and no serial transport receipt before the "
                                "record phase; refusing to toggle transport again (a toggle would "
                                "stop the capture this phase is about to stream)."
                            )
                            abort_reason = "midi clock missing before record phase"
                            break
                    wall_clock_tempo = _resolve_wall_tempo_for_proxy(
                        serial_collector, args, using_serial_proxy=using_serial_proxy
                    )
                    if using_serial_proxy:
                        proxy_bpm = wall_clock_tempo or args.tempo_bpm
                        print(
                            "[info] Bar sync via wall-clock tempo proxy "
                            f"({proxy_bpm:.1f} BPM) — Teensy clock not on USB MIDI in."
                        )
                    # The phase is timed by a clock whenever one is available. In device mode
                    # that means the device's own USB MIDI clock, and the wall-clock proxy is
                    # only the fallback for a run where no clock actually flows -- the proxy's
                    # own "transport is running" receipt is NOT evidence about the clock
                    # (`use_serial_transport_proxy` is true for every managed run, so gating on
                    # it made device mode silently pace by `--tempo-bpm`). Probe the port: the
                    # device emits clock only while its own transport runs, and the transport
                    # was started above.
                    clock_available = False
                    if clock_reader is not None:
                        probe_deadline = time.monotonic() + 1.0
                        while time.monotonic() < probe_deadline:
                            if clock_reader.poll() or clock_reader.pulse_seen():
                                clock_available = True
                                break
                            time.sleep(0.01)
                        if clock_available:
                            # `bpm()` is None until a full tempo window has been observed, which is
                            # normal at a phase start (the queued backlog drains in one poll). Say
                            # that rather than printing "0.0 BPM", which read like a clock fault.
                            learned_bpm = clock_reader.bpm()
                            tempo_note = (
                                f"{learned_bpm:.1f} BPM"
                                if learned_bpm
                                else "tempo not yet learned"
                            )
                            print(
                                "[info] Bar sync via device USB MIDI clock "
                                f"({tempo_note}, {int(clock_reader.observed_pulses())} pulses seen)"
                            )
                        else:
                            print(
                                "[warn] Device clock source requested but no clock pulse seen "
                                "within 1.0 s; falling back to the wall-clock proxy."
                            )
                    phase_clock = clock_reader if clock_available else None
                    # Declare the port owner *before* any guard runs: every "is a clock flowing?"
                    # check now answers from the reader instead of probing a port it drained.
                    _set_active_clock_reader(phase_clock)
                    phase_master = clock_master
                    if phase_master is not None:
                        # In host mode this field carries the *pinned* tempo the host drives, not a
                        # proxy fallback: the streamer never sleeps on it in master mode.
                        wall_clock_tempo = float(getattr(args, "tempo_bpm", 120.0) or 120.0)
                    guard = max(10.0, args.record_bars * seconds_per_bar * 3.0)
                    if getattr(args, "edit_record_fixture", False):
                        from host_midi_automation_edit_baseline import EDIT_RECORD_FIXTURE

                        (
                            rec_notes,
                            rec_clock_count,
                            stream_ok,
                            record_stop_sent,
                            rec_intent,
                        ) = _stream_fixture_record_bars(
                            out_port,
                            in_port,
                            serial_collector,
                            args,
                            fixture=EDIT_RECORD_FIXTURE,
                            target_bars=args.record_bars,
                            midi_channel_1based=args.midi_channel,
                            abort=abort,
                            record_schedule_start_mono=record_schedule_start,
                            skip_clock_preamble=True,
                            clock=phase_clock,
                            master=phase_master,
                        )
                        if not stream_ok:
                            abort_reason = "midi clock missing before record phase"
                            break
                        rec_cc = 0
                        rec_timing = {
                            "grid_steps_emitted": float(rec_notes),
                            "max_abs_grid_jitter_clocks": 0.0,
                            "mean_abs_grid_jitter_clocks": 0.0,
                            # The edit-fixture stream declares its own first-note placement; the
                            # verifier subtracts exactly this (see `_first_note_intents`).
                            "first_note_intent_clocks": rec_intent,
                        }
                        fixture_record_stop_sent = record_stop_sent
                    elif getattr(args, "occupy_paint_pattern", False):
                        from hitl.flows.occupy_paint import stream_occupy_record_bars

                        occupy_bpm = wall_clock_tempo if wall_clock_tempo is not None else args.tempo_bpm
                        rec_notes, rec_cc, rec_clock_count, rec_timing = stream_occupy_record_bars(
                            out_port,
                            serial_collector,
                            midi_channel_1based=args.midi_channel,
                            loop_bars=args.record_bars,
                            tempo_bpm=float(occupy_bpm),
                            max_seconds_guard=guard,
                            stream_start_monotonic=recording_confirmed_at,
                            stop_press_advance_clocks=int(
                                getattr(args, "stop_press_advance_clocks", 0) or 0
                            ),
                            stop_press_ms=args.press_ms,
                            abort=abort,
                        )
                        occupy_record_stop_sent = _stream_pressed_the_record_stop(rec_timing)
                    else:
                        # ---- host-grid record phase (the script dictates tick 0) ----------------
                        # With the host as clock master the grid is the host's: the realtime `Start`
                        # sent after the arm made the device's tick 0, so the phase is anchored on
                        # that pulse instead of on whenever the host next looked, and the record stop
                        # is emitted *in-stream* one press-lead before the boundary. Without the
                        # anchor every note is late by the host's observation delay; without the lead
                        # the stop is processed after the boundary and the take commits one bar long
                        # (the 2-bar request that lands as 3 bars).
                        record_grid_origin_pulse: Optional[int] = None
                        record_stop_advance_clocks = int(
                            getattr(args, "stop_press_advance_clocks", 0) or 0
                        )
                        record_stop_press_note: Optional[int] = None
                        if phase_master is not None:
                            record_grid_origin_pulse = phase_master.grid_origin_pulse()
                            if record_grid_origin_pulse is None:
                                print(
                                    "[error] host clock source without a realtime Start: no grid "
                                    "origin to anchor the record phase on."
                                )
                                abort_reason = "host clock with no Start grid origin"
                                break
                            if record_grid_origin_pulse <= phase_master.pulses_sent():
                                # The host took longer than one pump period to get from the realtime
                                # `Start` to here, so the pulse that made tick 0 has gone and the phase
                                # could only start late. Refuse by name, in the run's own abort
                                # vocabulary, rather than streaming a take whose "tick 0" claim is
                                # already false (the streamer degrades to the next pulse and reports
                                # `grid_anchor_missed_pulses`, which is exactly this reading).
                                _anchor_late_pulses = (
                                    int(phase_master.pulses_sent())
                                    - int(record_grid_origin_pulse)
                                    + 1
                                )
                                print(
                                    "[error] the Start grid origin (pulse "
                                    f"{record_grid_origin_pulse}) is already {_anchor_late_pulses} "
                                    "pulse(s) past; the record phase cannot begin on the device's "
                                    "tick 0. Refusing the take."
                                )
                                abort_reason = "host grid anchor missed before the record phase"
                                break
                            (
                                record_stop_advance_clocks,
                                _record_advance_refusal,
                            ) = _host_grid_record_stop_advance_clocks(
                                requested=record_stop_advance_clocks,
                                bpm=float(wall_clock_tempo),
                                press_ms=args.press_ms,
                                record_bars=args.record_bars,
                            )
                            if _record_advance_refusal is not None:
                                print(f"[error] {_record_advance_refusal}")
                                abort_reason = _record_advance_refusal
                                break
                            record_stop_press_note = RECORD_BUTTON_NOTE
                            print(
                                "[info] record phase anchored on the Start grid "
                                f"(origin pulse {record_grid_origin_pulse}); record stop pressed "
                                f"{record_stop_advance_clocks} clocks before the "
                                f"{args.record_bars}-bar boundary."
                            )
                        rec_notes, rec_cc, rec_clock_count, rec_timing = _stream_pattern_for_bars(
                            out_port,
                            in_port,
                            midi_channel_1based=args.midi_channel,
                            low_note=args.record_low_note,
                            high_note=args.record_high_note,
                            step_clocks=RECORD_GRID_STEP_CLOCKS,
                            gate_clocks=RECORD_GRID_STEP_CLOCKS,
                            target_bars=args.record_bars,
                            cc_number=args.cc_number,
                            cc_step=args.cc_step,
                            pitch_cycle_bars=args.pitch_cycle_bars,
                            phase_start_delay_bars=0,
                            phase_start_delay_beats=0,
                            max_seconds_guard=guard,
                            wall_clock_tempo_bpm=wall_clock_tempo,
                            clock=phase_clock,
                            master=phase_master,
                            fixed_note=args.record_fixed_note if args.fixed_grid_notes else None,
                            stop_press_advance_clocks=(
                                record_stop_advance_clocks
                                if record_stop_press_note is not None
                                else args.stop_press_advance_clocks
                            ),
                            stop_press_note=record_stop_press_note,
                            stop_press_channel_1based=CONTROL_CHANNEL_1BASED,
                            stop_press_press_ms=args.press_ms,
                            grid_origin_pulse=record_grid_origin_pulse,
                            abort=abort,
                            emit_immediate_first_step=True,
                            stream_start_monotonic=recording_confirmed_at,
                            device_bar_probe=(
                                _device_bar_probe(serial_collector, getattr(args, "follow_serial_log", None))
                                if serial_collector is not None
                                else None
                            ),
                            device_bar_baseline=(
                                _device_bar_index_at_record_start(
                                    serial_collector.snapshot(),
                                    after_index=track_baseline_len,
                                )
                                if serial_collector is not None
                                else None
                            ),
                        )
                else:
                    rec_notes, rec_cc = _stream_dense_chromatic(
                        out_port,
                        in_port,
                        midi_channel_1based=args.midi_channel,
                        root_note=args.root_note + (idx % 12),
                        semitone_span=args.semitone_span,
                        duration_s=args.record_seconds,
                        note_gap_ms=args.note_gap_ms,
                        gate_ms=args.gate_ms,
                        cc_number=args.cc_number,
                        cc_step=args.cc_step,
                        abort=abort,
                    )

                if (reason := abort.check()) is not None:
                    abort_reason = reason
                    break

                if phase_master is not None and serial_collector is not None:
                    # Host mode streams from the realtime `Start` without waiting for the device's
                    # `RECORDING` row (that wait is the observation delay this path removes), so the
                    # confirmation is asserted *after* the phase instead: the rows the device emitted
                    # during it are the evidence that the armed slot actually began capturing. A start
                    # that never happened would otherwise stream a phase into a non-recording track and
                    # let the in-stream press act on whatever state the track was in.
                    _recording_deadline = time.monotonic() + min(
                        max(float(getattr(args, "state_sync_timeout_ms", 8000)) / 1000.0, 0.5),
                        2.0,
                    )
                    _recording_started = False
                    while True:
                        _lines = serial_collector.snapshot()
                        if _serial_has_recording_started(
                            _lines, after_index=record_baseline_len
                        ) or _serial_has_recording_active(
                            _lines, after_index=record_baseline_len
                        ):
                            _recording_started = True
                            break
                        if time.monotonic() >= _recording_deadline:
                            break
                        if abort.check() is not None:
                            break
                        time.sleep(0.02)
                    if not _recording_started:
                        print(
                            "[error] the host Start did not begin the armed record: no RECORDING "
                            "evidence in serial capture after the record phase. Aborting the run "
                            "(the take's notes went nowhere)."
                        )
                        precondition_failures.append(
                            {
                                "track_index": idx,
                                "step": "record_start",
                                "reason": "recording_not_confirmed_after_start",
                            }
                        )
                        abort_reason = "recording not confirmed after the host Start"
                        break

                if args.record_bars and args.bar_sync_from_midi_clock and rec_clock_count <= 0:
                    print("[error] Record phase saw 0 MIDI clock pulses; aborting track run.")
                    abort_reason = "record phase saw 0 midi clock pulses"
                    break

                # The base record phase owns its own in-stream stop now (`record_stop_press_note`
                # above, on the Start grid); when it sent one, the press below must not send a
                # second, because the second press on a STOPPED_RECORDING/PLAYING track is not a
                # stop.
                record_stop_sent_during_stream = _record_phase_sent_its_own_stop(
                    rec_timing=rec_timing,
                    edit_fixture=edit_fixture,
                    fixture_record_stop_sent=fixture_record_stop_sent,
                    occupy_record_stop_sent=occupy_record_stop_sent,
                )
                if not record_stop_sent_during_stream:
                    time.sleep(max(args.post_stream_settle_ms, 0) / 1000.0)
                print(f"[track {_user_track_number(idx)}] record stop (returns to play)")
                # In-stream stop already emitted ST PLAYING; a post-stream snapshot
                # baseline would miss it and the retry press starts another capture.
                record_stop_baseline_len = (
                    record_baseline_len
                    if record_stop_sent_during_stream
                    else (len(serial_collector.snapshot()) if serial_collector else 0)
                )
                if serial_collector is not None:
                    timeout_s = args.state_sync_timeout_ms / 1000.0

                    def _stop_already(lines: list[str], _baseline: int) -> bool:
                        return record_stop_sent_during_stream and _serial_has_playing_after_record_stop(
                            lines, after_index=record_stop_baseline_len
                        )

                    stop_presses = {"count": 0}

                    def _send_record_stop() -> None:
                        if record_stop_sent_during_stream and stop_presses["count"] == 0:
                            stop_presses["count"] += 1
                            return
                        stop_presses["count"] += 1
                        _send_short_press(
                            out_port,
                            note=RECORD_BUTTON_NOTE,
                            channel_1based=CONTROL_CHANNEL_1BASED,
                            press_ms=args.press_ms,
                        )

                    stop_outcome = request_state_transition(
                        snapshot=serial_collector.snapshot,
                        requested="PLAYING_AFTER_RECORD_STOP",
                        already_satisfied=_stop_already,
                        confirmed=lambda lines, baseline: _serial_has_playing_after_record_stop(
                            lines, after_index=baseline
                        ),
                        disproved=lambda lines, baseline: (
                            _latest_track_state(lines, after_index=baseline) == "RECORDING"
                        ),
                        send_request=_send_record_stop,
                        timeout_s=timeout_s,
                        max_retries=1,
                        abort=abort,
                        latest_state=lambda lines, baseline: _latest_track_state(
                            lines, after_index=baseline
                        ),
                    )
                    log_action_outcome(stop_outcome)
                    if record_stop_sent_during_stream and stop_outcome.kind is not ActionResultKind.ALREADY_SATISFIED:
                        print("[info] Record stop already sent during stream; waiting for PLAYING.")
                    if not stop_outcome.ok:
                        if args.record_only:
                            print(
                                "[info] record-only seed: continuing without PLAYING "
                                "transition (edit_minimal uses captured loop on device)."
                            )
                        else:
                            print(
                                "[error] Record stop did not return to PLAYING; "
                                "aborting track run."
                            )
                            abort_reason = "record stop did not reach PLAYING"
                            break
                else:
                    if not record_stop_sent_during_stream:
                        _send_short_press(
                            out_port,
                            note=RECORD_BUTTON_NOTE,
                            channel_1based=CONTROL_CHANNEL_1BASED,
                            press_ms=args.press_ms,
                        )
                time.sleep(args.phase_wait_ms / 1000.0)
                if abort_reason:
                    break

                if args.record_only:
                    midi_in_messages += _drain_input_messages(in_port)
                    per_track_stats.append(
                        {
                            "track_index": idx,
                            "record_notes_sent": rec_notes,
                            "record_cc_sent": rec_cc,
                            "record_clock_pulses_seen": rec_clock_count,
                            FIRST_NOTE_INTENT_ROW_KEYS["record"]: _declared_intent_clocks(
                                rec_timing.get("first_note_intent_clocks")
                            ),
                            FIRST_NOTE_INTENT_ROW_KEYS["overdub"]: -1,
                            FIRST_NOTE_INTENT_ROW_KEYS["second_overdub"]: -1,
                            "record_max_abs_grid_jitter_clocks": rec_timing["max_abs_grid_jitter_clocks"],
                            "record_mean_abs_grid_jitter_clocks": rec_timing["mean_abs_grid_jitter_clocks"],
                            # Grid anchor evidence (host clock source): the pulse the first record
                            # note was emitted on and the device tick it is. `..._tick == 0` is the
                            # reading that says the script dictated tick 0; `-1` means this run did
                            # not pace from a host grid.
                            "record_grid_origin_pulse": int(
                                rec_timing.get("grid_origin_pulse", -1)
                            ),
                            "record_grid_first_note_pulse": int(
                                rec_timing.get("grid_first_note_pulse", -1)
                            ),
                            "record_grid_first_note_tick": int(
                                rec_timing.get("grid_first_note_tick", -1)
                            ),
                            # Device-authoritative end condition evidence; -1 when the phase was
                            # grid-anchored and the probe was deliberately not consulted.
                            "record_device_bar_start": int(rec_timing.get("device_bar_start", -1)),
                            "record_device_bar_latest": int(rec_timing.get("device_bar_latest", -1)),
                            "record_device_bar_relative_bars": int(
                                rec_timing.get("device_bar_relative_bars", 0)
                            ),
                            "overdub_notes_sent": 0,
                            "overdub_cc_sent": 0,
                            "overdub_clock_pulses_seen": 0,
                            "overdub_used_seconds_fallback": False,
                            "overdub_grid_steps_emitted": 0,
                            "overdub_max_abs_grid_jitter_clocks": 0.0,
                            "overdub_mean_abs_grid_jitter_clocks": 0.0,
                            "second_overdub_notes_sent": 0,
                            "second_overdub_cc_sent": 0,
                            "second_overdub_clock_pulses_seen": 0,
                            "second_overdub_used_seconds_fallback": False,
                            "second_overdub_grid_steps_emitted": 0,
                            "second_overdub_max_abs_grid_jitter_clocks": 0.0,
                            "second_overdub_mean_abs_grid_jitter_clocks": 0.0,
                        }
                    )
                    continue

                od2_notes = 0
                od2_cc = 0
                od2_clock_count = 0
                od2_timing: dict[str, float] = {
                    "grid_steps_emitted": 0.0,
                    "max_abs_grid_jitter_clocks": 0.0,
                    "mean_abs_grid_jitter_clocks": 0.0,
                    "stop_press_sent_during_stream": 0.0,
                }
                od2_fallback_seconds = False
                od_notes = 0
                od_cc = 0
                od_clock_count = 0
                od_timing: dict[str, float] = {
                    "grid_steps_emitted": 0.0,
                    "max_abs_grid_jitter_clocks": 0.0,
                    "mean_abs_grid_jitter_clocks": 0.0,
                    "stop_press_sent_during_stream": 0.0,
                }
                od_fallback_seconds = False

                if not args.record_only:
                    od_pass_reason, od_notes, od_cc, od_clock_count, od_timing, od_fallback_seconds = _run_overdub_pass(
                        idx,
                        out_port,
                        in_port,
                        serial_collector,
                        abort,
                        args,
                        overdub_bars=args.overdub_bars or 0,
                        low_note=args.overdub_low_note,
                        high_note=args.overdub_high_note,
                        step_clocks=args.overdub_step_clocks,
                        gate_clocks=args.overdub_gate_clocks,
                        phase_start_delay_bars=args.overdub_start_delay_bars,
                        phase_start_delay_beats=args.overdub_start_delay_beats,
                        pass_label="overdub",
                        seconds_per_bar=seconds_per_bar,
                        clock=clock_reader,
                        master=clock_master,
                    )
                    if od_pass_reason:
                        if od_pass_reason.startswith("midi clock"):
                            print(f"[error] {od_pass_reason}; aborting track run.")
                        abort_reason = od_pass_reason
                        break

                    if args.second_overdub_bars:
                        od2_pass_reason, od2_notes, od2_cc, od2_clock_count, od2_timing, od2_fallback_seconds = (
                            _run_overdub_pass(
                                idx,
                                out_port,
                                in_port,
                                serial_collector,
                                abort,
                                args,
                                overdub_bars=args.second_overdub_bars,
                                low_note=args.second_overdub_low_note,
                                high_note=args.second_overdub_high_note,
                                step_clocks=args.second_overdub_step_clocks,
                                gate_clocks=args.second_overdub_gate_clocks,
                                phase_start_delay_bars=args.second_overdub_start_delay_bars,
                                phase_start_delay_beats=args.second_overdub_start_delay_beats,
                                pass_label="second overdub",
                                seconds_per_bar=seconds_per_bar,
                                clock=clock_reader,
                                master=clock_master,
                            )
                        )
                        if od2_pass_reason:
                            if od2_pass_reason.startswith("midi clock"):
                                print(f"[error] {od2_pass_reason}; aborting track run.")
                            abort_reason = od2_pass_reason
                            break

                    if args.undo_redo_after_overdub_stop:
                        undo_redo_gap_s = max(args.undo_redo_delay_ms, 0) / 1000.0
                        undo_redo_cycles = max(1, int(getattr(args, "undo_redo_cycles", 1)))
                        for cycle in range(undo_redo_cycles):
                            time.sleep(undo_redo_gap_s)
                            print(
                                f"[track {_user_track_number(idx)}] undo after overdub stop "
                                f"(double press {cycle + 1}/{undo_redo_cycles})"
                            )
                            _send_multi_short_press(
                                out_port,
                                note=RECORD_BUTTON_NOTE,
                                channel_1based=CONTROL_CHANNEL_1BASED,
                                press_ms=args.press_ms,
                                count=2,
                            )
                        for cycle in range(undo_redo_cycles):
                            time.sleep(undo_redo_gap_s)
                            print(
                                f"[track {_user_track_number(idx)}] redo after overdub stop "
                                f"(triple press {cycle + 1}/{undo_redo_cycles})"
                            )
                            _send_multi_short_press(
                                out_port,
                                note=RECORD_BUTTON_NOTE,
                                channel_1based=CONTROL_CHANNEL_1BASED,
                                press_ms=args.press_ms,
                                count=3,
                            )
                        time.sleep(args.phase_wait_ms / 1000.0)
                    if args.stop_after_overdub:
                        # The run's **final** transport stop -- not a phase stop. Nothing is
                        # timing-critical after it (the take is committed and the drain follows), so
                        # the host delivers it as a realtime `Stop` when it owns the clock: one byte
                        # the device applies at once, with no double-tap window and no toggle risk.
                        # The record and overdub *phase* stops stay on the record button, which is the
                        # gesture the control surface owns.
                        drain_baseline = (
                            len(serial_collector.snapshot())
                            if serial_collector is not None
                            else 0
                        )
                        # Only the **last** leg ends the run: an earlier leg's stop is an ordinary
                        # mid-run transport transition -- the next leg starts the transport again --
                        # so it keeps the button gesture the fixture's other phases use, and the
                        # realtime `Stop` stays the run's last transport gesture.
                        is_final_leg = idx == args.first_track_index + args.track_count - 1
                        run_end_stop_gesture = _run_end_transport_stop(
                            out_port,
                            master=clock_master if is_final_leg else None,
                            press_ms=args.press_ms,
                        )
                        print(
                            f"[track {_user_track_number(idx)}] transport stop "
                            f"({run_end_stop_gesture})"
                        )
                        time.sleep(args.phase_wait_ms / 1000.0)
                        # The take now ends stopped, which is the idle state the
                        # stored-MIDI verification drain requires. Keep observing
                        # through the drain before anything can tear the capture down
                        # or score the stored span.
                        if serial_collector is not None and not _await_stored_verification_drain(
                            serial_collector,
                            after_index=drain_baseline,
                            timeout_s=STORED_VERIFICATION_DRAIN_TIMEOUT_S,
                            abort=abort,
                        ):
                            print(
                                "[warn] stored-MIDI verification drain not observed "
                                f"within {STORED_VERIFICATION_DRAIN_TIMEOUT_S:.0f}s"
                            )
                        # TEMPORARY VARIANT (display regression): replay the saved loop from
                        # STOPPED so the display's committed content can be read after the stop.
                        post_play_ms = int(getattr(args, "post_save_play_wait_ms", 0) or 0)
                        if post_play_ms > 0:
                            print(
                                f"[track {_user_track_number(idx)}] play again from stopped "
                                f"(observe {post_play_ms} ms)"
                            )
                            _send_short_press(
                                out_port,
                                note=GLOBAL_TRANSPORT_NOTE,
                                channel_1based=CONTROL_CHANNEL_1BASED,
                                press_ms=args.press_ms,
                            )
                            # This replay restarts the transport *after* the run-end stop, so the
                            # gesture above is no longer the run's last transport gesture and the
                            # field must not keep claiming it was.
                            run_end_stop_gesture = "transport_press_after_replay"
                            time.sleep(post_play_ms / 1000.0)

                if (reason := abort.check()) is not None:
                    abort_reason = reason
                    break

                midi_in_messages += _drain_input_messages(in_port)
                per_track_stats.append(
                    {
                        "track_index": idx,
                        "record_notes_sent": rec_notes,
                        "record_cc_sent": rec_cc,
                        "record_clock_pulses_seen": rec_clock_count,
                        "record_used_seconds_fallback": rec_fallback_seconds,
                        "record_grid_steps_emitted": int(rec_timing["grid_steps_emitted"]),
                        "record_device_bar_start": int(rec_timing.get("device_bar_start", -1)),
                        "record_device_bar_latest": int(rec_timing.get("device_bar_latest", -1)),
                        "record_device_bar_relative_bars": int(
                            rec_timing.get("device_bar_relative_bars", 0)
                        ),
                        "record_max_abs_grid_jitter_clocks": rec_timing["max_abs_grid_jitter_clocks"],
                        "record_mean_abs_grid_jitter_clocks": rec_timing["mean_abs_grid_jitter_clocks"],
                        # Grid anchor evidence (host clock source); see the record-only branch above.
                        "record_grid_origin_pulse": int(rec_timing.get("grid_origin_pulse", -1)),
                        "record_grid_first_note_pulse": int(
                            rec_timing.get("grid_first_note_pulse", -1)
                        ),
                        "record_grid_first_note_tick": int(
                            rec_timing.get("grid_first_note_tick", -1)
                        ),
                        # Each streamer's own first-note intent (clocks), or -1 when it declared
                        # none so the verifier falls back to the run's declared phase delay.
                        FIRST_NOTE_INTENT_ROW_KEYS["record"]: _declared_intent_clocks(
                            rec_timing.get("first_note_intent_clocks")
                        ),
                        "overdub_notes_sent": od_notes,
                        "overdub_cc_sent": od_cc,
                        "overdub_clock_pulses_seen": od_clock_count,
                        "overdub_used_seconds_fallback": od_fallback_seconds,
                        "overdub_grid_steps_emitted": int(od_timing["grid_steps_emitted"]),
                        "overdub_max_abs_grid_jitter_clocks": od_timing["max_abs_grid_jitter_clocks"],
                        "overdub_mean_abs_grid_jitter_clocks": od_timing["mean_abs_grid_jitter_clocks"],
                        "overdub_device_bar_start": int(od_timing.get("device_bar_start", -1)),
                        "overdub_device_bar_latest": int(od_timing.get("device_bar_latest", -1)),
                        "overdub_device_bar_relative_bars": int(
                            od_timing.get("device_bar_relative_bars", 0)
                        ),
                        "second_overdub_notes_sent": od2_notes,
                        "second_overdub_cc_sent": od2_cc,
                        "second_overdub_clock_pulses_seen": od2_clock_count,
                        "second_overdub_used_seconds_fallback": od2_fallback_seconds,
                        "second_overdub_grid_steps_emitted": int(od2_timing["grid_steps_emitted"]),
                        "second_overdub_max_abs_grid_jitter_clocks": od2_timing["max_abs_grid_jitter_clocks"],
                        "second_overdub_mean_abs_grid_jitter_clocks": od2_timing["mean_abs_grid_jitter_clocks"],
                        FIRST_NOTE_INTENT_ROW_KEYS["overdub"]: _declared_intent_clocks(
                            od_timing.get("first_note_intent_clocks")
                        ),
                        FIRST_NOTE_INTENT_ROW_KEYS["second_overdub"]: _declared_intent_clocks(
                            od2_timing.get("first_note_intent_clocks")
                        ),
                    }
                )

            if abort_reason:
                print(f"Run aborted: {abort_reason}")
            if precondition_failures:
                print("Run aborted due to failed preconditions.")

            # Allow delayed short-press expiration + state transition logs to flush.
            time.sleep(max(args.final_wait_ms, 1) / 1000.0)

            if clock_master is not None:
                # Stop the host drive before the ports close: in host mode the run-end realtime
                # `Stop` has already left the device stopped (the press path stopped it earlier in
                # the leg), and the pump thread must not race the port teardown.
                clock_master.stop_pump()

    finally:
        serial_lines: list[str] = []
        serial_error = ""
        if serial_collector is not None:
            close_drain_ms = max(getattr(args, "serial_close_drain_ms", 0), 0)
            close_idle_ms = max(getattr(args, "serial_close_idle_ms", 750), 0)
            dump_drain_ms = max(getattr(args, "dnte_src_dump_drain_ms", 0), 0)
            if dump_drain_ms > 0:
                from hitl.serial_timing import extract_phase_boundaries
                from hitl.verify.occupy_paint import (
                    OCCUPY_DNTE_SRC_MAX_COUNT,
                    OCCUPY_RC1B_REQUIRED_KINDS,
                )

                dump_bounds = extract_phase_boundaries(
                    serial_collector.snapshot(), after_index=track_baseline_len
                )
                dump_ok = serial_collector.drain_until_dnte_src_dumps(
                    max_drain_ms=dump_drain_ms,
                    after_ts=dump_bounds.get("second_overdub_stop_ts"),
                    max_expected=OCCUPY_DNTE_SRC_MAX_COUNT,
                    required_kinds=OCCUPY_RC1B_REQUIRED_KINDS,
                )
                if dump_ok:
                    print(
                        f"[info] Serial dump drain complete "
                        f"(occupy effective/frame, cap={dump_drain_ms}ms)"
                    )
                else:
                    print(
                        f"[info] Serial dump drain timeout "
                        f"(occupy effective/frame missing, cap={dump_drain_ms}ms)"
                    )
            elif close_drain_ms > 0:
                added = serial_collector.drain_until_idle(
                    idle_ms=close_idle_ms,
                    max_drain_ms=close_drain_ms,
                )
                if added > 0:
                    print(
                        f"[info] Serial close drain collected {added} trailing line(s) "
                        f"(idle={close_idle_ms}ms cap={close_drain_ms}ms)"
                    )
                else:
                    print(
                        f"[info] Serial close drain idle "
                        f"({close_idle_ms}ms, cap={close_drain_ms}ms)"
                    )
            serial_lines = serial_collector.snapshot()
            serial_error = serial_collector.error()
            capture_integrity_snapshot = _collector_capture_integrity(serial_collector)
            serial_collector.stop()
            if capture_drain_result:
                # Fenced replies prove rows are in this exact log; the follower can
                # still lag the file at snapshot time. Re-read without reopening serial.
                from hitl.managed_capture import active_managed_capture
                session = active_managed_capture()
                if session is not None and session.session_log is not None:
                    try:
                        serial_lines = session.session_log.read_text(encoding="utf-8", errors="replace").splitlines()
                        from hitl.serial_collector import CaptureLineClock
                        final_clock = CaptureLineClock()
                        for line in serial_lines:
                            final_clock.note_line(line)
                        if final_clock.integrity is CaptureIntegrity.INCOMPLETE:
                            capture_integrity_snapshot = CaptureIntegrity.INCOMPLETE
                    except OSError as exc:
                        capture_drain_result.update(complete=False, reason=f"capture log unavailable: {exc}")
                if not capture_drain_result.get("complete"):
                    capture_integrity_snapshot = CaptureIntegrity.INCOMPLETE
                    abort_reason = abort_reason or str(capture_drain_result.get("reason"))

    verification_lines = serial_lines
    if not verification_lines and args.verify_serial_log is not None and args.verify_serial_log.exists():
        verification_lines = args.verify_serial_log.read_text(encoding="utf-8", errors="replace").splitlines()

    transition_counts = _merge_transition_counts_with_evidence(verification_lines)
    st_transition_counts = _count_capture_transitions(verification_lines)
    reca_count, recs_count = _count_capture_record_markers(verification_lines)
    cap_lines_count = sum(1 for l in verification_lines if "#CAP," in l)
    undo_log_count = sum(1 for l in verification_lines if "Overdub undone" in l)
    redo_log_count = sum(1 for l in verification_lines if "Overdub redone" in l)
    clear_undo_prune = _extract_clear_undo_prune(verification_lines)

    expected_min = args.track_count
    undo_redo_expected_min = expected_min * max(1, int(getattr(args, "undo_redo_cycles", 1)))
    expected_record_notes_min = 0
    expected_overdub_notes_min = 0
    expected_record_clocks = 0
    expected_overdub_clocks = 0
    expected_second_overdub_notes_min = 0
    expected_second_overdub_clocks = 0
    if args.record_bars and args.bar_sync_from_midi_clock:
        if getattr(args, "edit_record_fixture", False):
            from host_midi_automation_edit_baseline import EDIT_RECORD_FIXTURE

            expected_record_notes_min = len(EDIT_RECORD_FIXTURE)
        elif getattr(args, "occupy_paint_pattern", False):
            from hitl.flows.occupy_paint import occupy_record_notes_min

            expected_record_notes_min = occupy_record_notes_min(
                loop_bars=args.record_bars or 4
            )
        else:
            # 16th-note grid; allow one-step edge variance at boundaries.
            expected_record_notes_min = max(1, args.record_bars * 16 - 1)
        expected_record_clocks = args.record_bars * MIDI_CLOCKS_PER_BAR
    if (not args.record_only) and args.overdub_bars and args.bar_sync_from_midi_clock:
        if getattr(args, "occupy_paint_pattern", False):
            from hitl.flows.occupy_paint import occupy_source_notes_min

            expected_overdub_notes_min = occupy_source_notes_min(
                loop_bars=args.record_bars or 4
            )
        else:
            expected_overdub_notes_min = _expected_overdub_notes_min(args.overdub_bars, args.overdub_step_clocks)
        expected_overdub_clocks = args.overdub_bars * MIDI_CLOCKS_PER_BAR
    if args.second_overdub_bars and args.bar_sync_from_midi_clock:
        if getattr(args, "occupy_paint_pattern", False):
            from hitl.flows.occupy_paint import occupy_overdub_notes_min

            expected_second_overdub_notes_min = occupy_overdub_notes_min(
                loop_bars=args.record_bars or 4
            )
        else:
            expected_second_overdub_notes_min = _expected_overdub_notes_min(
                args.second_overdub_bars, args.second_overdub_step_clocks
            )
        expected_second_overdub_clocks = args.second_overdub_bars * MIDI_CLOCKS_PER_BAR
    if args.overdub_wrap_note_off_test:
        expected_overdub_notes_min = 1
        if args.record_bars:
            expected_overdub_clocks = max(args.overdub_bars, args.record_bars + 1) * MIDI_CLOCKS_PER_BAR

    phase_note_failures: list[dict[str, int]] = []
    phase_activation_failures: list[dict[str, int | str]] = []
    for row in per_track_stats:
        idx = int(row["track_index"])
        rec_notes = int(row["record_notes_sent"])
        od_notes = int(row["overdub_notes_sent"])
        rec_clocks = int(row["record_clock_pulses_seen"])
        od_clocks = int(row["overdub_clock_pulses_seen"])
        od2_notes = int(row.get("second_overdub_notes_sent", 0))
        od2_clocks = int(row.get("second_overdub_clock_pulses_seen", 0))

        if expected_record_notes_min > 0 and rec_clocks <= 0:
            phase_activation_failures.append(
                {
                    "track_index": idx,
                    "phase": "record",
                    "actual_clocks": rec_clocks,
                    "reason": "phase_not_activated_or_no_clock",
                }
            )
        else:
            if expected_record_notes_min > 0 and rec_notes < expected_record_notes_min:
                phase_note_failures.append(
                    {
                        "track_index": idx,
                        "phase": "record",
                        "actual_notes": rec_notes,
                        "expected_notes_min": expected_record_notes_min,
                    }
                )
            if expected_record_clocks > 0 and rec_clocks != expected_record_clocks:
                phase_activation_failures.append(
                    {
                        "track_index": idx,
                        "phase": "record",
                        "actual_clocks": rec_clocks,
                        "expected_clocks": expected_record_clocks,
                        "reason": "clock_count_mismatch",
                    }
                )
        if expected_overdub_notes_min > 0 and od_clocks <= 0:
            phase_activation_failures.append(
                {
                    "track_index": idx,
                    "phase": "overdub",
                    "actual_clocks": od_clocks,
                    "reason": "phase_not_activated_or_no_clock",
                }
            )
        else:
            if expected_overdub_notes_min > 0 and od_notes < expected_overdub_notes_min:
                phase_note_failures.append(
                    {
                        "track_index": idx,
                        "phase": "overdub",
                        "actual_notes": od_notes,
                        "expected_notes_min": expected_overdub_notes_min,
                    }
                )
            if expected_overdub_clocks > 0 and od_clocks != expected_overdub_clocks:
                phase_activation_failures.append(
                    {
                        "track_index": idx,
                        "phase": "overdub",
                        "actual_clocks": od_clocks,
                        "expected_clocks": expected_overdub_clocks,
                        "reason": "clock_count_mismatch",
                    }
                )
        if expected_second_overdub_notes_min > 0 and od2_clocks <= 0:
            phase_activation_failures.append(
                {
                    "track_index": idx,
                    "phase": "second_overdub",
                    "actual_clocks": od2_clocks,
                    "reason": "phase_not_activated_or_no_clock",
                }
            )
        else:
            if expected_second_overdub_notes_min > 0 and od2_notes < expected_second_overdub_notes_min:
                phase_note_failures.append(
                    {
                        "track_index": idx,
                        "phase": "second_overdub",
                        "actual_notes": od2_notes,
                        "expected_notes_min": expected_second_overdub_notes_min,
                    }
                )
            if expected_second_overdub_clocks > 0 and od2_clocks != expected_second_overdub_clocks:
                phase_activation_failures.append(
                    {
                        "track_index": idx,
                        "phase": "second_overdub",
                        "actual_clocks": od2_clocks,
                        "expected_clocks": expected_second_overdub_clocks,
                        "reason": "clock_count_mismatch",
                    }
                )

    transition_checks = []
    for expectation in _expected_transition_expectations(args):
        key = (expectation.from_state, expectation.to_state)
        st_actual = st_transition_counts.get(key, 0)
        if expectation.from_state == "ARMED" and expectation.to_state == "RECORDING":
            st_actual = _record_entry_to_recording_count(st_transition_counts)
        actual = _effective_transition_actual(
            expectation.from_state,
            expectation.to_state,
            transition_counts,
        )
        target = expectation.per_track_min * expected_min
        transition_checks.append(
            {
                "from": expectation.from_state,
                "to": expectation.to_state,
                "actual": actual,
                "st_actual": st_actual,
                "expected_min": target,
                "ok": actual >= target if verification_lines else None,
            }
        )

    serial_verification = (
        _build_serial_verification(
            verification_lines,
            args,
            per_track_stats=per_track_stats,
            phase_after_index=track_baseline_len,
            # The phases the verification reads are the last track's leg, and each phase's own
            # streamer declared where it meant its first note to sound; the verifier subtracts
            # exactly that so `capture_latency_clocks` stays a latency, not an intent.
            first_note_intent_clocks=_first_note_intents(
                args=args, per_track_stats=per_track_stats
            ),
        )
        if verification_lines
        else None
    )
    if serial_verification is not None:
        capture_cleanup = _verify_capture_cleanup(verification_lines, args, per_track_stats)
        serial_verification["capture_cleanup"] = capture_cleanup
        for issue in capture_cleanup.get("issues", []):
            if issue not in serial_verification["issues"]:
                serial_verification["issues"].append(str(issue))

    assertions = {
        "serial_capture_enabled": serial_active,
        "serial_follow_enabled": _serial_follow_active(args),
        "serial_error": serial_error if serial_active else "",
        "serial_line_count": len(serial_lines),
        "verification_line_count": len(verification_lines),
        "reca_count": reca_count,
        "recs_count": recs_count,
        "expected_reca_min": expected_min if verification_lines else None,
        "expected_recs_min": expected_min if verification_lines else None,
        "transition_checks": transition_checks,
        "midi_in_message_count": midi_in_messages,
        "abort_reason": abort_reason or "",
        "record_evidence_drain": capture_drain_result,
        "timed_out": abort_reason == "run deadline exceeded",
        "heartbeat_lost": bool(abort_reason and "heartbeat" in abort_reason),
        "precondition_failures": precondition_failures,
        "clear_precondition_results": clear_precondition_results,
        "phase_note_failures": phase_note_failures,
        "phase_activation_failures": phase_activation_failures,
        "serial_verification": serial_verification,
        "undo_redo_after_overdub_stop": {
            "enabled": bool(args.undo_redo_after_overdub_stop),
            "delay_ms": args.undo_redo_delay_ms if args.undo_redo_after_overdub_stop else None,
            "undo_log_count": undo_log_count if verification_lines else None,
            "redo_log_count": redo_log_count if verification_lines else None,
            "expected_min": undo_redo_expected_min if (verification_lines and args.undo_redo_after_overdub_stop) else None,
        },
        "clear_undo_prune": clear_undo_prune if (verification_lines and args.clear_before_record) else None,
    }

    overall_ok = True
    if abort_reason:
        overall_ok = False
    if precondition_failures:
        overall_ok = False
    if serial_active:
        if serial_error:
            overall_ok = False
        if not serial_lines:
            overall_ok = False
        if not any("#CAP," in l for l in serial_lines):
            overall_ok = False
    if verification_lines:
        if reca_count < expected_min or recs_count < expected_min:
            overall_ok = False
        for row in transition_checks:
            if row["ok"] is False:
                overall_ok = False
        if args.undo_redo_after_overdub_stop and (
            undo_log_count < undo_redo_expected_min or redo_log_count < undo_redo_expected_min
        ):
            overall_ok = False
        if (not args.record_only) and args.clear_before_record and not _clear_undo_prune_gate_ok(
            clear_precondition_results,
            clear_undo_prune,
        ):
            overall_ok = False
    if phase_note_failures:
        overall_ok = False
    if phase_activation_failures:
        overall_ok = False
    if serial_verification is not None and serial_verification["issues"]:
        overall_ok = False

    if getattr(args, "verify_only", False) and verification_lines:
        if serial_verification and serial_verification.get("cap_sparse"):
            capture_integrity_snapshot = CaptureIntegrity.INCOMPLETE
        elif capture_integrity_snapshot is CaptureIntegrity.UNKNOWN:
            capture_integrity_snapshot = CaptureIntegrity.COMPLETE

    # A ring-overflow notice is delayed until a safe serial flush.  It still
    # means retained evidence was evicted, including for offline verification
    # where no live collector can mark the session incomplete.
    if (
        serial_verification
        and not bool((serial_verification.get("midi_boundary_timing") or {}).get("overflow_free", True))
    ):
        capture_integrity_snapshot = CaptureIntegrity.INCOMPLETE

    setup_unconfirmed = bool(
        abort_reason
        or precondition_failures
        or phase_note_failures
        or phase_activation_failures
        or any(row.get("ok") is False for row in transition_checks)
    )
    hitl_report = _baseline_hitl_report(
        serial_active=serial_active,
        serial_error=serial_error,
        abort_reason=abort_reason,
        verification_lines=verification_lines,
        serial_verification=serial_verification,
        integrity=capture_integrity_snapshot,
        setup_unconfirmed=setup_unconfirmed,
        stimulus_valid=_stimulus_valid_for_baseline(verification_lines, args),
    )
    overall_ok = hitl_report.verdict is HitlVerdict.PASS
    # Keep the split visible in the report: which issues were absent rows and which were the device
    # contradicting itself. The verdict already distinguishes them (`EVIDENCE_MISSING` vs
    # `FIRMWARE_CONTRADICTION`), but a reader must not have to infer it from the reason string.
    _run_issues = [str(item) for item in (serial_verification or {}).get("issues") or []]
    assertions["evidence_gap_issues"] = [
        issue for issue in _run_issues if serial_issue_is_evidence_absent(issue)
    ]
    assertions["firmware_contradiction_issues"] = [
        issue for issue in _run_issues if not serial_issue_is_evidence_absent(issue)
    ]
    # Every outgoing control action with its caller, so an unexpected transport press is
    # attributable from the report instead of inferred from its effect on the device.
    assertions["transport_press_count"] = _transport_press_count()
    assertions["control_actions"] = _control_action_log()
    assertions["run_end_transport_stop"] = run_end_stop_gesture

    run_finished = datetime.now()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    stamp = run_finished.strftime("%Y%m%d_%H%M%S")
    report_path = args.out_dir / f"host_midi_automation_baseline_{stamp}.json"
    config_for_report = dict(vars(args))
    config_for_report["out_dir"] = str(config_for_report["out_dir"])
    if config_for_report.get("serial_log_path") is not None:
        config_for_report["serial_log_path"] = str(config_for_report["serial_log_path"])
    if config_for_report.get("verify_serial_log") is not None:
        config_for_report["verify_serial_log"] = str(config_for_report["verify_serial_log"])
    if config_for_report.get("follow_serial_log") is not None:
        config_for_report["follow_serial_log"] = str(config_for_report["follow_serial_log"])

    report = {
        "started_at": run_started.isoformat(),
        "finished_at": run_finished.isoformat(),
        "config": config_for_report,
        "per_track_stats": per_track_stats,
        "assertions": assertions,
        "overall_ok": overall_ok,
        "hitl_report": hitl_report.as_dict(),
    }
    if args.serial_port:
        serial_log_path = args.serial_log_path
        if serial_log_path is None:
            serial_log_path = args.out_dir / f"host_midi_automation_serial_{stamp}.log"
        serial_log_path.parent.mkdir(parents=True, exist_ok=True)
        from hitl.stimuli import prepend_hitl_header, stimulus_for_base_preset, run_stimulus

        log_lines = list(serial_lines)
        spec = stimulus_for_base_preset(getattr(args, "preset", None))
        if spec is not None and not any("#HITL,STIMULUS," in line for line in log_lines):
            log_lines = prepend_hitl_header(log_lines, run_stimulus(spec))
        serial_log_path.write_text("\n".join(log_lines) + ("\n" if log_lines else ""), encoding="utf-8")
        report["serial_log_path"] = str(serial_log_path)
    elif _serial_follow_active(args) and serial_lines:
        report["serial_follow_line_count"] = len(serial_lines)
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print("\nRun summary:")
    print(f"  Tracks run: {args.track_count} (from {args.first_track_index})")
    print(f"  MIDI in messages observed: {midi_in_messages}")
    if verification_lines:
        print(f"  #CAP lines observed: {cap_lines_count}")
        print(f"  RECA count: {reca_count}, RECS count: {recs_count}")
        if args.undo_redo_after_overdub_stop:
            print(
                "  Undo/Redo after overdub-stop logs: "
                f"undo={undo_log_count} redo={redo_log_count} (min {undo_redo_expected_min})"
            )
        if args.clear_before_record:
            print(
                "  Clear undo prune check: "
                f"found={clear_undo_prune.get('found')} "
                f"remaining_zero={clear_undo_prune.get('remaining_zero')} "
                f"remaining={clear_undo_prune.get('remaining')}"
            )
        for row in transition_checks:
            st_actual = row.get("st_actual", row["actual"])
            if st_actual != row["actual"]:
                print(
                    f"  {row['from']}->{row['to']}: {row['actual']} "
                    f"(ST {st_actual}, min {row['expected_min']})"
                )
            else:
                print(f"  ST {row['from']}->{row['to']}: {row['actual']} (min {row['expected_min']})")
        if serial_verification is not None and serial_verification.get("successor_reentry", {}).get(
            "probe_requested"
        ):
            sr = serial_verification["successor_reentry"]
            print(
                "  VERIFY successor reentry: "
                f"predecessor_stop={sr.get('predecessor_stop_ts')} "
                f"predecessor_ready={sr.get('predecessor_ready_ts')} "
                f"successor_start={sr.get('successor_start_ts')} "
                f"overlap={sr.get('overlap_ok')} denied_stop={sr.get('denied_stop_ok')}"
            )
        if serial_verification is not None:
            rv = serial_verification["record_phase"]
            ov = serial_verification["overdub_phase"]
            rf = serial_verification["record_first_note_offset"]
            of = serial_verification["overdub_first_note_offset"]
            print(
                "  VERIFY record on/off/open/out/seq: "
                f"{rv['note_on_count']}/{rv['note_off_count']}/{rv['unmatched_open_notes']}/"
                f"{rv['out_of_range_count']}/{rv['sequence_mismatch_count']}"
            )
            print(
                "  VERIFY overdub on/off/open/out/seq: "
                f"{ov['note_on_count']}/{ov['note_off_count']}/{ov['unmatched_open_notes']}/"
                f"{ov['out_of_range_count']}/{ov['sequence_mismatch_count']}"
            )
            second_ov = serial_verification.get("second_overdub_phase")
            if second_ov is not None:
                print(
                    "  VERIFY second overdub on/off/open/out/seq: "
                    f"{second_ov['note_on_count']}/{second_ov['note_off_count']}/"
                    f"{second_ov['unmatched_open_notes']}/{second_ov['out_of_range_count']}/"
                    f"{second_ov['sequence_mismatch_count']}"
                )
            print(
                "  VERIFY first-note capture latency clocks (record/overdub): "
                f"{rf.get('capture_latency_clocks', rf['offset_clocks'])}/"
                f"{of.get('capture_latency_clocks', of['offset_clocks'])} "
                f"(max {args.record_first_note_max_clocks}/{args.overdub_first_note_max_clocks})"
            )
            if (
                of.get("phase_start_delay_clocks")
                and int(of["phase_start_delay_clocks"]) > 0
                and of.get("offset_clocks") is not None
            ):
                print(
                    "    overdub raw offset clocks (ST entry → first note, incl. grid delay): "
                    f"{of['offset_clocks']} (delay {of['phase_start_delay_clocks']})"
                )
            record_loop_length = serial_verification.get("record_loop_length")
            if record_loop_length and not record_loop_length.get("phase_disabled"):
                print(
                    "  VERIFY record loop length (final ticks): "
                    f"{record_loop_length.get('actual_final_length')}/"
                    f"{record_loop_length.get('expected_final_length')} "
                    f"(raw {record_loop_length.get('raw_length')})"
                )
            record_note_span = serial_verification.get("record_note_span")
            if record_note_span and not record_note_span.get("phase_disabled"):
                print(
                    "  VERIFY record note span (raw ticks): "
                    f"{record_note_span.get('actual_raw_length')}/"
                    f"{record_note_span.get('expected_min_raw_length')} "
                    f"(expected span {record_note_span.get('expected_span_ticks')})"
                )
            stored_record_grid = serial_verification.get("stored_record_grid")
            if stored_record_grid and not stored_record_grid.get("phase_disabled"):
                print(
                    "  VERIFY stored record grid (REVT ticks): "
                    f"count={stored_record_grid.get('note_on_count')} "
                    f"delta={stored_record_grid.get('min_delta')}-"
                    f"{stored_record_grid.get('max_delta')} "
                    f"bad={stored_record_grid.get('bad_delta_count')}/"
                    f"{stored_record_grid.get('bad_delta_budget')}"
                )
            record_stop_stage_trace = serial_verification.get("record_stop_stage_trace")
            if record_stop_stage_trace:
                slowest_stage = record_stop_stage_trace.get("slowest_completed_stage")
                slowest_name = "none"
                slowest_duration = 0
                if isinstance(slowest_stage, dict):
                    slowest_name = str(slowest_stage.get("stage", "none"))
                    slowest_duration = int(slowest_stage.get("duration_us", 0))
                print(
                    "  VERIFY record stop stages: "
                    f"first_missing={record_stop_stage_trace.get('first_missing_stage')} "
                    f"slowest={slowest_name}:{slowest_duration}us"
                )
            persistence_handoff = serial_verification.get("persistence_handoff")
            if persistence_handoff and not persistence_handoff.get("phase_disabled"):
                result_row = persistence_handoff.get("result") or {}
                print(
                    "  VERIFY persistence handoff: "
                    f"first_missing={persistence_handoff.get('first_missing_stage')} "
                    f"result={result_row.get('outcome')} "
                    f"duration_us={result_row.get('duration_us')}"
                )
            deferred_persist_nonblocking = serial_verification.get(
                "deferred_persist_nonblocking"
            )
            if deferred_persist_nonblocking:
                print(
                    "  VERIFY deferred persist nonblocking: "
                    f"loop_persist={deferred_persist_nonblocking.get('loop_persist_work_count')} "
                    f"sliced={deferred_persist_nonblocking.get('loop_persist_sliced')} "
                    f"drain={deferred_persist_nonblocking.get('sync_drain_count')} "
                    f"mo={deferred_persist_nonblocking.get('mo_during_loop_persist')} "
                    f"ok={deferred_persist_nonblocking.get('ok')}"
                )
            deferred_persist_large_loop_bounds = serial_verification.get(
                "deferred_persist_large_loop_bounds"
            )
            if deferred_persist_large_loop_bounds:
                print(
                    "  VERIFY deferred persist large-loop bounds: "
                    f"windows={deferred_persist_large_loop_bounds.get('loop_persist_windows')} "
                    f"progress={deferred_persist_large_loop_bounds.get('progress_ok')} "
                    f"max_pers={deferred_persist_large_loop_bounds.get('max_pers_work_us')}us "
                    f"max_save={deferred_persist_large_loop_bounds.get('max_persist_save_us')}us "
                    f"active={deferred_persist_large_loop_bounds.get('active_snapshot_ok')} "
                    f"stop={deferred_persist_large_loop_bounds.get('stop_path_ok')} "
                    f"ok={deferred_persist_large_loop_bounds.get('ok')}"
                )
            midi_boundary_timing = serial_verification.get("midi_boundary_timing")
            if midi_boundary_timing:
                print(
                    "  VERIFY MIDI-boundary timing: "
                    f"intervals={midi_boundary_timing.get('interval_counts')} "
                    f"stopping={len(midi_boundary_timing.get('overdub_stopping_segments') or [])} "
                    f"overflow_free={midi_boundary_timing.get('overflow_free')} "
                    f"call_sites={midi_boundary_timing.get('call_site_gate_ok')}"
                )
            ram2_headroom = serial_verification.get("ram2_headroom")
            if ram2_headroom and not ram2_headroom.get("phase_disabled"):
                min_sample = ram2_headroom.get("min_sample") or {}
                print(
                    "  VERIFY min free RAM2: "
                    f"{ram2_headroom.get('min_free_ram2_bytes')} bytes "
                    f"at {min_sample.get('source')}:{min_sample.get('stage')}/{min_sample.get('field')}"
                )
            record_stop_ram2_floor = serial_verification.get("record_stop_ram2_floor")
            if record_stop_ram2_floor and not record_stop_ram2_floor.get("phase_disabled"):
                print(
                    "  VERIFY record_stop RAM2 floor: "
                    f"heap_before={record_stop_ram2_floor.get('record_stop_heap_before')} "
                    f"floor={record_stop_ram2_floor.get('floor_bytes')} "
                    f"warn={record_stop_ram2_floor.get('warn_bytes')} "
                    f"ok={record_stop_ram2_floor.get('floor_ok')} "
                    f"warn_ok={record_stop_ram2_floor.get('warn_ok')}"
                )
            long_run_persistence_result = serial_verification.get("long_run_persistence_result")
            if long_run_persistence_result and not long_run_persistence_result.get("phase_disabled"):
                print(
                    "  VERIFY long-run save outcome stage: "
                    f"stage={long_run_persistence_result.get('stage')} "
                    f"outcome={long_run_persistence_result.get('outcome')} "
                    f"ok={long_run_persistence_result.get('result_ok')}"
                )
            overdub_wrap_storage = serial_verification.get("overdub_wrap_storage")
            if overdub_wrap_storage and not overdub_wrap_storage.get("phase_disabled"):
                print(
                    "  VERIFY overdub wrap storage: "
                    f"pairs={overdub_wrap_storage.get('wrap_pair_count')} "
                    f"sevt={overdub_wrap_storage.get('sevt_count')} "
                    f"ok={overdub_wrap_storage.get('pairs_ok')}"
                )
                for pair in overdub_wrap_storage.get("wrap_pairs", []):
                    print(
                        "    WRAP "
                        f"on={pair.get('on_tick')} off={pair.get('off_tick')} "
                        f"note={pair.get('note')} ch={pair.get('ch')} "
                        f"ok={pair.get('ok')}"
                    )
            capture_cleanup = serial_verification.get("capture_cleanup")
            if capture_cleanup is not None:
                print(
                    "  VERIFY capture cleanup (CLN): "
                    f"dedup={capture_cleanup.get('dedup_total')} "
                    f"minlen_pairs={capture_cleanup.get('minlen_pairs_total')} "
                    f"wrap_synth={capture_cleanup.get('wrap_synth_total')} "
                    f"ok={capture_cleanup.get('ok')}"
                )
                by_phase_kind = capture_cleanup.get("by_phase_kind") or {}
                for phase in sorted(by_phase_kind.keys()):
                    kinds = by_phase_kind[phase]
                    print(
                        f"    CLN {phase}: "
                        f"dedup={kinds.get('dedup', 0)} "
                        f"minlen={kinds.get('minlen', 0)} "
                        f"wrap_synth={kinds.get('wrap_synth', 0)}"
                    )
                for row in capture_cleanup.get("reconciliation", []):
                    print(
                        "    CLN reconcile "
                        f"{row.get('phase')}: sent={row.get('notes_sent')} "
                        f"dedup={row.get('dedup_events')} "
                        f"minlen={row.get('minlen_pairs')} "
                        f"wrap_synth={row.get('wrap_synth_offs')}"
                    )
            stored_overdub_span = serial_verification.get("stored_overdub_span")
            if stored_overdub_span and not stored_overdub_span.get("phase_disabled"):
                print(
                    "  VERIFY stored overdub span (SEVT ticks): "
                    f"count={stored_overdub_span.get('note_on_count')}/"
                    f"{stored_overdub_span.get('expected_note_on_count')} "
                    f"mem={stored_overdub_span.get('memory_note_count')} "
                    f"last={stored_overdub_span.get('last_tick')} "
                    f"min_span={stored_overdub_span.get('expected_min_span_ticks')} "
                    f"bars={stored_overdub_span.get('bars_reached')}/{stored_overdub_span.get('expected_bars')} "
                    f"count_ok={stored_overdub_span.get('count_ok')} "
                    f"span_ok={stored_overdub_span.get('span_ok')} "
                    f"bars_ok={stored_overdub_span.get('bars_match_ok')}"
                )
            stored_second_overdub_span = serial_verification.get("stored_second_overdub_span")
            if stored_second_overdub_span and not stored_second_overdub_span.get("phase_disabled"):
                print(
                    "  VERIFY stored second overdub span (SEVT ticks): "
                    f"count={stored_second_overdub_span.get('note_on_count')}/"
                    f"{stored_second_overdub_span.get('expected_note_on_count')} "
                    f"mem={stored_second_overdub_span.get('memory_note_count')} "
                    f"last={stored_second_overdub_span.get('last_tick')} "
                    f"min_span={stored_second_overdub_span.get('expected_min_span_ticks')} "
                    f"bars={stored_second_overdub_span.get('bars_reached')}/"
                    f"{stored_second_overdub_span.get('expected_bars')} "
                    f"count_ok={stored_second_overdub_span.get('count_ok')} "
                    f"span_ok={stored_second_overdub_span.get('span_ok')} "
                    f"bars_ok={stored_second_overdub_span.get('bars_match_ok')}"
                )
            display_verification = serial_verification.get("display_verification")
            if display_verification:
                print(
                    "  VERIFY display (DISP frame notes after overdub/transport stop): "
                    f"overdub_ok={display_verification.get('overdub_ok')} "
                    f"transport_ok={display_verification.get('transport_ok')}"
                )
                last_od = display_verification.get("snapshots_after_overdub") or []
                if last_od:
                    row = last_od[-1]
                    print(
                        "    DISP after overdub: "
                        f"state={row.get('state')} frame={row.get('frame_notes')} "
                        f"epoch={row.get('epoch_events')} visual={row.get('visual_notes')} "
                        f"buffer={row.get('buffer_events')}"
                    )
                last_ts = display_verification.get("snapshots_after_transport_stop") or []
                if last_ts:
                    row = last_ts[-1]
                    print(
                        "    DISP after transport stop: "
                        f"state={row.get('state')} frame={row.get('frame_notes')} "
                        f"epoch={row.get('epoch_events')} visual={row.get('visual_notes')} "
                        f"buffer={row.get('buffer_events')}"
                    )
                undo_redo_display = display_verification.get("undo_redo")
                if isinstance(undo_redo_display, dict) and undo_redo_display.get("undo_ts") is not None:
                    print(
                        "    DISP across undo/redo: "
                        f"before={undo_redo_display.get('frame_before_undo')} "
                        f"after_undo={undo_redo_display.get('frame_after_undo')} "
                        f"after_redo={undo_redo_display.get('frame_after_redo')}"
                    )
            verify_mode = serial_verification.get("verification_mode")
            if verify_mode == "runtime_human_log":
                print(
                    "  VERIFY mode: sparse capture "
                    "(INCONCLUSIVE_CAPTURE; host MIDI counts are not a firmware pass)"
                )
            if serial_verification["issues"]:
                print(f"  VERIFY issues: {', '.join(serial_verification['issues'])}")
            timing_warnings = serial_verification.get("timing_warnings") or []
            if timing_warnings:
                print(
                    "  VERIFY timing warnings (advisory; do not fail): "
                    f"{', '.join(timing_warnings)}"
                )
            advisory_issues = serial_verification.get("advisory_issues") or []
            if advisory_issues:
                print(
                    "  VERIFY advisory (TEMPORARY: SEVT arming fix pending; does not fail): "
                    f"{', '.join(advisory_issues)}"
                )
    if phase_note_failures:
        for row in phase_note_failures:
            print(
                "  PHASE FAIL: "
                f"track {row['track_index']} {row['phase']} notes={row['actual_notes']} "
                f"(min {row['expected_notes_min']})"
            )
    if phase_activation_failures:
        for row in phase_activation_failures:
            print(
                "  PHASE BLOCKED: "
                f"track {row['track_index']} {row['phase']} clocks={row['actual_clocks']} "
                f"reason={row['reason']}"
            )
    if not verification_lines:
        if serial_active:
            print("  Serial assertions requested but no serial lines were captured.")
        else:
            print("  Serial assertions skipped (no serial capture).")
    if serial_active and serial_error:
        print(f"  Serial error: {serial_error}")
    if abort_reason:
        print(f"  Abort reason: {abort_reason}")
    print(f"  Report: {report_path}")
    print(f"  Result: {hitl_report.verdict}" + (f" ({hitl_report.reason})" if hitl_report.reason else ""))
    return process_exit_code(hitl_report.verdict)


#: A record take's own start: `#CAP,<us>,RECA,<slot>,…`. The same tag appears inside a
#: `RING,record_stats,RECA,entered=…` row, so the row must *start* with it.
_RECA_ROW_RE = re.compile(r"^#CAP,\d+,RECA,")
#: The two successful stop forms the firmware emits (`s4f22-step8-e2` used the second), matching
#: `accepted_sequence_probe`'s `RECS_STOP_RE`.
_RECS_STOP_ROW_RE = re.compile(r"^#CAP,\d+,RECS,(?:stop|stopToStopped),")


def _record_take_row_index(lines: list[str]) -> Optional[int]:
    """Row index of the first record take's `RECA` receipt (the take the run scores)."""
    for index, line in enumerate(lines):
        if _RECA_ROW_RE.match(line):
            return index
    return None


def _next_record_take_row_index(lines: list[str], *, after_index: int) -> Optional[int]:
    """Row index of the next take's `RECA` once this take has stopped, or None.

    A `RECA` seen **before any** `RECS,stop` is the same take re-reported (or a
    `RING,record_stats` row), not a successor, so it does not close the span.
    """
    stopped = False
    for index in range(after_index + 1, len(lines)):
        line = lines[index]
        if _RECS_STOP_ROW_RE.match(line):
            stopped = True
            continue
        if stopped and _RECA_ROW_RE.match(line):
            return index
    return None
