// The quadrature encoder (four counts a detent), turned from the page.
#pragma once
#include <Arduino.h>
extern long emuEncoderCount;
class Encoder {
 public:
  Encoder(uint8_t, uint8_t) {}
  long read() const { return emuEncoderCount; }
};
