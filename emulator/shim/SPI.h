// SPI as the display library's headers need it; the emulated panel takes whole frames (`emu_hal.cpp`).
#pragma once
#include <Arduino.h>
class SPIClass {
 public:
  void begin() {}
};
extern SPIClass SPI;
