// The Teensy 4.1's EEPROM (4,284 bytes), kept by the page between sessions.
#pragma once
#include <Arduino.h>
constexpr int kEmuEepromBytes = 4284;
extern uint8_t emuEeprom[kEmuEepromBytes];
extern uint32_t emuEepromWrites;
class EEPROMClass {
 public:
  uint8_t read(int i) const { return i >= 0 && i < kEmuEepromBytes ? emuEeprom[i] : 0xFF; }
  void write(int i, uint8_t v) { update(i, v); }
  void update(int i, uint8_t v) {
    if (i < 0 || i >= kEmuEepromBytes || emuEeprom[i] == v) return;
    emuEeprom[i] = v;
    ++emuEepromWrites;
  }
};
extern EEPROMClass EEPROM;
