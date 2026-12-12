// The Teensy core as the emulator provides it: just what the engine firmware (`src/`) uses, backed by the browser
// (see `emulator/src/emu_hal.cpp`). The firmware sources are compiled unchanged against this header.

#pragma once

#include <cmath>
#include <cstdarg>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>

// ---- Placement attributes: one flat memory in the emulator --------------------------------------------------------
#define DMAMEM
#define EXTMEM
#define FLASHMEM
#define FASTRUN
#define PROGMEM

// ---- Time ---------------------------------------------------------------------------------------------------------
uint32_t micros();
uint32_t millis();
void delay(uint32_t ms);
void delayMicroseconds(uint32_t us);

// ---- Pins (only the encoder's push is read) -------------------------------------------------------------------------
enum : uint8_t { LOW = 0, HIGH = 1 };
enum : uint8_t { INPUT = 0, OUTPUT = 1, INPUT_PULLUP = 2 };
void pinMode(uint8_t pin, uint8_t mode);
uint8_t digitalRead(uint8_t pin);
void digitalWrite(uint8_t pin, uint8_t value);

// ---- Print and the serial ports -----------------------------------------------------------------------------------
class Print;
class Printable {
 public:
  virtual size_t printTo(Print& p) const = 0;
};

class Print {
 public:
  virtual size_t write(uint8_t b) = 0;
  virtual size_t write(const uint8_t* data, size_t n) {
    for (size_t i = 0; i < n; ++i) write(data[i]);
    return n;
  }
  size_t write(const char* s) { return write(reinterpret_cast<const uint8_t*>(s), std::strlen(s)); }
  size_t print(const char* s) { return write(s); }
  size_t print(char c) { return write(static_cast<uint8_t>(c)); }
  size_t print(int v) { return printf("%d", v); }
  size_t print(unsigned v) { return printf("%u", v); }
  size_t print(long v) { return printf("%ld", v); }
  size_t print(unsigned long v) { return printf("%lu", v); }
  size_t print(double v) { return printf("%.2f", v); }
  size_t print(const Printable& p) { return p.printTo(*this); }
  size_t println() { return write("\r\n"); }
  template <typename T>
  size_t println(const T& v) {
    const size_t n = print(v);
    return n + println();
  }
  size_t printf(const char* fmt, ...) __attribute__((format(printf, 2, 3)));
};

/// The USB serial port (the console): output to the page's console pane, input from its command line.
class usb_serial_class : public Print {
 public:
  using Print::write;
  void begin(long) {}
  explicit operator bool() const { return true; }
  int available();
  int read();
  void flush();
  size_t write(uint8_t b) override;
  size_t write(const uint8_t* data, size_t n) override;
};
extern usb_serial_class Serial;

/// A hardware UART. Serial8 is DIN MIDI: its transmit buffer drains at 31,250 baud, as the wire does.
class HardwareSerial : public Print {
 public:
  using Print::write;
  explicit HardwareSerial(uint8_t port) : port_(port) {}
  void begin(uint32_t baud) { baud_ = baud; }
  void addMemoryForWrite(void*, size_t bytes) { capacity_ += static_cast<uint32_t>(bytes); }
  int available();
  int read();
  int availableForWrite();
  size_t write(uint8_t b) override;

 private:
  uint32_t pending(uint32_t nowUs);
  uint8_t port_;
  uint32_t baud_ = 31250, capacity_ = 40;
  uint32_t queued_ = 0, drainedAtUs_ = 0;
  uint8_t status_ = 0, data_[2] = {}, have_ = 0;
};
extern HardwareSerial Serial8;

// ---- The USB device's MIDI port (the computer) ---------------------------------------------------------------------
class usb_midi_class {
 public:
  enum : uint8_t { Clock = 0xF8, Start = 0xFA, Continue = 0xFB, Stop = 0xFC, ActiveSensing = 0xFE };
  bool read();
  uint8_t getType() const { return type_; }
  uint8_t getChannel() const { return channel_; }
  uint8_t getData1() const { return d1_; }
  uint8_t getData2() const { return d2_; }
  void send(uint8_t type, uint8_t d1, uint8_t d2, uint8_t channel, uint8_t cable = 0);
  void sendProgramChange(uint8_t program, uint8_t channel, uint8_t cable = 0) { send(0xC0, program, 0, channel, cable); }
  void sendRealTime(uint8_t type, uint8_t cable = 0);
  void send_now() {}

 private:
  uint8_t type_ = 0, channel_ = 1, d1_ = 0, d2_ = 0;
};
extern usb_midi_class usbMIDI;

// ---- Crash report and breadcrumbs ---------------------------------------------------------------------------------
class CrashReportClass : public Printable {
 public:
  void breadcrumb(unsigned n, uint32_t value) {
    if (n >= 1 && n <= 6) crumbs[n] = value;
  }
  explicit operator bool() const { return false; }
  size_t printTo(Print&) const override { return 0; }
  uint32_t crumbs[8] = {};
};
extern CrashReportClass CrashReport;

// ---- The real-time clock (local time, as the Teensy loader sets it) -----------------------------------------------
unsigned long rtc_get();
void rtc_set(unsigned long t);

// ---- Registers the firmware touches: plain variables, except the reset request ------------------------------------
struct EmuResetRegister {
  void operator=(uint32_t v) const;  // 0x05FA0004 (SYSRESETREQ): the page reboots the firmware
};
extern uint32_t emuReg[16];
#define WDOG1_WSR emuReg[0]
#define WDOG1_WICR emuReg[1]
#define WDOG1_WCR emuReg[2]
#define WDOG1_WMCR emuReg[3]
#define CCM_CCGR3 emuReg[4]
#define SRC_SRSR emuReg[5]
#define USB1_PORTSC1 emuReg[6]
#define USB1_USBSTS emuReg[7]
#define USB1_USBINTR emuReg[8]
#define USB1_ENDPTSTATUS emuReg[9]
#define SCB_AIRCR (EmuResetRegister{})
#define CCM_CCGR3_WDOG1(n) (static_cast<uint32_t>(n) << 16)
#define CCM_CCGR_ON 3u
#define WDOG_WCR_WT(n) (static_cast<uint16_t>(n) << 8)
#define WDOG_WCR_WDBG (1u << 1)
#define WDOG_WCR_WDE (1u << 2)
#define WDOG_WCR_SRS (1u << 4)
#define WDOG_WCR_WDA (1u << 5)
#define SRC_SRSR_WDOG_RST_B 0x10u
extern volatile uint8_t usb_configuration;

enum IRQ_NUMBER_t { IRQ_WDOG1 = 92, IRQ_USB1 = 113 };
inline void attachInterruptVector(IRQ_NUMBER_t, void (*)()) {}
#define NVIC_SET_PRIORITY(irq, prio) ((void)0)
#define NVIC_ENABLE_IRQ(irq) ((void)0)
#define NVIC_IS_ENABLED(irq) (1u)
#define NVIC_IS_PENDING(irq) (0u)
inline void __disable_irq() {}
inline void __enable_irq() {}
