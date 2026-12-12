// The USB host port (the DROID controller) as the firmware uses it. The member names the firmware reads from the
// driver's transmit state (`MidiPorts.h`: tx1_count, tx2_count, tx_size, txpipe) are those of USBHost_t36.
#pragma once
#include <Arduino.h>

struct Pipe_t {};

class USBHost {
 public:
  void begin() {}
  void Task() {}
};

class MIDIDeviceBase {
 public:
  explicit MIDIDeviceBase(USBHost&) {}
  bool read();
  uint8_t getType() const { return type_; }
  uint8_t getChannel() const { return channel_; }
  uint8_t getData1() const { return d1_; }
  uint8_t getData2() const { return d2_; }
  void send(uint8_t type, uint8_t d1, uint8_t d2, uint8_t channel);

 private:
  // An enumerated controller that always takes a packet: the pipe open, both transmit buffers empty.
  Pipe_t* txpipe = &pipe_;
  volatile uint8_t tx1_count = 0, tx2_count = 0;
  uint16_t tx_size = 512;
  Pipe_t pipe_;
  uint8_t type_ = 0, channel_ = 1, d1_ = 0, d2_ = 0;
};

class MIDIDevice_BigBuffer : public MIDIDeviceBase {
 public:
  explicit MIDIDevice_BigBuffer(USBHost& host) : MIDIDeviceBase(host) {}
};
