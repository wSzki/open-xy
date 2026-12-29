// Stock OS 1.2.1 project companions (docs/projects.md). Stock saves every project,
// the workspace included, through one call of save(project, path) (8d599074, from
// 8d585eda). Check the old project's binding before stock changes it. After a
// successful save, stage the new binding, the SDK sections and only the other
// owners' matching sections. Never replace the old file without a verified copy.
// The optional control and lock services share the same bounded output stream.
//
// Stock loads every project, the workspace included, through load_project (8d5890b0),
// which deserializes the file into the inactive project buffer with one call of
// deserialize(project, path) (8d599b10, from 8d58913e), then validates it and makes it
// pending. That call is hooked too: after a load that succeeds, the reader opens the
// .oxy beside the .xy (or a matching recovery copy), checks its size and CRC-32, and
// maps each number its open-xy.machines section lists, by machine ID, to this
// firmware's number in every pattern of the instrument tracks and the CV track
// (engines, aux_tracks.cpp) and send tracks (effects), and a machine this firmware
// lacks to Prism (18, also what stock keeps on the CV track) or no effect. Any
// problem leaves the project as saved; the load never fails because of its companion.
// The control service receives the decoded entries from this same parse only
// after the entire document and its binding have been accepted.
//
// SDK step locks (lock_handles.cpp, linked with a padMix kit, a Shift-row synth or a
// drumline_page extension) keep their values in
// open-xy.locks, through startup.cpp too: a save collects their garbage and sizes the
// section first, so the control section before it leaves it room; a load decodes the
// section's pool into a staged pool, and the locks service then clears every handle the
// loaded project holds that a valid, matching section did not give values for.
#include "project_companion.hpp"
#include "project_files.hpp"
#include "machine_record.hpp"
#include "stock.hpp"
#include <opxy/track_control.hpp>
#include "master_processor.hpp"
namespace master_processor = opxy::platform::master_processor;

using opxy::u32;
using opxy::u8;
using opxy::platform::CompanionDigest;
using opxy::platform::CompanionWriter;
using opxy::platform::kCompanionLimit;
using opxy::i32;
using opxy::platform::CompanionMachine;
using opxy::platform::stock;

extern "C" u32 sdk_project_save(void* project, const char* path) __asm__("sdk_project_save");
extern "C" u32 sdk_project_load(void* project, const char* path) __asm__("sdk_project_load");
extern "C" void sdk_project_loaded(const char* path) __asm__("sdk_project_loaded");
// The step locks service's section (lock_handles.hpp), or nothing: generated in startup.cpp.
extern "C" u32 sdk_project_locks_size(void* project, u32 budget) __asm__("sdk_project_locks_size");
extern "C" void sdk_project_locks_write(void* file) __asm__("sdk_project_locks_write");
extern "C" void sdk_project_locks_begin() __asm__("sdk_project_locks_begin");
extern "C" void sdk_project_locks_byte(u32 byte) __asm__("sdk_project_locks_byte");
extern "C" void sdk_project_locks_loaded(void* project, u32 valid) __asm__("sdk_project_locks_loaded");

namespace {
typedef void File;
// newlib, as stock's project reader and writer call it (8d590d7c, 8d590e28, 8d591304, 8d590da2).
File* file_open(const char* path, const char* mode) {
    return stock<File*(const char*, const char*)>(0x8fed0348)(path, mode);
}
u32 file_read(void* data, u32 size, u32 count, File* file) {
    return stock<u32(void*, u32, u32, File*)>(0x8fed05bc)(data, size, count, file);
}
u32 file_write(const void* data, u32 size, u32 count, File* file) {
    return stock<u32(const void*, u32, u32, File*)>(0x8fed0780)(data, size, count, file);
}
// Both fread paths set bit 9 in the first halfword on an error, bit 8 on
// EOF (8fed06ae..c2, 8fed1f1a..2a). A short read alone is not proof of EOF.
bool file_error(File* file) { return (*static_cast<const volatile opxy::u16*>(file) & 0x200) != 0; }
bool file_end(File* file) { return (*static_cast<const volatile opxy::u16*>(file) & 0x300) == 0x100; }
bool file_close(File* file) { return stock<int(File*)>(0x8fed00ae)(file) == 0; }
// OS 1.2.1: 8c040c24 only checks existence. Stock unlink returns zero on success.
bool file_remove(const char* path) { return stock<i32(const char*)>(0x8c0bd666)(path) == 0; }
u32 save(void* project, const char* path) { return stock<u32(void*, const char*)>(0x8d599074)(project, path); }
u32 deserialize(void* project, const char* path) {
    return stock<u32(void*, const char*)>(0x8d599b10)(project, path);
}

const u32 kPathBytes = 256;
const u32 kChunkBytes = 4096;
// Keep the writer's paths across the stock call. Loads use their own scratch path.
unsigned char chunk[kChunkBytes];
char companion[kPathBytes];
char stage_path[kPathBytes], backup_path[kPathBytes];
char archive_path[kPathBytes];
unsigned char read_chunk[kChunkBytes];
char read_companion_path[kPathBytes];
u32 crc_table[256];

u32 value(const char* symbol) { return static_cast<u32>(reinterpret_cast<__UINTPTR_TYPE__>(symbol)); }

// zlib's CRC-32.
u32 crc32(u32 crc, const unsigned char* data, u32 count) {
    if (!crc_table[1]) {
        for (u32 i = 0; i < 256; ++i) {
            u32 c = i;
            for (int bit = 0; bit < 8; ++bit) c = c & 1 ? 0xedb88320u ^ (c >> 1) : c >> 1;
            crc_table[i] = c;
        }
    }
    crc = ~crc;
    while (count--) crc = crc_table[(crc ^ *data++) & 0xff] ^ (crc >> 8);
    return ~crc;
}
} // namespace

void CompanionDigest::add(const unsigned char* data, u32 count) {
    crc = crc32(crc, data, count);
    bytes += count;
}

unsigned char CompanionWriter::buffer_[1024];
void CompanionWriter::flush() {
    if (count_ && !failed) {
        failed = file_write(buffer_, 1, count_, file_) != count_ || file_error(file_);
        if (!failed) digest.add(buffer_, count_);
    }
    count_ = 0;
}

namespace {

// A project may be larger than its companion. Reject overflow and incomplete
// reads, including an error after a syntactically complete prefix.
bool measure(const char* path, CompanionDigest& result, u32 limit = 0xffffffffu) {
    File* file = file_open(path, "rb");
    if (!file) return false;
    bool ok = false;
    for (;;) {
        const u32 n = file_read(chunk, 1, kChunkBytes, file);
        if (n > limit - result.bytes) break;
        result.add(chunk, n);
        if (n < kChunkBytes) {
            ok = file_end(file);
            break;
        }
    }
    return file_close(file) && ok;
}

// song.xy -> song.oxy, song.oxy.new or song.oxy.bak.
bool companion_path(const char* path, char* out, const char* suffix = "") {
    u32 length = 0;
    while (length < kPathBytes && path[length]) ++length;
    u32 extra = 0;
    while (suffix[extra]) ++extra;
    if (length < 4 || length + 2 + extra > kPathBytes || path[length - 3] != '.' ||
        path[length - 2] != 'x' || path[length - 1] != 'y')
        return false;
    for (u32 i = 0; i < length - 2; ++i) out[i] = path[i];
    out[length - 2] = 'o';
    out[length - 1] = 'x';
    out[length] = 'y';
    for (u32 i = 0; i <= extra; ++i) out[length + 1 + i] = suffix[i];
    return true;
}

// Use the same nonfatal locked pool as voice_heap.hpp, not the optional
// sample service or stock's fatal malloc. No allocation for a machine-only file.
u8* scratch() {
    const u32 heap = 0x08036aa4;
    const u32 mutex = opxy::platform::word(heap);
    if (!mutex) return nullptr;
    stock<void(u32, i32)>(0x8c03e6f4)(mutex, -1);
    void* block = stock<void*(u32, u32)>(0x8c048788)(opxy::platform::word(heap + 4), kCompanionLimit);
    stock<void(u32, u32, u32, u32)>(0x8c03e9c8)(mutex, 0, 0, 0);
    return static_cast<u8*>(block);
}

bool same(const u8* a, const u8* b, u32 count) {
    for (u32 i = 0; i < count; ++i)
        if (a[i] != b[i]) return false;
    return true;
}

// One pool for decoded controls on load or foreign sections on save. It also
// holds empty records for section verdicts. Section names contain a dot, so
// they cannot collide with machine IDs or the two-byte aux indices.
class Staging {
public:
    Staging() = default;
    Staging(const Staging&) = delete;
    Staging& operator=(const Staging&) = delete;
    ~Staging() { if (data_) stock<void(void*)>(0x8d4d2910)(data_); }
    void reset() {
        size = start = count = 0;
        first_invalid = kCompanionLimit;
    }
    bool failed = false;

    // Starts a record: its name, a validity byte and a count, then its payload.
    bool begin(const u8* name, u32 length, u32 capacity) {
        if (!data_ && !failed && !(data_ = scratch())) failed = true;
        if (failed || length > 0xff || size + length + 4 > kCompanionLimit) return failed = true, false;
        start = size;
        capacity_ = capacity < kCompanionLimit - size - length - 4 ? capacity : kCompanionLimit - size - length - 4;
        data_[size++] = static_cast<u8>(length);
        for (u32 i = 0; i < length; ++i) data_[size++] = name[i];
        data_[size++] = 1;  // valid until the caller says otherwise
        data_[size++] = 0;  // the payload's bytes, filled in by end
        data_[size++] = 0;
        count = 0;
        return true;
    }
    bool put(u8 b) {
        if (failed || count == capacity_) return false;
        data_[start + 1 + data_[start] + 3 + count++] = b;
        return true;
    }
    // An invalid section shadows its predecessor without keeping the payload.
    void end(bool valid) {
        if (failed) return;
        if (!valid) {
            if (start < first_invalid) first_invalid = start;
            count = 0;
        }
        const u32 header = start + 1 + data_[start];
        data_[header] = valid ? 1 : 0;
        data_[header + 1] = static_cast<u8>(count);
        data_[header + 2] = static_cast<u8>(count >> 8);
        size = header + 3 + count;
        count = 0;
    }
    // A bad control shadows an earlier entry with no data, not a document veto.
    void end_control(bool decoded) {
        if (!decoded) count = 0;
        end(true);
    }

    struct Record {
        const u8* name;
        u32 length;
        const u8* data;
        u32 count;
        bool valid;
    };
    bool read(u32& at, Record& r) const {
        if (at + 4 > size) return false;
        r.length = data_[at];
        r.name = data_ + at + 1;
        const u32 header = at + 1 + r.length;
        r.valid = data_[header] != 0;
        r.count = data_[header + 1] | static_cast<u32>(data_[header + 2]) << 8;
        r.data = data_ + header + 3;
        at = header + 3 + r.count;
        return true;
    }
    // The last value given for a name, as json reads a repeated key.
    Record find(const u8* name, u32 length, u32 from, u32 to) const {
        Record found = {nullptr, 0, nullptr, 0, false};
        for (u32 at = from; at < to && at < size;) {
            Record r;
            if (!read(at, r)) break;
            if (r.length == length && same(r.name, name, length)) found = r;
        }
        return found;
    }
    u32 mark() const { return size; }
    // Only track section names that had an invalid occurrence. A later valid
    // occurrence repairs it. Individual controls have no document-wide veto.
    void verdict(const u8* name, u32 length, bool valid) {
        if (valid && !find(name, length, first_invalid, size).name) return;
        if (begin(name, length, 0)) end(valid);
    }
    bool all_valid() const {
        for (u32 at = first_invalid; at < size;) {
            Record r;
            if (!read(at, r) || (!r.valid && !find(r.name, r.length, at, size).valid)) return false;
        }
        return true;
    }
    // Another owner's sections in key order, before or after this firmware's
    // own. Their values keep the exact bytes they were read with.
    void write(CompanionWriter& w, bool first) const {
        const u8* last = nullptr;
        u32 last_length = 0;
        for (;;) {
            Record next = {nullptr, 0, nullptr, 0, false};
            for (u32 at = 0; at < size;) {
                Record r;
                if (!read(at, r)) return;
                if (!r.count || before_ours(r) != first) continue;  // no verdict-only records
                if (last && !less(last, last_length, r.name, r.length)) continue;
                if (!next.name || !less(next.name, next.length, r.name, r.length)) next = r;
            }
            if (!next.name || w.failed) return;
            if (!first) w.put(",\n");
            w.put("    \"");
            for (u32 i = 0; i < next.length; ++i) w.byte(static_cast<char>(next.name[i]));
            w.put("\": ");
            for (u32 i = 0; i < next.count; ++i) w.byte(static_cast<char>(next.data[i]));
            if (first) w.put(",\n");
            last = next.name;
            last_length = next.length;
        }
    }

private:
    static bool less(const u8* a, u32 al, const u8* b, u32 bl) {
        u32 i = 0;
        for (; i < al && i < bl; ++i)
            if (a[i] != b[i]) return a[i] < b[i];
        return al < bl;
    }
    // Whether a name sorts before "open-xy.", so before every one of ours.
    static bool before_ours(const Record& r) {
        static const u8 prefix[] = "open-xy.";
        return less(r.name, r.length, prefix, sizeof prefix - 1);
    }

    u8* data_ = nullptr;
    u32 size = 0, start = 0, count = 0, capacity_ = 0;
    u32 first_invalid = kCompanionLimit;  // no verdict scans for the usual all-valid document
};

// Valid only during the synchronous stock load callback.
const Staging* delivering;

// What the companion's sections besides open-xy.control and open-xy.locks may take: its
// envelope, open-xy.master-filter and each machine open-xy.machines lists.
u32 locks_budget() {
    // A save may come before startup has built the machine tables; this builds them first.
    sdk_machine_tables();
    const u32 kFixedBytes = 2048, kEntryBytes = 128;
    u32 rest = kFixedBytes;
    for (const CompanionMachine* m = sdk_companion_machines; m->id; ++m) rest += kEntryBytes;
    return rest < kCompanionLimit ? kCompanionLimit - rest : 0;
}

bool write_companion(void* project, CompanionDigest binding, const Staging& foreign, const char* out,
                     CompanionDigest& written) {
    File* file = file_open(out, "wb");
    if (!file) return false;
    const u32 locks = sdk_project_locks_size(project, locks_budget());
    CompanionWriter w(file);
    w.put("{\n  \"format\": \"open-xy-project\",\n  \"project\": {\n    \"bytes\": ");
    w.number(binding.bytes);
    w.put(",\n    \"crc32\": \"");
    w.hex(binding.crc);
    w.put("\"\n  },\n  \"sections\": {\n");
    foreign.write(w, true);
    sdk_project_kept(&w);
    if (locks) sdk_project_locks_write(&w);
    w.put("    \"open-xy.machines\": {\n      \"machines\": {");
    u32 listed = 0;
    for (const CompanionMachine* m = sdk_companion_machines; m->id; ++m) {
        const u32 number = value(m->number);
        if (!number) continue;  // a kit machine this selection left out
        w.put(listed++ ? ",\n        \"" : "\n        \"");
        w.put(m->id);
        w.put(m->effect ? "\": {\n          \"effect\": " : "\": {\n          \"engine\": ");
        w.number(number);
        w.put(",\n          \"page\": ");
        w.number(value(m->page));
        w.put("\n        }");
    }
    w.put(listed ? "\n      },\n" : "},\n");
    w.put("      \"profile\": \"opxy-1.2.1\",\n      \"version\": 1\n    }");
    if(master_processor::processor_count()) {
        const auto controls=master_processor::current();
        u32 count=0;const auto* parameters=master_processor::parameters(count,controls.type ? controls.type : 1);
        w.put(",\n    \"open-xy.master-filter\": {\n      \"version\": 2,\n      \"processor\": \"");
        w.put(controls.type ? master_processor::owner(controls.type) : "eq");
        w.put("\",\n      \"parameters\": {");
        for(u32 i=0;i<count;++i) {
            w.put(i ? ", " : "");w.put("\"");w.put(parameters[i].id);w.put("\": ");
            w.number(static_cast<u32>(controls.values[i]));
        }
        w.put("}\n    }");
    }
    foreign.write(w, false);
    w.put("\n  },\n  \"version\": 1\n}\n");
    w.flush();
    written = w.digest;
    return file_close(file) && !w.failed;
}

bool exists(const char* path) {
    File* file = file_open(path, "rb");
    if (!file) return false;
    file_close(file);
    return true;
}

bool matches(const char* path, CompanionDigest expected) {
    CompanionDigest actual;
    return measure(path, actual, expected.bytes) && actual == expected;
}

// Stock 1.2.1 supports append/create without truncation (8fed0d70..df0),
// not exclusive creation. Under the single GUI writer, refuse even an
// unreadable file unless we can subsequently prove it empty before opening wb.
bool reserve(const char* path) {
    if (exists(path)) return false;
    File* file = file_open(path, "ab");
    if (!file) return false;
    const bool closed = file_close(file);
    if (!matches(path, CompanionDigest())) return false;
    if (!closed) file_remove(path);
    return closed;
}

// Both source and closed destination must match the admitted bytes.
bool copy_verified(const char* from, const char* to, CompanionDigest expected) {
    File* in = file_open(from, "rb");
    if (!in) return false;
    File* out = file_open(to, "wb");
    if (!out) {
        file_close(in);
        return false;
    }
    CompanionDigest copied;
    bool ok = true;
    for (;;) {
        const u32 n = file_read(chunk, 1, kChunkBytes, in);
        if (!n) {
            ok = file_end(in);
            break;
        }
        if (n > expected.bytes - copied.bytes || file_write(chunk, 1, n, out) != n) {
            ok = false;
            break;
        }
        copied.add(chunk, n);
        if (n < kChunkBytes) {
            ok = file_end(in);
            break;
        }
    }
    const bool written = ok && !file_error(out);
    const bool input_closed = file_close(in);
    return file_close(out) && input_closed && written && copied == expected && matches(to, expected);
}

// Previous builds left an exact copy of the published companion at .new.
// Compare the bytes, not just their CRC, before treating any stage as redundant.
bool duplicate_of(const char* path, const char* original, CompanionDigest expected) {
    File* a = file_open(path, "rb");
    if (!a) return false;
    File* b = file_open(original, "rb");
    CompanionDigest digest;
    bool identical = false;
    if (b) {
        for (;;) {
            const u32 n = file_read(chunk, 1, kChunkBytes, a);
            if (n > expected.bytes - digest.bytes || file_read(read_chunk, 1, kChunkBytes, b) != n ||
                !same(chunk, read_chunk, n)) break;
            digest.add(chunk, n);
            if (n < kChunkBytes) {
                identical = file_end(a) && file_end(b) && digest == expected;
                break;
            }
        }
        if (!file_close(b)) identical = false;
    }
    return file_close(a) && identical;
}

// Keep one copy even when subsequent stock saves made both bindings stale.
// Never overwrite an unrelated archive or clear an ambiguous recovery set.
bool archive_duplicate(CompanionDigest primary) {
    if (!exists(archive_path)) {
        if (!reserve(archive_path)) return false;
        if (!copy_verified(companion, archive_path, primary)) {
            file_remove(archive_path);
            return false;
        }
    }
    return duplicate_of(stage_path, archive_path, primary) && file_remove(stage_path);
}

// Stock's report of a save that succeeded where its companion did not.
void notify(const char* text) { stock<void(const char*, u32, u32, u32)>(0x8d549168)(text, 1, 0, 0x3f000000u); }
const char kPartialSave[] = "Project saved; companion save failed";

struct Previous {
    bool replacing = false;
    bool duplicate = false;
    CompanionDigest primary, staged;
};

// The closed stage is verified, and a missing primary has been reserved.
// Keep the stage on every failure, even if restoration succeeds: the old
// companion may no longer match the project stock just saved.
bool publish_staged(CompanionDigest staged, const Previous& previous) {
    if (previous.replacing) {
        if (!reserve(backup_path)) return false;
        if (!copy_verified(companion, backup_path, previous.primary) || !matches(companion, previous.primary)) {
            file_remove(backup_path);
            return false;
        }
    }
    const bool published = copy_verified(stage_path, companion, staged);
    if (!published) {
        if (previous.replacing && !matches(companion, previous.primary) &&
            !copy_verified(backup_path, companion, previous.primary)) return false;
        if (!previous.replacing) file_remove(companion);
    }
    if (previous.replacing && !file_remove(backup_path)) return false;
    return published && file_remove(stage_path);
}

bool update_companion(void* project, CompanionDigest binding, const Staging& foreign,
                      Previous& previous, bool recovering) {
    if (exists(backup_path)) return false;
    if (previous.duplicate && !archive_duplicate(previous.primary)) return false;
    if (recovering && !matches(stage_path, previous.staged)) return false;
    // An open failure is not proof that the primary is absent. Prove that
    // before staging a new file which could otherwise omit its foreign data.
    if (!previous.replacing && !reserve(companion)) return false;
    if (recovering) {
        // Finish the old transaction first. Only a verified primary frees
        // .new for the next binding, which may have changed again.
        if (!publish_staged(previous.staged, previous)) return false;
        previous.primary = previous.staged;
        previous.replacing = true;
    }
    if (reserve(stage_path)) {
        CompanionDigest staged;
        if (write_companion(project, binding, foreign, stage_path, staged) && matches(stage_path, staged))
            return publish_staged(staged, previous);
        file_remove(stage_path);
    }
    if (!previous.replacing) file_remove(companion);
    return false;
}

// Reading, as tooling/projects.py parse() and translation() do. The document streams
// through read_chunk. Repeated keys count once, their last value deciding.
// The relocated engine and effect records (docs/abi-1.2.1.md, tooling/stock_tables.py):
// no registered engine or effect number lies outside its table.
const u32 kNumbers = 256;
const u32 kEffectNumbers = 63;
// A number the companion does not list stays as saved (a stock machine).
const u32 kUnlisted = 0xfffffffeu;
// What a listed machine this firmware lacks becomes, written into every pattern itself:
// Prism on an instrument track, no effect on a send, stock's own fallbacks. No pattern
// keeps a number stock would have to correct, and none opens whatever this firmware's
// layout gave the old number. Follow-up: nothing yet tells the user which machine was
// missing (docs/projects.md).
const u32 kPrism = 18;
const u32 kNoEffect = 0;
const u32 kDepth = 8;      // nesting a skipped value may use; deeper is refused (stack)
const u32 kKeyBytes = 64;  // longer strings match nothing we read
const u32 kMachineBytes = 15;
// Distinct machine IDs one section may list (tooling/projects.py MACHINE_LIMIT): more than
// one firmware can number (test_stock_tables), so it reads every companion it writes.
const u32 kMachines = 256;

// Old number -> this firmware's number, kUnlisted, or the fallback, for engines (tracks
// 0-7) and effects (send tracks 14 and 15), which share the pattern field.
u32 engine_map[kNumbers];
u32 effect_map[kEffectNumbers];

// Each machine the section lists, by ID, as its last entry gives it.
struct Listed {
    char id[kMachineBytes];
    unsigned char length;
    unsigned short old;  // kNumbers when the entry names no number a pattern can hold
    bool effect, valid;
};
Listed listed[kMachines];
u32 listed_count;

class Source {
public:
    Source(File* file, CompanionDigest* digest) : file_(file), digest_(digest) {}
    // The next byte, or -1 at the end or past the 64 KiB limit.
    int peek() {
        if (at_ == have_) {
            if (ended_) return -1;
            at_ = 0;
            const u32 left = kCompanionLimit - total_;
            have_ = file_read(read_chunk, 1, left < kChunkBytes ? left + 1 : kChunkBytes, file_);
            total_ += have_;
            if (!have_ || total_ > kCompanionLimit || file_error(file_)) {
                ended_ = true;
                over_ = total_ > kCompanionLimit || !file_end(file_);
                have_ = 0;
                return -1;
            }
            if (digest_) digest_->add(read_chunk, have_);
        }
        return read_chunk[at_];
    }
    int next() {
        const int c = peek();
        if (c >= 0) {
            if (staging && !staging->put(static_cast<u8>(c))) staging->failed = true;
            ++at_;
        }
        return c;
    }
    bool over() const { return over_; }
    // The value the reader is consuming goes to the staging record opened for it.
    Staging* staging = nullptr;
    bool finish() {
        staging = nullptr;
        while (peek() >= 0) at_ = have_;
        return !over_;
    }

private:
    File* file_;
    CompanionDigest* digest_;
    u32 at_ = 0, have_ = 0, total_ = 0;
    bool ended_ = false, over_ = false;
};

bool digit(int c) { return c >= '0' && c <= '9'; }

// A string's decoded UTF-8: its length, and its first kKeyBytes bytes.
struct Text {
    char bytes[kKeyBytes];
    u32 length;
    bool is(const char* s) const {
        u32 n = 0;
        while (s[n]) ++n;
        if (n != length) return false;
        for (u32 i = 0; i < n; ++i)
            if (bytes[i] != s[i]) return false;
        return true;
    }
};

// A JSON number: integer when it has no fraction or exponent; the magnitude saturates.
struct Number {
    bool integer, negative;
    u32 magnitude;
};

// A strict JSON (RFC 8259) reader over the stream, building no document tree.
class Parser {
public:
    explicit Parser(File* file, CompanionDigest* digest = nullptr) : source_(file, digest) {}
    void record(Staging* staging) {
        source_.staging = staging;
    }
    bool finish() { return source_.finish(); }

    int peek() {
        for (int c = source_.peek(); c == ' ' || c == '\t' || c == '\n' || c == '\r'; c = source_.peek())
            source_.next();
        return source_.peek();
    }
    bool at_number() {
        const int c = peek();
        return c == '-' || digit(c);
    }
    // Only whitespace remains, within the limit.
    bool end() { return peek() < 0 && !source_.over(); }

    bool string(Text& text) {
        text.length = 0;
        return each_code([&](u32 code) { put(text, code); });
    }
    // A string's code points, each to `use` in turn: false for malformed JSON.
    template <class Use> bool each_code(Use use) {
        if (peek() != '"') return false;
        source_.next();
        for (;;) {
            const int c = source_.next();
            if (c < 0x20) return false;  // a control character, or the end
            if (c == '"') return true;
            u32 code = static_cast<u32>(c);
            if (c == '\\') {
                const int e = source_.next();
                if (e != 'u') {
                    if (!escape(e, code)) return false;
                } else {
                    if (!hex4(code)) return false;
                    // A high half pairs with a low one escaped right after it. Any other
                    // half stays alone, as Python keeps it, and what follows is read anew.
                    while (code >= 0xd800 && code < 0xdc00 && source_.peek() == '\\') {
                        source_.next();
                        const int f = source_.next();
                        if (f != 'u') {
                            use(code);
                            if (!escape(f, code)) return false;
                            break;
                        }
                        u32 low;
                        if (!hex4(low)) return false;
                        if (low >= 0xdc00 && low < 0xe000) {
                            code = 0x10000 + ((code - 0xd800) << 10) + (low - 0xdc00);
                            break;
                        }
                        use(code);
                        code = low;
                    }
                }
            } else if (c >= 0x80) {
                u32 follow, least;
                if (c >= 0xc2 && c <= 0xdf) follow = 1, least = 0x80, code = c & 0x1f;
                else if (c >= 0xe0 && c <= 0xef) follow = 2, least = 0x800, code = c & 0x0f;
                else if (c >= 0xf0 && c <= 0xf4) follow = 3, least = 0x10000, code = c & 0x07;
                else return false;
                while (follow--) {
                    const int d = source_.next();
                    if (d < 0 || (d & 0xc0) != 0x80) return false;
                    code = code << 6 | (d & 0x3f);
                }
                if (code < least || code > 0x10ffff || (code >= 0xd800 && code < 0xe000)) return false;
            }
            use(code);
        }
    }

    bool number(Number& n) {
        n.integer = true;
        n.negative = false;
        n.magnitude = 0;
        if (peek() == '-') {
            source_.next();
            n.negative = true;
        }
        const int first = source_.next();
        if (!digit(first)) return false;
        n.magnitude = static_cast<u32>(first - '0');
        if (first != '0') {
            while (digit(source_.peek())) {
                const u32 d = static_cast<u32>(source_.next() - '0');
                n.magnitude = n.magnitude > (0xffffffffu - d) / 10 ? 0xffffffffu : n.magnitude * 10 + d;
            }
        }
        if (source_.peek() == '.') {
            source_.next();
            n.integer = false;
            if (!digit(source_.peek())) return false;
            while (digit(source_.peek())) source_.next();
        }
        if (source_.peek() == 'e' || source_.peek() == 'E') {
            source_.next();
            n.integer = false;
            if (source_.peek() == '+' || source_.peek() == '-') source_.next();
            if (!digit(source_.peek())) return false;
            while (digit(source_.peek())) source_.next();
        }
        return true;
    }

    // An integer member: false only for malformed JSON; `ok` says it is a non-negative
    // integer (Python's `type(n) is int`, booleans excluded; -0 is 0).
    bool natural(u32& value, bool& ok) {
        ok = false;
        if (!at_number()) return skip();
        Number n;
        if (!number(n)) return false;
        ok = n.integer && (!n.negative || !n.magnitude);
        value = n.magnitude;
        return true;
    }

    // A base64 string, its bytes each to `use` in turn: false only for malformed JSON;
    // `ok` says it is base64 (RFC 4648, padded, no line breaks).
    template <class Use> bool base64(Use use, bool& ok) {
        u32 bits = 0, count = 0, pad = 0;
        bool good = true, ended = false;
        const bool read = each_code([&](u32 code) {
            if (!good) return;
            u32 digit = 64;
            if (code >= 'A' && code <= 'Z') digit = code - 'A';
            else if (code >= 'a' && code <= 'z') digit = code - 'a' + 26;
            else if (code >= '0' && code <= '9') digit = code - '0' + 52;
            else if (code == '+') digit = 62;
            else if (code == '/') digit = 63;
            else if (code == '=' && count >= 2) digit = 0, ++pad;
            if (digit > 63 || ended || (pad && code != '=')) {
                good = false;
                return;
            }
            bits = bits << 6 | digit;
            if (++count < 4) return;
            for (u32 i = 0; i < 3 - pad; ++i) use(bits >> (16 - 8 * i) & 0xff);
            ended = pad != 0;
            bits = count = 0;
        });
        ok = read && good && !count;
        return read;
    }

    // Any value, checked and discarded.
    bool skip(u32 depth = kDepth) {
        const int c = peek();
        if (c == '"') {
            Text text;
            return string(text);
        }
        if (c == '-' || digit(c)) {
            Number n;
            return number(n);
        }
        if (c == 't') return word("true");
        if (c == 'f') return word("false");
        if (c == 'n') return word("null");
        if (!depth) return false;
        if (c == '{') return object([&](const Text&) { return skip(depth - 1); });
        if (c != '[') return false;
        source_.next();
        if (peek() == ']') {
            source_.next();
            return true;
        }
        for (;;) {
            if (!skip(depth - 1)) return false;
            const int s = peek();
            source_.next();
            if (s == ']') return true;
            if (s != ',') return false;
        }
    }

    // An object, calling member(key) with the reader at each member's value, which it
    // must read. A repeated key is read again: each member keeps its last value's state.
    template <class Member> bool object(Member member) {
        if (peek() != '{') return false;
        source_.next();
        if (peek() == '}') {
            source_.next();
            return true;
        }
        for (;;) {
            Text key;
            if (!string(key) || peek() != ':') return false;
            source_.next();
            if (!member(key)) return false;
            const int s = peek();
            source_.next();
            if (s == '}') return true;
            if (s != ',') return false;
        }
    }

private:
    Source source_;

    // A backslash escape other than \u.
    static bool escape(int e, u32& code) {
        switch (e) {
        case '"': code = '"'; return true;
        case '\\': code = '\\'; return true;
        case '/': code = '/'; return true;
        case 'b': code = 8; return true;
        case 'f': code = 12; return true;
        case 'n': code = 10; return true;
        case 'r': code = 13; return true;
        case 't': code = 9; return true;
        }
        return false;
    }
    bool word(const char* s) {
        while (*s)
            if (source_.next() != *s++) return false;
        return true;
    }
    bool hex4(u32& code) {
        code = 0;
        for (int i = 0; i < 4; ++i) {
            const int c = source_.next();
            const int v = c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 :
                          c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1;
            if (v < 0) return false;
            code = code << 4 | static_cast<u32>(v);
        }
        return true;
    }
    static void put(Text& text, u32 code) {
        unsigned char utf8[4];
        u32 n = 0;
        if (code < 0x80) {
            utf8[n++] = static_cast<unsigned char>(code);
        } else {
            const u32 follow = code < 0x800 ? 1 : code < 0x10000 ? 2 : 3;
            utf8[n++] = static_cast<unsigned char>((0xff00u >> (follow + 1)) | code >> (6 * follow));
            for (u32 i = follow; i--;) utf8[n++] = static_cast<unsigned char>(0x80 | (code >> (6 * i) & 0x3f));
        }
        for (u32 i = 0; i < n; ++i, ++text.length)
            if (text.length < kKeyBytes) text.bytes[text.length] = static_cast<char>(utf8[i]);
    }
};

bool lower_or_digit(char c) { return (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9'); }

bool equal(const char* a, const char* b, u32 count) {
    for (u32 i = 0; i < count; ++i)
        if (a[i] != b[i]) return false;
    return true;
}

// owner.name (tooling/projects.py SECTION_NAME); bounded: longer names are refused.
bool section_name(const Text& name) {
    if (name.length > kKeyBytes) return false;
    u32 parts = 0;
    for (u32 i = 0; i < name.length;) {
        if (!lower_or_digit(name.bytes[i])) return false;
        while (i < name.length && (lower_or_digit(name.bytes[i]) || name.bytes[i] == '-')) ++i;
        ++parts;
        if (i < name.length && (name.bytes[i++] != '.' || i == name.length)) return false;
    }
    return parts >= 2;
}

// A machine ID (tooling/projects.py MACHINE_ID): a lowercase letter, then lowercase
// letters, digits or _, at most 15 characters.
bool machine_name(const Text& name) {
    if (name.length < 1 || name.length > kMachineBytes || name.bytes[0] < 'a' || name.bytes[0] > 'z') return false;
    for (u32 i = 1; i < name.length; ++i)
        if (!lower_or_digit(name.bytes[i]) && name.bytes[i] != '_') return false;
    return true;
}

// This firmware's number for the machine, or the fallback when it lacks it (a kit
// machine left out has number 0) or holds it as the other kind.
u32 number_here(const Listed& entry) {
    for (const CompanionMachine* m = sdk_companion_machines; m->id; ++m)
        if (equal(entry.id, m->id, entry.length) && !m->id[entry.length] && m->effect == entry.effect &&
            value(m->number))
            return value(m->number);
    return entry.effect ? kNoEffect : kPrism;
}

void clear_maps() {
    for (u32 i = 0; i < kNumbers; ++i) engine_map[i] = kUnlisted;
    for (u32 i = 0; i < kEffectNumbers; ++i) effect_map[i] = kUnlisted;
}

// The maps from the listed machines, as tooling/projects.py translation() gives them.
// A number two listed machines claim is trusted for neither: it falls back.
void fill_maps() {
    // A project may load before startup has built the machine tables: build them first, so
    // this selection's machines keep their numbers.
    sdk_machine_tables();
    clear_maps();
    for (u32 i = 0; i < listed_count; ++i) {
        const Listed& entry = listed[i];
        if (entry.old >= (entry.effect ? kEffectNumbers : kNumbers)) continue;  // no pattern holds such a number registered
        u32& slot = (entry.effect ? effect_map : engine_map)[entry.old];
        slot = slot == kUnlisted ? number_here(entry) : entry.effect ? kNoEffect : kPrism;
    }
}

// The entry for a valid ID, replacing its earlier one: false when the section lists
// more distinct machines than it may.
bool record(const Text& id, bool valid, bool effect, u32 old) {
    u32 i = 0;
    while (i < listed_count && !(listed[i].length == id.length && equal(listed[i].id, id.bytes, id.length))) ++i;
    if (i == listed_count) {
        if (listed_count == kMachines) return false;
        ++listed_count;
        for (u32 k = 0; k < id.length; ++k) listed[i].id[k] = id.bytes[k];
        listed[i].length = static_cast<unsigned char>(id.length);
    }
    listed[i].valid = valid;
    listed[i].effect = effect;
    listed[i].old = static_cast<unsigned short>(old < kNumbers ? old : kNumbers);
    return true;
}

// One machine of open-xy.machines: false only for malformed JSON. `valid` is cleared
// when the ID is invalid or one too many; the entry records whether it is an engine and
// page, or an effect and page, each an integer.
bool machine_entry(Parser& p, const Text& id, bool& valid) {
    if (!machine_name(id)) {
        valid = false;
        return p.skip();
    }
    bool engine = false, effect = false, page = false, other = false;
    bool engine_ok = false, effect_ok = false, page_ok = false;
    u32 engine_number = 0, effect_number = 0;
    const bool read = p.peek() != '{' ? p.skip() : p.object([&](const Text& field) {
        const bool is_page = field.is("page"), is_engine = field.is("engine");
        if (!is_page && !is_engine && !field.is("effect")) {
            other = true;
            return p.skip();
        }
        bool& present = is_page ? page : is_engine ? engine : effect;
        bool& ok = is_page ? page_ok : is_engine ? engine_ok : effect_ok;
        present = true;
        ok = false;
        if (!p.at_number()) return p.skip();
        Number n;
        if (!p.number(n)) return false;
        ok = n.integer;
        // A negative number is never a registered one (-0 is 0).
        if (!is_page) (is_engine ? engine_number : effect_number) = n.negative && n.magnitude ? kNumbers : n.magnitude;
        return true;
    });
    if (!read) return false;
    const bool entry = !other && page && page_ok && engine != effect && (engine ? engine_ok : effect_ok);
    if (!record(id, entry, effect, effect ? effect_number : engine_number)) valid = false;
    return true;
}

// open-xy.machines: false only for malformed JSON. `ok` says it is valid, else the
// whole companion is ignored; `applies` that it is version 1 for this firmware's
// profile, the maps then holding its numbers. A newer version is ignored and leaves
// them empty.
bool machines_section(Parser& p, bool& applies, bool& ok) {
    bool have_version = false, have_profile = false, same_profile = false, have_machines = false, valid = true;
    u32 version = 0;
    applies = ok = false;
    clear_maps();
    listed_count = 0;
    if (p.peek() != '{') return p.skip();
    const bool read = p.object([&](const Text& key) {
        if (key.is("version")) {
            if (!p.natural(version, have_version)) return false;
            have_version = have_version && version >= 1;
            return true;
        }
        if (key.is("profile")) {
            have_profile = p.peek() == '"';
            if (!have_profile) return p.skip();
            Text profile;
            if (!p.string(profile)) return false;
            same_profile = profile.is("opxy-1.2.1");
            return true;
        }
        if (!key.is("machines")) return p.skip();
        listed_count = 0;
        valid = true;
        have_machines = p.peek() == '{';
        if (!have_machines) return p.skip();
        return p.object([&](const Text& id) { return machine_entry(p, id, valid); });
    });
    if (!read) return false;
    if (!have_version) return true;
    if (version > 1) {  // a newer section: ignored, the rest of the companion used
        ok = true;
        return true;
    }
    for (u32 i = 0; valid && i < listed_count; ++i) valid = listed[i].valid;
    if (!valid || !have_profile || !have_machines) return true;
    ok = true;
    applies = same_profile;
    if (applies) fill_maps();
    return true;
}

// The project binding: false only for malformed JSON.
bool binding_member(Parser& p, u32& bytes, u32& crc, bool& valid) {
    bool have_bytes = false, have_crc = false;
    valid = false;
    if (p.peek() != '{') return p.skip();
    const bool read = p.object([&](const Text& field) {
        if (field.is("bytes")) return p.natural(bytes, have_bytes);
        if (!field.is("crc32")) return p.skip();
        have_crc = p.peek() == '"';
        if (!have_crc) return p.skip();
        Text text;
        if (!p.string(text)) return false;
        have_crc = text.length == 8;
        crc = 0;
        for (u32 i = 0; have_crc && i < 8; ++i) {
            const char c = text.bytes[i];
            have_crc = digit(c) || (c >= 'a' && c <= 'f');
            crc = crc << 4 | static_cast<u32>(digit(c) ? c - '0' : c - 'a' + 10);
        }
        return true;
    });
    valid = have_bytes && have_crc;
    return read;
}

master_processor::State master_state;
bool master_applies;
master_processor::State parsed_master[master_processor::max_processors+1];
u32 bad_master_values[master_processor::max_processors+1];
void master_defaults() {
    for(u32 i=0;i<=master_processor::max_processors;++i){parsed_master[i]=master_processor::defaults(i);bad_master_values[i]=0;}
    master_state=master_processor::defaults();
}
bool master_section(Parser& p,bool& valid) {
    master_applies=false;master_defaults();valid=false;
    if(p.peek()!='{')return p.skip();
    bool version_ok=false,sweep_ok=false,processor_ok=false,available=false,known_eq=false;
    u32 version=0,sweep=512,type=0;
    const bool read=p.object([&](const Text& key){
        if(key.is("version"))return p.natural(version,version_ok);
        if(key.is("sweep"))return p.natural(sweep,sweep_ok);
        if(key.is("parameters")) {
            master_defaults();
            if(p.peek()!='{'){for(auto& bad:bad_master_values)bad=~0u;return p.skip();}
            return p.object([&](const Text& id){
                // Keep bounded candidate values until processor identity is known;
                // JSON field order must not select another processor's parameter map.
                bool matched=false,ok=false;u32 value=0;
                for(u32 t=0;t<=master_processor::processor_count();++t) {
                    u32 count=0;const auto* params=master_processor::parameters(count,t ? t : 1);
                    for(u32 i=0;i<count;++i)if(id.is(params[i].id)) {
                        if(!matched){matched=true;if(!p.natural(value,ok))return false;}
                        if(!ok || value>0x7fffffffu) bad_master_values[t] |= 1u << i;
                        else {
                            bad_master_values[t] &= ~(1u << i);
                            parsed_master[t].values[i]=static_cast<i32>(value);
                        }
                    }
                }
                return matched ? true : p.skip();
            });
        }
        if(!key.is("processor"))return p.skip();
        processor_ok=false;available=false;known_eq=false;type=0;
        if(p.peek()!='"')return p.skip();
        Text id;if(!p.string(id))return false;
        for(u32 i=1;i<=master_processor::processor_count();++i)if(id.is(master_processor::owner(i))){type=i;available=true;break;}
        known_eq=id.is("eq");processor_ok=true;return true;
    });
    valid=version_ok && version>=1;
    master_applies=valid && processor_ok && ((version==1 && sweep_ok && sweep<=1023) || (version==2 && (!available || !bad_master_values[type])));
    if(master_applies) {
        master_state=parsed_master[type];master_state.type=type;
        if(!available && !known_eq)master_state=master_processor::defaults();
        if(version==1 && (available || known_eq))master_state.values[0]=static_cast<i32>(sweep<<21);
    }
    return read;
}

// open-xy.locks (docs/projects.md): false only for malformed JSON; `ok` says it is an
// object with a positive integer version, as any section. Version 1's pool goes byte by
// byte to the step locks service's staged pool; locks_ok says it was read whole. A newer
// version is ignored.
bool locks_ok;
bool locks_section(Parser& p, bool& ok, bool load) {
    ok = locks_ok = false;
    if (load) sdk_project_locks_begin();
    if (p.peek() != '{') return p.skip();
    bool version_ok = false, pool_ok = false;
    u32 version = 0;
    const bool read = p.object([&](const Text& key) {
        if (key.is("version")) return p.natural(version, version_ok);
        if (!load || !key.is("pool")) return p.skip();
        sdk_project_locks_begin();
        pool_ok = false;
        if (p.peek() != '"') return p.skip();
        return p.base64([](u32 byte) { sdk_project_locks_byte(byte); }, pool_ok);
    });
    ok = version_ok && version >= 1;
    locks_ok = ok && version == 1 && pool_ok;
    return read;
}

// What one parsed companion applies or keeps: decided once, for the whole file.
struct Acceptance {
    bool machines = false;  // its machine numbers apply to this firmware
};

// The entries of the last open-xy.control section, and whether it is version 1.
bool control_current;
u32 control_from, control_to, aux_from[16];
const u32 kAuxWords = 8;

// A track or pattern key as the canonical decimal it names, 0..15.
bool aux_index(const Text& key, u8& out) {
    for (u8 i = 0; i < 16; ++i) {
        char text[3];
        u32 n = 0;
        if (i >= 10) text[n++] = static_cast<char>('0' + i / 10);
        text[n++] = static_cast<char>('0' + i % 10);
        if (n == key.length && equal(key.bytes, text, n)) {
            out = i;
            return true;
        }
    }
    return false;
}

// Every section must be an object with a positive integer version.
bool other_section(Parser& p, bool& ok) {
    ok = false;
    if (p.peek() != '{') return p.skip();
    bool positive = false;
    u32 version = 0;
    const bool read = p.object([&](const Text& field) {
        if (!field.is("version")) return p.skip(kDepth - 1);
        return p.natural(version, positive);
    });
    ok = positive && version >= 1;
    return read;
}

// One entry's base64, decoded into its record: `exact` bytes and no more.
bool control_string(Parser& p, Staging& s, u32 exact = 0) {
    bool decoded = false;
    u32 count = 0;
    bool fits = true;
    if (p.peek() != '"') {
        if (!p.skip()) return false;
        s.end_control(false);
        return true;
    }
    const bool read = p.base64([&](u32 b) {
        if (!fits) return;
        if (!s.put(static_cast<u8>(b))) fits = false;
        else ++count;
    }, decoded);
    s.end_control(read && decoded && fits && (!exact || count == exact));
    return read;
}

// open-xy.control: what each track control machine keeps, by machine ID, and
// each aux track pattern's stock controls. An entry that is not a base64 string
// of the size its machine takes is skipped on its own, as the format says.
bool control_section(Parser& p, Staging& s, bool& ok, bool load) {
    ok = control_current = false;
    control_from = control_to = s.mark();
    for (auto& start : aux_from) start = s.mark();
    if (p.peek() != '{') return p.skip();
    bool version_ok = false;
    u32 version = 0;
    const bool read = p.object([&](const Text& key) {
        if (key.is("version")) return p.natural(version, version_ok);
        if (key.is("machines")) {
            control_from = s.mark();
            if (p.peek() != '{') return p.skip();
            return p.object([&](const Text& id) {
                if (!load || !machine_name(id) || !s.begin(reinterpret_cast<const u8*>(id.bytes), id.length,
                                                           opxy::control::saved_capacity))
                    return p.skip();
                return control_string(p, s);
            });
        }
        if (!key.is("aux")) return p.skip();
        for (auto& start : aux_from) start = s.mark();
        if (p.peek() != '{') return p.skip();
        return p.object([&](const Text& track) {
            u8 t;
            if (!aux_index(track, t)) return p.skip();
            aux_from[t] = s.mark();
            if (p.peek() != '{') return p.skip();
            return p.object([&](const Text& pattern) {
                u8 key[2] = {t, 0};
                if (!load || !aux_index(pattern, key[1])) return p.skip();
                if (!s.begin(key, sizeof key, kAuxWords * 4)) return p.skip();
                return control_string(p, s, kAuxWords * 4);
            });
        });
    });
    ok = version_ok && version >= 1;
    control_current = ok && version == 1;
    control_to = s.mark();
    return read;
}

// Reads the companion once: true when it is valid as a whole file, `machines`
// when its machine numbers apply here, and the binding it gives. Whatever the
// hook keeps from it is staged as it streams; a refused file keeps nothing.
bool read_document(File* file, Staging& s, Acceptance& accepted, CompanionDigest& bound,
                   CompanionDigest* previous = nullptr) {
    Parser p(file, previous);
    bool format = false, version = false, binding = false, sections = false;
    bool names_ok = true;
    bool own_machines = true, own_locks = true, own_control = true, own_master = true;
    accepted = Acceptance();
    master_applies = false;
    master_defaults();
    locks_ok = false;
    control_current = false;
    control_from = control_to = 0;
    clear_maps();
    const bool read = p.object([&](const Text& key) {
        if (key.is("format")) {
            format = p.peek() == '"';
            if (!format) return p.skip();
            Text text;
            if (!p.string(text)) return false;
            format = text.is("open-xy-project");
            return true;
        }
        if (key.is("version")) {
            u32 number = 0;
            if (!p.natural(number, version)) return false;
            version = version && number == 1;  // 0 is invalid; a newer envelope is ignored
            return true;
        }
        if (key.is("project")) return binding_member(p, bound.bytes, bound.crc, binding);
        if (!key.is("sections")) return p.skip();
        // Only the last sections object counts.
        accepted = Acceptance();
        master_applies = false;
        master_defaults();
        locks_ok = false;
        control_current = false;
        control_from = control_to = 0;
        clear_maps();
        s.reset();
        names_ok = true;
        own_machines = own_locks = own_control = own_master = true;
        sections = p.peek() == '{';
        if (!sections) return p.skip();
        return p.object([&](const Text& name) {
            if (!section_name(name)) {
                names_ok = false;
                return p.skip();
            }
            if (name.is("open-xy.machines")) return machines_section(p, accepted.machines, own_machines);
            // Walk the same known objects in both modes. Only an unknown
            // value consumes skip depth; a save never stages old SDK data.
            if (name.is("open-xy.locks")) return locks_section(p, own_locks, !previous);
            if (name.is("open-xy.control")) return control_section(p, s, own_control, !previous);
            if (name.is("open-xy.master-filter")) return master_section(p, own_master);
            const auto* id = reinterpret_cast<const u8*>(name.bytes);
            const bool keep = previous && !(name.length >= 8 && equal(name.bytes, "open-xy.", 8));
            if (keep) {
                p.peek();  // omit whitespace before the section
                if (!s.begin(id, name.length, kCompanionLimit)) return false;
                p.record(&s);
            }
            bool ok;
            const bool parsed = other_section(p, ok);
            if (keep) {
                p.record(nullptr);
                s.end(ok);
            } else s.verdict(id, name.length, ok);
            return parsed;
        });
    });
    const bool whole = read && p.end();
    if (!p.finish()) s.failed = true;
    return whole && !s.failed && format && version && binding && sections && names_ok &&
           own_machines && own_locks && own_control && own_master && s.all_valid();
}

enum class Match { None, Primary, Stage, Failed };

// Select against the project as it is now, before applying anything or
// calling stock save. Never merge two documents. A valid primary wins; a
// lone .new may stand in only for a missing or provably stale primary.
Match select_companion(const char* path, Staging& data, Acceptance& accepted, Previous* previous = nullptr) {
    if (previous && (!companion_path(path, stage_path, ".new") || !companion_path(path, backup_path, ".bak")))
        return Match::Failed;
    CompanionDigest current;
    File* file = file_open(previous ? companion : read_companion_path, "rb");
    const bool present = file != nullptr;
    if (previous) previous->replacing = present;
    if (file) {
        CompanionDigest bound;
        const bool valid = read_document(file, data, accepted, bound, previous ? &previous->primary : nullptr);
        if (!file_close(file) || data.failed) return Match::Failed;
        if (valid) {
            if (!measure(path, current)) return Match::Failed;
            if (previous && duplicate_of(stage_path, companion, previous->primary)) {
                if (!companion_path(path, archive_path, ".old")) return Match::Failed;
                previous->duplicate = true;
                if (!(current == bound)) {
                    data.reset();
                    return Match::None;
                }
            }
            if (current == bound) return Match::Primary;
        }
        data.reset();
        if (!valid) return Match::None;
    }
    if (!previous && !companion_path(path, read_companion_path, ".bak")) return Match::Failed;
    if (exists(previous ? backup_path : read_companion_path)) return Match::Failed;
    if (!previous && !companion_path(path, read_companion_path, ".new")) return Match::Failed;
    File* stage = file_open(previous ? stage_path : read_companion_path, "rb");
    if (!stage) return Match::None;
    CompanionDigest bound;
    const bool valid = read_document(stage, data, accepted, bound, previous ? &previous->staged : nullptr);
    if (!file_close(stage) || !valid || (!present && !measure(path, current)) || !(current == bound))
        return Match::Failed;
    return Match::Stage;
}

// Rewrites every pattern's machine number on the instrument, CV and send tracks
// (docs/abi-1.2.1.md, project companions).
void remap(unsigned char* project) {
    for (u32 track = 0; track < 16; ++track) {
        if (track >= 8 && track < 14 && track != 11) continue;  // the other aux tracks hold no machine number
        const u32* map = track < 14 ? engine_map : effect_map;
        const u32 limit = track < 14 ? kNumbers : kEffectNumbers;
        unsigned char* base = project + 0xd7c + track * 0x53f44;
        u32 patterns = *reinterpret_cast<u32*>(base + 0x53f40);
        if (patterns > 16) patterns = 16;
        for (u32 k = 0; k < patterns; ++k) {
            u32& number = *reinterpret_cast<u32*>(base + k * 0x53f4 + 0x18);
            if (number < limit && map[number] != kUnlisted) number = map[number];
        }
    }
}

// Applies the companion to the inactive project buffer: true when it is valid
// and still describes the file, once. Any problem leaves the project as saved
// and keeps nothing from it.
bool apply_companion(void* project, const char* path, Staging& controls) {
    Acceptance accepted;
    if (!companion_path(path, read_companion_path)) return false;
    const Match match = select_companion(path, controls, accepted);
    if (match != Match::Primary && match != Match::Stage) return false;
    if (accepted.machines) remap(static_cast<unsigned char*>(project));
    if (master_applies)
        master_processor::loaded_state(static_cast<u32>(reinterpret_cast<opxy::platform::Address>(project)),
                                       master_state);
    return true;
}
}

// What the companion just applied holds for these callers. The bytes are the
// ones this hook decoded from the accepted file, never a second read of it.
const u8* opxy::platform::companion_machine_data(const char* name, u32& size) {
    size = 0;
    if (!delivering || !name || !control_current) return nullptr;
    u32 length = 0;
    while (length < 0xff && name[length]) ++length;
    const auto found = delivering->find(reinterpret_cast<const u8*>(name), length, control_from, control_to);
    if (!found.valid || !found.count) return nullptr;
    size = found.count;
    return found.data;
}
const u8* opxy::platform::companion_aux_data(u32 track, u32 pattern) {
    if (!delivering || !control_current || track >= 16 || pattern >= 16) return nullptr;
    const u8 key[2] = {static_cast<u8>(track), static_cast<u8>(pattern)};
    const auto found = delivering->find(key, sizeof key, aux_from[track], control_to);
    return found.valid && found.count == kAuxWords * 4 ? found.data : nullptr;
}

u32 sdk_project_save(void* project, const char* path) {
    if (!path || !companion_path(path, companion)) return save(project, path);
    Staging foreign;
    Acceptance accepted;
    Previous previous;
    const Match match = select_companion(path, foreign, accepted, &previous);
    const u32 saved = save(project, path);
    CompanionDigest binding;
    if (!saved) return saved;
    if (match == Match::Failed || !measure(path, binding) ||
        !update_companion(project, binding, foreign, previous, match == Match::Stage))
        notify(kPartialSave);
    return saved;
}

// Stock's deserialize, then the companion's numbers, step locks and controls.
// The project is the inactive buffer, which nothing reads until stock validates
// it and makes it pending.
u32 sdk_project_load(void* project, const char* path) {
    // A project may load before startup has built the machine tables; stock's deserialize
    // already asks for this selection's players, so they are built first.
    sdk_machine_tables();
    master_processor::clear_pending();
    sdk_project_locks_begin();
    const u32 loaded = deserialize(project, path);
    if (loaded && project && path) {
        Staging controls;
        const bool accepted = apply_companion(project, path, controls);
        sdk_project_locks_loaded(project, accepted && locks_ok);
        delivering = accepted ? &controls : nullptr;
        sdk_project_loaded(path);
        delivering = nullptr;
    }
    return loaded;
}
