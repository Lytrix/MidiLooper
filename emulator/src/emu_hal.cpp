// The firmware's hardware, as the browser provides it: time, the serial console, the three MIDI ports, the encoder,
// EEPROM, the RTC, the registers and the OLED's frame transport. The display library's drawing (`SSD1322_GFX`) and
// wrapper (`SSD1322`) are the real sources; only the panel's SPI / DMA transport is replaced here.

#include <Arduino.h>
#include <EEPROM.h>
#include <Encoder.h>
#include <SPI.h>
#include <SSD1322.h>
#include <USBHost_t36.h>

#include "emu.h"

// ---- Time ---------------------------------------------------------------------------------------------------------
uint32_t micros() { return static_cast<uint32_t>(static_cast<uint64_t>(emu_now_us())); }
uint32_t millis() { return static_cast<uint32_t>(static_cast<uint64_t>(emu_now_us() / 1000.0)); }
void delayMicroseconds(uint32_t us) {
  const double until = emu_now_us() + us;
  while (emu_now_us() < until) {
  }
}
void delay(uint32_t ms) { delayMicroseconds(ms * 1000u); }

// ---- Pins ---------------------------------------------------------------------------------------------------------
static bool gEncoderDown = false;
long emuEncoderCount = 0;
void pinMode(uint8_t, uint8_t) {}
void digitalWrite(uint8_t, uint8_t) {}
uint8_t digitalRead(uint8_t pin) { return pin == 31 && gEncoderDown ? LOW : HIGH; }  // the push, to ground
extern "C" EMU_EXPORT(emu_encoder_turn) void emu_encoder_turn(int32_t detents) { emuEncoderCount += detents * 4; }
extern "C" EMU_EXPORT(emu_encoder_button) void emu_encoder_button(int32_t down) { gEncoderDown = down != 0; }

// ---- Print --------------------------------------------------------------------------------------------------------
size_t Print::printf(const char* fmt, ...) {
  char buf[512];
  va_list ap;
  va_start(ap, fmt);
  int n = vsnprintf(buf, sizeof buf, fmt, ap);
  va_end(ap);
  if (n < 0) return 0;
  if (n >= static_cast<int>(sizeof buf)) n = sizeof buf - 1;
  return write(reinterpret_cast<const uint8_t*>(buf), static_cast<size_t>(n));
}

// ---- USB serial ---------------------------------------------------------------------------------------------------
namespace {
template <typename T, uint32_t N>
struct Ring {
  T items[N];
  uint32_t head = 0, tail = 0;
  bool empty() const { return head == tail; }
  uint32_t size() const { return head - tail; }
  bool push(const T& v) {
    if (head - tail == N) return false;
    items[head++ % N] = v;
    return true;
  }
  T pop() { return items[tail++ % N]; }
};
Ring<uint8_t, 4096> gSerialRx;
Ring<uint8_t, 4096> gDinRx;
Ring<uint32_t, 2048> gUsbRx, gHostRx;
uint8_t gSerialTx[1024];
uint32_t gSerialTxN = 0;
void flushSerial() {
  if (gSerialTxN != 0) emu_serial_tx(gSerialTx, gSerialTxN);
  gSerialTxN = 0;
}
}  // namespace

usb_serial_class Serial;
int usb_serial_class::available() { return static_cast<int>(gSerialRx.size()); }
int usb_serial_class::read() { return gSerialRx.empty() ? -1 : gSerialRx.pop(); }
void usb_serial_class::flush() { flushSerial(); }
size_t usb_serial_class::write(uint8_t b) {
  gSerialTx[gSerialTxN++] = b;
  if (b == '\n' || gSerialTxN == sizeof gSerialTx) flushSerial();
  return 1;
}
size_t usb_serial_class::write(const uint8_t* data, size_t n) {
  for (size_t i = 0; i < n; ++i) write(data[i]);
  return n;
}
extern "C" EMU_EXPORT(emu_serial_rx) void emu_serial_rx(uint32_t byte) { gSerialRx.push(static_cast<uint8_t>(byte)); }

// ---- DIN (Serial8): bytes in, messages out, the transmit buffer draining at the wire's rate --------------------------
HardwareSerial Serial8{8};
int HardwareSerial::available() { return static_cast<int>(gDinRx.size()); }
int HardwareSerial::read() { return gDinRx.empty() ? -1 : gDinRx.pop(); }
uint32_t HardwareSerial::pending(uint32_t nowUs) {
  const uint32_t usPerByte = 10000000u / baud_;  // start, 8 data, stop
  const uint32_t sent = (nowUs - drainedAtUs_) / usPerByte;
  if (sent >= queued_) {
    queued_ = 0;
    drainedAtUs_ = nowUs;
  } else {
    queued_ -= sent;
    drainedAtUs_ += sent * usPerByte;
  }
  return queued_;
}
int HardwareSerial::availableForWrite() { return static_cast<int>(capacity_ - pending(micros())); }
size_t HardwareSerial::write(uint8_t b) {
  if (pending(micros()) < capacity_) ++queued_;
  if (b >= 0xF8) {
    emu_midi_tx(emu::kDin, b, 0, 0);
  } else if (b & 0x80) {
    status_ = b;
    have_ = 0;
  } else if (status_ != 0) {
    data_[have_++] = b;
    const uint8_t type = status_ & 0xF0;
    const uint8_t need = (type == 0xC0 || type == 0xD0) ? 1 : 2;
    if (have_ >= need) {
      emu_midi_tx(emu::kDin, status_, data_[0], need == 2 ? data_[1] : 0);
      have_ = 0;
    }
  }
  return 1;
}

// ---- The USB device and USB host MIDI ports -----------------------------------------------------------------------
namespace emu {
bool midiPop(Port port, uint8_t& status, uint8_t& d1, uint8_t& d2) {
  auto& q = port == kUsbDevice ? gUsbRx : gHostRx;
  if (q.empty()) return false;
  const uint32_t m = q.pop();
  status = static_cast<uint8_t>(m);
  d1 = static_cast<uint8_t>(m >> 8);
  d2 = static_cast<uint8_t>(m >> 16);
  return true;
}
}  // namespace emu

/// A message arriving on a port: DIN as its bytes, the USB ports as messages.
extern "C" EMU_EXPORT(emu_midi_rx) void emu_midi_rx(uint32_t port, uint32_t status, uint32_t d1, uint32_t d2) {
  if (port == emu::kDin) {
    gDinRx.push(static_cast<uint8_t>(status));
    if (status >= 0xF0) return;
    gDinRx.push(static_cast<uint8_t>(d1));
    const uint32_t type = status & 0xF0;
    if (type != 0xC0 && type != 0xD0) gDinRx.push(static_cast<uint8_t>(d2));
    return;
  }
  (port == emu::kUsbDevice ? gUsbRx : gHostRx).push(status | d1 << 8 | d2 << 16);
}

usb_midi_class usbMIDI;
bool usb_midi_class::read() {
  uint8_t s;
  if (!emu::midiPop(emu::kUsbDevice, s, d1_, d2_)) return false;
  type_ = s >= 0xF0 ? s : static_cast<uint8_t>(s & 0xF0);
  channel_ = static_cast<uint8_t>((s & 0x0F) + 1);
  return true;
}
void usb_midi_class::send(uint8_t type, uint8_t d1, uint8_t d2, uint8_t channel, uint8_t) {
  emu_midi_tx(emu::kUsbDevice, (type & 0xF0u) | ((channel - 1u) & 0x0Fu), d1, d2);
}
void usb_midi_class::sendRealTime(uint8_t type, uint8_t) { emu_midi_tx(emu::kUsbDevice, type, 0, 0); }

bool MIDIDeviceBase::read() {
  uint8_t s;
  if (!emu::midiPop(emu::kUsbHost, s, d1_, d2_)) return false;
  type_ = s >= 0xF0 ? s : static_cast<uint8_t>(s & 0xF0);
  channel_ = static_cast<uint8_t>((s & 0x0F) + 1);
  return true;
}
void MIDIDeviceBase::send(uint8_t type, uint8_t d1, uint8_t d2, uint8_t channel) {
  emu_midi_tx(emu::kUsbHost, (type & 0xF0u) | ((channel - 1u) & 0x0Fu), d1, d2);
}

// ---- EEPROM, RTC, crash report, registers ---------------------------------------------------------------------------
uint8_t emuEeprom[kEmuEepromBytes];
uint32_t emuEepromWrites = 0;
EEPROMClass EEPROM;
namespace {
struct EepromErased {
  EepromErased() { std::memset(emuEeprom, 0xFF, sizeof emuEeprom); }
} gEepromErased;
double gRtcOffset = 0;  // `rtc_set` moves the clock from the computer's
}  // namespace
extern "C" EMU_EXPORT(emu_eeprom_ptr) uint8_t* emu_eeprom_ptr() { return emuEeprom; }
extern "C" EMU_EXPORT(emu_eeprom_writes) uint32_t emu_eeprom_writes() { return emuEepromWrites; }

unsigned long rtc_get() { return static_cast<unsigned long>(emu_local_unix() + gRtcOffset); }
void rtc_set(unsigned long t) { gRtcOffset = static_cast<double>(t) - emu_local_unix(); }

CrashReportClass CrashReport;
SPIClass SPI;
uint32_t emuReg[16] = {0, 0, 0, 0, 0, 0x1 /* SRC_SRSR: a power-on reset */, 0, 0, 0, 0x00080008 /* serial primed */};
volatile uint8_t usb_configuration = 1;
extern "C" void usb_isr(void) {}
void EmuResetRegister::operator=(uint32_t v) const {
  if (v != 0x05FA0004) return;
  flushSerial();
  emu_reset();
}

// ---- The OLED's transport: a frame sent is a frame the page shows ---------------------------------------------------
namespace {
uint8_t gFrame[FRAMEBUFFER_SIZE];  // the frame on the glass, 4 bits a pixel, two pixels a byte
uint32_t gFrameSeq = 0;
uint32_t gTransferStartUs = 0;
constexpr uint32_t kTransferUs = 3300;  // 8,192 bytes at 20 MHz
void show(const uint8_t* fb) {
  std::memcpy(gFrame, fb, sizeof gFrame);
  ++gFrameSeq;
}
}  // namespace
extern "C" EMU_EXPORT(emu_frame_ptr) uint8_t* emu_frame_ptr() { return gFrame; }
extern "C" EMU_EXPORT(emu_frame_seq) uint32_t emu_frame_seq() { return gFrameSeq; }

SSD1322_HW_DRIVER::SSD1322_HW_DRIVER(int cs, int dc, int reset, uint32_t clock)
    : OLED_CS(cs), OLED_DC(dc), OLED_RESET(reset), _spi_clock(clock) {}
void SSD1322_HW_DRIVER::setSPIClock(uint32_t clock) { _spi_clock = clock; }
void SSD1322_HW_DRIVER::SSD1322_HW_drive_CS_low() {}
void SSD1322_HW_DRIVER::SSD1322_HW_drive_CS_high() {}
void SSD1322_HW_DRIVER::SSD1322_HW_drive_DC_low() {}
void SSD1322_HW_DRIVER::SSD1322_HW_drive_DC_high() {}
void SSD1322_HW_DRIVER::SSD1322_HW_drive_RESET_low() {}
void SSD1322_HW_DRIVER::SSD1322_HW_drive_RESET_high() {}
void SSD1322_HW_DRIVER::SSD1322_HW_SPI_send_byte(uint8_t) {}
void SSD1322_HW_DRIVER::SSD1322_HW_SPI_send_array(uint8_t*, uint32_t) {}
void SSD1322_HW_DRIVER::SSD1322_HW_msDelay(uint32_t) {}

SSD1322_API::SSD1322_API(SSD1322_HW_DRIVER* driver) : driver_instance(driver) { std::memset(framebuffer, 0, sizeof framebuffer); }
void SSD1322_API::begin() {}
void SSD1322_API::SSD1322_API_command(uint8_t) {}
void SSD1322_API::SSD1322_API_data(uint8_t) {}
void SSD1322_API::SSD1322_API_init() {}
void SSD1322_API::setPageFlip(bool on) { flip_ = on; }
void SSD1322_API::showWrittenPage() {}
void SSD1322_API::sendFullFrameBlocking() { show(framebuffer); }
bool SSD1322_API::beginDMA(uint32_t) {
  dmaHealth_.markInitialized(true);
  return true;
}
bool SSD1322_API::pollDisplayTransfer() {
  if (!dmaActive_) return false;
  if (micros() - gTransferStartUs < kTransferUs) return false;
  dmaActive_ = false;
  dmaHealth_.onTransferComplete();
  return true;
}
uint8_t* SSD1322_API::getFrameBuffer() { return framebuffer; }
size_t SSD1322_API::getFrameBufferSize() const { return FRAMEBUFFER_SIZE; }
void SSD1322_API::display() {
  pollDisplayTransfer();
  if (dmaActive_) return;
  show(framebuffer);  // the frame as drawn when the transfer starts, as the DMA copy on the device
  dmaActive_ = true;
  gTransferStartUs = micros();
  dmaStartedAtMs_ = millis();
}
