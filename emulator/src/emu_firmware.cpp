// The engine firmware for the browser: `src/main.cpp`, unchanged, compiled against the hardware shim (`shim/`), and
// the entry points the page drives it with. One compilation unit, as on the device.

#include <algorithm>
#include <climits>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <type_traits>
#include <utility>

#include <Arduino.h>

#include "emu.h"

// The firmware's two pieces of inline ARM assembly (the reset's barrier, the watchdog's naked handler) are written
// `asm volatile(...)`; here they become an empty statement. Nothing else in the firmware writes `volatile(`.
#define volatile(...) ("")

#include "../../src/main.cpp"

#undef volatile

extern "C" {

EMU_EXPORT(emu_setup) void emu_setup() { setup(); }

/// Main-loop passes until `budgetUs` has gone by (at least one): the page yields to its own events between calls.
EMU_EXPORT(emu_run) uint32_t emu_run(uint32_t budgetUs) {
  const uint32_t start = micros();
  uint32_t passes = 0;
  do {
    loop();
    ++passes;
  } while (micros() - start < budgetUs);
  Serial.flush();
  return passes;
}

/// What the page shows beside the panel: bit 0 the transport runs, bit 1 it follows an external clock.
EMU_EXPORT(emu_transport) uint32_t emu_transport() {
  return (fw.clock.running() ? 1u : 0u) | (fw.clock.external() ? 2u : 0u);
}
EMU_EXPORT(emu_tick) uint32_t emu_tick() { return fw.lastTick; }
EMU_EXPORT(emu_us_per_tick) uint32_t emu_us_per_tick() { return fw.clock.usPerTick(); }
}
