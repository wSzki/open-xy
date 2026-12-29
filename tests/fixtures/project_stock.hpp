// Stock's 1.2.1 stream flags in front of real host stdio, plus the GUI heap,
// logger and file removal. The failure names select a transaction boundary.
#pragma once
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>

namespace project_stock {
using opxy::platform::Address;
using opxy::u32;

bool fail(const std::string& phase) {
    const char* fault = std::getenv("OPXY_TEST_PROJECT_FAILURE");
    return fault && phase == fault;
}
struct File {
    opxy::u16 flags;
    std::FILE* stream;
    std::string phase;
    bool output;
};
u32 publications, reads;
void* open(const char* path, const char* mode) {
    const std::string name(path);
    const bool output = mode[0] == 'w';
    std::string phase = name.find(".oxy.new") != std::string::npos ? "stage" :
                        name.find(".oxy.bak") != std::string::npos ? "backup" :
                        name.find(".oxy.old") != std::string::npos ? "archive" :
                        name.find(".oxy") == std::string::npos ? "project" :
                        output ? (++publications == 1 ? "publish" : "restore") :
                        publications ? "published" : "old";
    if (phase == "old" && ++reads > 1 && fail("second-read")) return nullptr;
    if (fail(phase + "-open")) return nullptr;
    auto* stream = std::fopen(path, mode);
    if (!stream) return nullptr;
    if (phase == "publish" && fail("interrupted")) std::_Exit(17);
    return new File{0, stream, phase, output};
}
u32 read(void* data, u32 size, u32 count, void* file) {
    auto& f = *static_cast<File*>(file);
    if (fail(f.phase + "-read")) {
        f.flags |= 0x200;
        return 0;
    }
    const u32 n = static_cast<u32>(std::fread(data, size, count, f.stream));
    if (std::ferror(f.stream)) f.flags |= 0x200;
    if (std::feof(f.stream)) f.flags |= 0x100;
    if (n && fail(f.phase + "-mismatch")) static_cast<unsigned char*>(data)[0] ^= 1;
    return n;
}
u32 write(const void* data, u32 size, u32 count, void* file) {
    auto& f = *static_cast<File*>(file);
    if (fail(f.phase + "-write") || (fail("failed-restore") && (f.phase == "publish" || f.phase == "restore"))) {
        std::fwrite(data, 1, size * count / 2, f.stream);
        f.flags |= 0x200;
        return 0;
    }
    if (fail(f.phase + "-corrupt")) {
        std::string corrupt(static_cast<const char*>(data), size * count);
        const auto digit = corrupt.find("737");
        corrupt[digit == std::string::npos ? 0 : digit] ^= 1;
        return static_cast<u32>(std::fwrite(corrupt.data(), size, count, f.stream));
    }
    return static_cast<u32>(std::fwrite(data, size, count, f.stream));
}
int close(void* file) {
    auto* f = static_cast<File*>(file);
    const bool error = std::fclose(f->stream) != 0 ||
                       ((f->output || f->phase == "old" || f->phase == "project") && fail(f->phase + "-close"));
    delete f;
    return error ? -1 : 0;
}
u32 exists(const char* path) {
    std::FILE* file = std::fopen(path, "rb");
    if (file) std::fclose(file);
    return file != nullptr;
}
int unlink(const char* path) { return std::remove(path) == 0 ? 0 : -1; }
void log(u32, const char*, u32, const char* message, ...) { std::fprintf(stderr, "%s\n", message); }
void popup(const char* message, u32, u32, u32) { std::fprintf(stderr, "%s\n", message); }
u32 heap[] = {1, 2};
void lock(u32, opxy::i32) {}
void unlock(u32, u32, u32, u32) {}
void* allocate(u32, u32 bytes) {
    static u32 allocations;
    if (fail("allocate") || (fail("single-pool") && (bytes > 64 * 1024 || allocations++))) return nullptr;
    return std::malloc(bytes);
}
Address address(Address a) {
    switch (a) {
    case 0x8fed0348: return reinterpret_cast<Address>(&open);
    case 0x8fed05bc: return reinterpret_cast<Address>(&read);
    case 0x8fed0780: return reinterpret_cast<Address>(&write);
    case 0x8fed00ae: return reinterpret_cast<Address>(&close);
    case 0x8c040c24: return reinterpret_cast<Address>(&exists);
    case 0x8c0bd666: return reinterpret_cast<Address>(&unlink);
    case 0x8c042efc: return reinterpret_cast<Address>(&log);
    case 0x8d549168: return reinterpret_cast<Address>(&popup);
    case 0x08036aa4: return reinterpret_cast<Address>(heap);
    case 0x08036aa8: return reinterpret_cast<Address>(heap + 1);
    case 0x8c03e6f4: return reinterpret_cast<Address>(&lock);
    case 0x8c03e9c8: return reinterpret_cast<Address>(&unlock);
    case 0x8c048788: return reinterpret_cast<Address>(&allocate);
    case 0x8d4d2910: return reinterpret_cast<Address>(&std::free);
    }
    return 0;
}
}
