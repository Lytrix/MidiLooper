// The SD library (SdFat underneath) as the firmware uses it, over the emulator's card: a directory of files, each one
// contiguous run of sectors, and the card's sectors themselves (`emu_card.cpp`). The page keeps the card between
// sessions; the real device's card is never involved.
#pragma once
#include <Arduino.h>

constexpr uint8_t BUILTIN_SDCARD = 254;
constexpr uint8_t FILE_READ = 0, FILE_WRITE = 1;
constexpr int O_RDONLY = 0x00, O_WRONLY = 0x01, O_RDWR = 0x02, O_CREAT = 0x40, O_TRUNC = 0x200;

class SdioCard {
 public:
  bool readSector(uint32_t sector, uint8_t* dst);
  bool readSectors(uint32_t sector, uint8_t* dst, size_t n);
  bool writeSector(uint32_t sector, const uint8_t* src);
  bool syncDevice() { return true; }
  bool stopTransmission(bool) { return true; }
  bool writeStart(uint32_t sector) {
    stream_ = sector;
    return true;
  }
  bool writeData(const uint8_t* src) { return writeSector(stream_++, src); }
  bool isBusy() { return false; }

 private:
  uint32_t stream_ = 0;
};
using SdCard = SdioCard;

/// An open file or directory (SdFat's FsFile and the SD library's File are one here).
class FsFile {
 public:
  FsFile() = default;
  explicit operator bool() const { return entry_ >= 0; }
  uint64_t fileSize() const;
  uint64_t size() const { return fileSize(); }
  bool preAllocate(uint64_t bytes);
  bool contiguousRange(uint32_t* begin, uint32_t* end);
  int read(void* dst, size_t n);
  size_t write(const void* src, size_t n);
  bool isDirectory() const;
  const char* name() const;
  FsFile openNextFile();
  void close() { entry_ = -1; }

 private:
  friend class SdFs;
  friend class SDClass;
  int entry_ = -1;
  uint64_t pos_ = 0;
  int next_ = 0;  // a directory's next entry
};
using File = FsFile;

class SdFs {
 public:
  FsFile open(const char* path, int oflag = O_RDONLY);
  bool rename(const char* from, const char* to);
  bool remove(const char* path);
  SdioCard* card() { return &card_; }
  uint8_t sdErrorCode() const { return 0; }
  uint32_t sdErrorData() const { return 0; }
  uint8_t fatType() const { return 32; }
  uint32_t sectorsPerCluster() const { return 64; }
  uint32_t clusterCount() const;
  int32_t freeClusterCount() const;

 private:
  SdioCard card_;
};

class SDClass {
 public:
  bool begin(uint8_t cs);
  bool exists(const char* path);
  bool mkdir(const char* path);
  File open(const char* path, uint8_t mode = FILE_READ);
  SdFs sdfs;
};
extern SDClass SD;
