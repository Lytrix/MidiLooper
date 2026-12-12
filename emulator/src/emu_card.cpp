// The emulator's SD card behind the SD library shim (`shim/SD.h`): a directory of files, each one contiguous run of
// sectors, over a sparse sector store (a preallocated store or library costs nothing until written). The page saves
// and restores the whole card as one image (`emu_card_snapshot` / `emu_card_restore`).

#include <SD.h>

#include <cstring>
#include <map>
#include <memory>
#include <string>
#include <unordered_map>
#include <vector>

#include "emu.h"

namespace {

constexpr uint32_t kSector = 512;
constexpr uint32_t kCardSectors = 62333952;      // a 32 GB card
constexpr uint32_t kFirstDataSector = 8192;
constexpr uint32_t kGrowSectors = 4096;          // room a file written through the file system gets (2 MiB)

struct Entry {
  std::string path;  // as created, upper-case compared ("/ENGINE/STORE.BIN")
  bool dir = false, removed = false;
  uint64_t size = 0;
  uint32_t first = 0, sectors = 0;  // the contiguous run (0: none yet)
};

struct Card {
  bool present = true;
  std::vector<Entry> entries;
  std::unordered_map<uint32_t, std::unique_ptr<uint8_t[]>> sectors;
  uint32_t nextFree = kFirstDataSector;
  uint32_t generation = 0;  // counts writes: the page saves the card when it has changed
  std::vector<uint8_t> snapshot;
} gCard;

std::string key(const char* path) {
  std::string k = path != nullptr ? path : "";
  if (k.empty() || k[0] != '/') k.insert(k.begin(), '/');
  while (k.size() > 1 && k.back() == '/') k.pop_back();
  for (char& c : k)
    if (c >= 'a' && c <= 'z') c = static_cast<char>(c - 32);
  return k;
}
std::string keyOf(const Entry& e) { return key(e.path.c_str()); }

int find(const char* path) {
  const std::string k = key(path);
  if (k == "/") return -2;  // the root
  for (size_t i = 0; i < gCard.entries.size(); ++i)
    if (!gCard.entries[i].removed && keyOf(gCard.entries[i]) == k) return static_cast<int>(i);
  return -1;
}
bool parentExists(const std::string& k) {
  const size_t slash = k.rfind('/');
  if (slash == 0 || slash == std::string::npos) return true;
  const int p = find(k.substr(0, slash).c_str());
  return p >= 0 && gCard.entries[static_cast<size_t>(p)].dir;
}
int create(const char* path, bool dir) {
  std::string p = path;
  if (p.empty() || p[0] != '/') p.insert(p.begin(), '/');
  if (!parentExists(key(path))) return -1;
  Entry e;
  e.path = p;
  e.dir = dir;
  gCard.entries.push_back(e);
  ++gCard.generation;
  return static_cast<int>(gCard.entries.size() - 1);
}
bool reserve(Entry& e, uint32_t sectors) {
  if (e.sectors >= sectors) return true;
  if (e.sectors != 0 && e.first + e.sectors != gCard.nextFree) return false;  // not the last run: cannot grow in place
  if (e.sectors == 0) e.first = gCard.nextFree;
  if (e.first + sectors > kCardSectors) return false;
  e.sectors = sectors;
  gCard.nextFree = e.first + sectors;
  return true;
}
uint8_t* sectorFor(uint32_t s, bool make) {
  auto it = gCard.sectors.find(s);
  if (it != gCard.sectors.end()) return it->second.get();
  if (!make) return nullptr;
  auto& p = gCard.sectors[s];
  p.reset(new uint8_t[kSector]());
  return p.get();
}
bool readBytes(const Entry& e, uint64_t pos, uint8_t* dst, size_t n) {
  for (size_t done = 0; done < n;) {
    const uint64_t at = pos + done;
    const uint32_t off = static_cast<uint32_t>(at % kSector);
    const size_t take = std::min<size_t>(kSector - off, n - done);
    const uint8_t* s = sectorFor(e.first + static_cast<uint32_t>(at / kSector), false);
    if (s != nullptr) std::memcpy(dst + done, s + off, take);
    else std::memset(dst + done, 0, take);
    done += take;
  }
  return true;
}
bool writeBytes(Entry& e, uint64_t pos, const uint8_t* src, size_t n) {
  const uint64_t end = pos + n;
  const uint32_t need = static_cast<uint32_t>((end + kSector - 1) / kSector);
  if (need > e.sectors && !reserve(e, std::max(need, e.sectors + kGrowSectors))) return false;
  for (size_t done = 0; done < n;) {
    const uint64_t at = pos + done;
    const uint32_t off = static_cast<uint32_t>(at % kSector);
    const size_t take = std::min<size_t>(kSector - off, n - done);
    std::memcpy(sectorFor(e.first + static_cast<uint32_t>(at / kSector), true) + off, src + done, take);
    done += take;
  }
  if (end > e.size) e.size = end;
  ++gCard.generation;
  return true;
}

// The image: "MLCARD1\0", nextFree, entry count, entries (flags, size, first, sectors, path), then the written
// sectors that are not all zero (number, 512 bytes).
template <typename T>
void put(std::vector<uint8_t>& out, T v) {
  const uint8_t* p = reinterpret_cast<const uint8_t*>(&v);
  out.insert(out.end(), p, p + sizeof v);
}
template <typename T>
bool get(const uint8_t*& p, const uint8_t* end, T& v) {
  if (static_cast<size_t>(end - p) < sizeof v) return false;
  std::memcpy(&v, p, sizeof v);
  p += sizeof v;
  return true;
}

}  // namespace

// ---- The card's sectors -------------------------------------------------------------------------------------------
bool SdioCard::readSector(uint32_t sector, uint8_t* dst) {
  if (!gCard.present || sector >= kCardSectors) return false;
  const uint8_t* s = sectorFor(sector, false);
  if (s != nullptr) std::memcpy(dst, s, kSector);
  else std::memset(dst, 0, kSector);
  return true;
}
bool SdioCard::readSectors(uint32_t sector, uint8_t* dst, size_t n) {
  for (size_t i = 0; i < n; ++i)
    if (!readSector(sector + static_cast<uint32_t>(i), dst + i * kSector)) return false;
  return true;
}
bool SdioCard::writeSector(uint32_t sector, const uint8_t* src) {
  if (!gCard.present || sector >= kCardSectors) return false;
  std::memcpy(sectorFor(sector, true), src, kSector);
  ++gCard.generation;
  return true;
}

// ---- Files --------------------------------------------------------------------------------------------------------
uint64_t FsFile::fileSize() const { return entry_ >= 0 ? gCard.entries[static_cast<size_t>(entry_)].size : 0; }
bool FsFile::isDirectory() const { return entry_ == -2 || (entry_ >= 0 && gCard.entries[static_cast<size_t>(entry_)].dir); }
const char* FsFile::name() const {
  if (entry_ < 0) return "";
  const std::string& p = gCard.entries[static_cast<size_t>(entry_)].path;
  return p.c_str() + p.rfind('/') + 1;
}
bool FsFile::preAllocate(uint64_t bytes) {
  if (entry_ < 0) return false;
  Entry& e = gCard.entries[static_cast<size_t>(entry_)];
  if (e.sectors != 0 || !reserve(e, static_cast<uint32_t>((bytes + kSector - 1) / kSector))) return false;
  e.size = bytes;
  ++gCard.generation;
  return true;
}
bool FsFile::contiguousRange(uint32_t* begin, uint32_t* end) {
  if (entry_ < 0) return false;
  const Entry& e = gCard.entries[static_cast<size_t>(entry_)];
  if (e.sectors == 0) return false;
  *begin = e.first;
  *end = e.first + e.sectors - 1;
  return true;
}
int FsFile::read(void* dst, size_t n) {
  if (entry_ < 0) return -1;
  const Entry& e = gCard.entries[static_cast<size_t>(entry_)];
  if (pos_ >= e.size) return 0;
  n = static_cast<size_t>(std::min<uint64_t>(n, e.size - pos_));
  readBytes(e, pos_, static_cast<uint8_t*>(dst), n);
  pos_ += n;
  return static_cast<int>(n);
}
size_t FsFile::write(const void* src, size_t n) {
  if (entry_ < 0) return 0;
  if (!writeBytes(gCard.entries[static_cast<size_t>(entry_)], pos_, static_cast<const uint8_t*>(src), n)) return 0;
  pos_ += n;
  return n;
}
FsFile FsFile::openNextFile() {
  FsFile f;
  if (!isDirectory()) return f;
  const std::string base = entry_ == -2 ? std::string() : keyOf(gCard.entries[static_cast<size_t>(entry_)]);
  for (; next_ < static_cast<int>(gCard.entries.size()); ++next_) {
    const Entry& e = gCard.entries[static_cast<size_t>(next_)];
    if (e.removed) continue;
    const std::string k = keyOf(e);
    if (k.size() > base.size() + 1 && k.compare(0, base.size(), base) == 0 && k[base.size()] == '/' &&
        k.find('/', base.size() + 1) == std::string::npos) {
      f.entry_ = next_++;
      return f;
    }
  }
  return f;
}

FsFile SdFs::open(const char* path, int oflag) {
  FsFile f;
  if (!gCard.present) return f;
  int i = find(path);
  if (i == -1 && (oflag & O_CREAT)) i = create(path, false);
  if (i == -1) return f;
  f.entry_ = i;
  if (i >= 0 && (oflag & O_TRUNC)) {
    gCard.entries[static_cast<size_t>(i)].size = 0;
    ++gCard.generation;
  }
  return f;
}
bool SdFs::rename(const char* from, const char* to) {
  const int i = find(from);
  if (i < 0 || find(to) != -1) return false;
  std::string p = to;
  if (p.empty() || p[0] != '/') p.insert(p.begin(), '/');
  gCard.entries[static_cast<size_t>(i)].path = p;
  ++gCard.generation;
  return true;
}
bool SdFs::remove(const char* path) {
  const int i = find(path);
  if (i < 0) return false;
  gCard.entries[static_cast<size_t>(i)].removed = true;  // its run is not reused: the card is large
  ++gCard.generation;
  return true;
}
uint32_t SdFs::clusterCount() const { return kCardSectors / sectorsPerCluster(); }
int32_t SdFs::freeClusterCount() const { return static_cast<int32_t>((kCardSectors - gCard.nextFree) / sectorsPerCluster()); }

SDClass SD;
bool SDClass::begin(uint8_t) { return gCard.present; }
bool SDClass::exists(const char* path) { return gCard.present && find(path) != -1; }
bool SDClass::mkdir(const char* path) {
  if (!gCard.present) return false;
  const int i = find(path);
  if (i != -1) return i == -2 || gCard.entries[static_cast<size_t>(i)].dir;
  // As SdFat's mkdir: the missing parents are made too.
  std::string p = path;
  if (p.empty() || p[0] != '/') p.insert(p.begin(), '/');
  for (size_t slash = p.find('/', 1); slash != std::string::npos; slash = p.find('/', slash + 1)) {
    const std::string parent = p.substr(0, slash);
    const int at = find(parent.c_str());
    if (at == -1 ? create(parent.c_str(), true) < 0 : !gCard.entries[static_cast<size_t>(at)].dir) return false;
  }
  return create(p.c_str(), true) >= 0;
}
File SDClass::open(const char* path, uint8_t mode) {
  return sdfs.open(path, mode == FILE_READ ? O_RDONLY : (O_RDWR | O_CREAT));
}

// ---- The page's side ------------------------------------------------------------------------------------------------
extern "C" {
EMU_EXPORT(emu_alloc) void* emu_alloc(uint32_t n) { return std::malloc(n); }
EMU_EXPORT(emu_free) void emu_free(void* p) { std::free(p); }
EMU_EXPORT(emu_card_present) void emu_card_present(int32_t present) { gCard.present = present != 0; }
EMU_EXPORT(emu_card_generation) uint32_t emu_card_generation() { return gCard.generation; }

EMU_EXPORT(emu_card_snapshot) const uint8_t* emu_card_snapshot() {
  auto& out = gCard.snapshot;
  out.clear();
  out.insert(out.end(), {'M', 'L', 'C', 'A', 'R', 'D', '1', 0});
  put<uint32_t>(out, gCard.nextFree);
  uint32_t live = 0;
  for (const Entry& e : gCard.entries) live += !e.removed;
  put<uint32_t>(out, live);
  for (const Entry& e : gCard.entries) {
    if (e.removed) continue;
    put<uint32_t>(out, e.dir ? 1u : 0u);
    put<uint64_t>(out, e.size);
    put<uint32_t>(out, e.first);
    put<uint32_t>(out, e.sectors);
    put<uint32_t>(out, static_cast<uint32_t>(e.path.size()));
    out.insert(out.end(), e.path.begin(), e.path.end());
  }
  const size_t countAt = out.size();
  put<uint32_t>(out, 0u);
  uint32_t written = 0;
  for (const auto& s : gCard.sectors) {
    bool zero = true;
    for (uint32_t i = 0; i < kSector && zero; ++i) zero = s.second[i] == 0;
    if (zero) continue;
    put<uint32_t>(out, s.first);
    out.insert(out.end(), s.second.get(), s.second.get() + kSector);
    ++written;
  }
  std::memcpy(out.data() + countAt, &written, sizeof written);
  return out.data();
}
EMU_EXPORT(emu_card_snapshot_size) uint32_t emu_card_snapshot_size() { return static_cast<uint32_t>(gCard.snapshot.size()); }

/// The card as saved by `emu_card_snapshot`; false (and an empty card) when the image is not one.
EMU_EXPORT(emu_card_restore) int32_t emu_card_restore(const uint8_t* p, uint32_t n) {
  const uint8_t* end = p + n;
  gCard.entries.clear();
  gCard.sectors.clear();
  gCard.nextFree = kFirstDataSector;
  if (n < 8 || std::memcmp(p, "MLCARD1", 8) != 0) return 0;
  p += 8;
  uint32_t count = 0, sectors = 0;
  if (!get(p, end, gCard.nextFree) || !get(p, end, count)) return 0;
  for (uint32_t i = 0; i < count; ++i) {
    Entry e;
    uint32_t flags = 0, len = 0;
    if (!get(p, end, flags) || !get(p, end, e.size) || !get(p, end, e.first) || !get(p, end, e.sectors) || !get(p, end, len) ||
        static_cast<size_t>(end - p) < len)
      return 0;
    e.dir = (flags & 1u) != 0;
    e.path.assign(reinterpret_cast<const char*>(p), len);
    p += len;
    gCard.entries.push_back(e);
  }
  if (!get(p, end, sectors)) return 0;
  for (uint32_t i = 0; i < sectors; ++i) {
    uint32_t s = 0;
    if (!get(p, end, s) || static_cast<size_t>(end - p) < kSector) return 0;
    std::memcpy(sectorFor(s, true), p, kSector);
    p += kSector;
  }
  return 1;
}

/// A file onto the card from the page (a groove, a file copied from a real card), its folders made on the way.
EMU_EXPORT(emu_card_put_file) int32_t emu_card_put_file(const char* path, const uint8_t* data, uint32_t n) {
  std::string p = path;
  for (size_t slash = p.find('/', 1); slash != std::string::npos; slash = p.find('/', slash + 1))
    SD.mkdir(p.substr(0, slash).c_str());
  FsFile f = SD.sdfs.open(path, O_RDWR | O_CREAT | O_TRUNC);
  return f && f.write(data, n) == n ? 1 : 0;
}
}
