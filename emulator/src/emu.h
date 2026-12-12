// The emulator's boundary with the page (`web/worker.js`): what the firmware's hardware shim asks of the browser
// (imports) and state the page reads or sets directly (exports are defined where they are implemented).

#pragma once

#include <cstdint>

#define EMU_IMPORT(name) __attribute__((import_module("emu"), import_name(#name)))
#define EMU_EXPORT(name) __attribute__((export_name(#name), used))

extern "C" {
/// Microseconds since the firmware booted.
EMU_IMPORT(now_us) double emu_now_us();
/// The computer's local time as Unix seconds (the Teensy loader sets the RTC to local time).
EMU_IMPORT(local_unix) double emu_local_unix();
/// Bytes the firmware printed on USB serial.
EMU_IMPORT(serial_tx) void emu_serial_tx(const uint8_t* data, uint32_t n);
/// A MIDI message leaving a port.
EMU_IMPORT(midi_tx) void emu_midi_tx(uint32_t port, uint32_t status, uint32_t d1, uint32_t d2);
/// The firmware asked for a reset: the page stops this instance and boots a new one. Does not return.
EMU_IMPORT(reset) void emu_reset();
}

namespace emu {
enum Port : uint32_t { kDin = 0, kUsbDevice = 1, kUsbHost = 2 };
/// A received message waiting on a port (false: none).
bool midiPop(Port port, uint8_t& status, uint8_t& d1, uint8_t& d2);
}  // namespace emu
