// One checked output stream for the envelope, track controls and step locks.
// Startup passes it through the optional services' existing opaque file argument.
#pragma once
#include <opxy/types.hpp>

namespace opxy { namespace platform {
const u32 kCompanionLimit = 64 * 1024;

struct CompanionDigest {
    u32 bytes = 0, crc = 0;
    bool operator==(const CompanionDigest& other) const { return bytes == other.bytes && crc == other.crc; }
    void add(const unsigned char* data, u32 count);
};

class CompanionWriter {
public:
    explicit CompanionWriter(void* file) : file_(file) {}
    void put(const char* s) { while (*s) byte(*s++); }
    void byte(char c) {
        if (count_ == sizeof buffer_) flush();
        if (digest.bytes + count_ == kCompanionLimit) failed = true;
        if (!failed) buffer_[count_++] = static_cast<unsigned char>(c);
    }
    void number(u32 v) {
        char digits[10];
        u32 count = 0;
        do { digits[count++] = static_cast<char>('0' + v % 10); v /= 10; } while (v);
        while (count) byte(digits[--count]);
    }
    void hex(u32 v) {
        for (int shift = 28; shift >= 0; shift -= 4) byte("0123456789abcdef"[(v >> shift) & 15]);
    }
    void base64(const unsigned char* data, u32 bytes) {
        const char* digits = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
        for (u32 i = 0; i < bytes; i += 3) {
            const u32 n = bytes - i, v = data[i] << 16 | (n > 1 ? data[i + 1] << 8 : 0) | (n > 2 ? data[i + 2] : 0);
            byte(digits[v >> 18]);
            byte(digits[v >> 12 & 63]);
            byte(n > 1 ? digits[v >> 6 & 63] : '=');
            byte(n > 2 ? digits[v & 63] : '=');
        }
    }
    void flush();
    CompanionDigest digest;
    bool failed = false;

private:
    void* file_;
    u32 count_ = 0;
    static unsigned char buffer_[1024];  // GUI save path only, not on the firmware stack
};
}}
