// Track control's data kept with each project (docs/projects.md, open-xy.control):
// what each machine keeps, and which machine holds each aux track it took over
// with the stock role's controls kept aside (aux_tracks.cpp). Part of the
// control service, so only builds with a track control machine link it.
// The companion writer calls sdk_control_kept_write, through startup.cpp, with the
// checked stream, at the start of the SDK sections.
//
// Stock loads every project through one call of read(project, path) (8d599b10, from
// 8d58913e in 8d5890b0), which the project companion hooks (project_companion.cpp);
// after a read that succeeds, it calls sdk_control_kept_load, through startup.cpp, and
// track control machines get back what they kept. A new project reads no file: stock clears the project (8d588114,
// from 8d572f70) or clears it at random (8d588988, from 8d572ff8). Both do nothing
// while a project is loading (the word at 840a0528); otherwise machines then get
// nothing back, as after loading a project without their data.
#include "project_files.hpp"
#include "project_companion.hpp"
#include "track_control.hpp"
#include "stock.hpp"
extern "C" opxy::u32 sdk_control_kept_write(void* file) __asm__("sdk_control_kept_write");
extern "C" void sdk_control_kept_load(const char* path) __asm__("sdk_control_kept_load");
extern "C" opxy::u32 sdk_project_clear(opxy::u32, opxy::u32, opxy::u32) __asm__("sdk_project_clear");
extern "C" opxy::u32 sdk_project_clear_random(opxy::u32, opxy::u32, opxy::u32) __asm__("sdk_project_clear_random");

namespace {
using opxy::u32;
using opxy::platform::stock;

const u32 kProjectLoading = 0x840a0528;

// The save callback writes at most one machine's declared capacity. On load
// the decoded entries belong to the companion hook until delivery finishes.
unsigned char kept[opxy::control::saved_capacity];

// Track and pattern indices in decimal: the keys of the "aux" object and of
// each track's object in it.
const char* const kAuxKeys[opxy::control::all_tracks] = {
    "0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12", "13", "14", "15"};
const u32 kAuxControls = 8, kAuxPatterns = 16;
// Whether machine ID `a` sorts before `b`, byte by byte.
bool before(const char* a, const char* b) {
    while (*a && *a == *b) ++a, ++b;
    return static_cast<unsigned char>(*a) < static_cast<unsigned char>(*b);
}
// Indices 0..15 as their keys sort, as strings.
const u32 kKeyOrder[] = {0, 1, 10, 11, 12, 13, 14, 15, 2, 3, 4, 5, 6, 7, 8, 9};

void load_kept() {
    sdk_control_forget();
    for (u32 i = 0; i < sdk_control_machine_count; ++i) {
        const opxy::platform::ControlMachine& m = sdk_control_machines[i];
        if (!m.load || m.ready() != 1) continue;
        u32 count = 0;
        const auto* data = opxy::platform::companion_machine_data(m.name, count);
        opxy::platform::control_loaded(m);
        if (data && count <= m.saved_bytes) m.load(data, count);
        else m.load(kept, 0);
    }
    // By aux track, each pattern a machine held: base64 of the role's eight
    // controls. Which machine holds a pattern is in the project itself.
    if (sdk_aux.forget) sdk_aux.forget();
    if (!sdk_aux.restore) return;
    for (u32 t = 0; t < opxy::control::all_tracks; ++t) {
        for (u32 p = 0; p < kAuxPatterns; ++p) {
            const auto* data = opxy::platform::companion_aux_data(t, p);
            if (!data) continue;
            opxy::i32 controls[kAuxControls];
            for (u32 i = 0; i < kAuxControls; ++i)
                controls[i] = static_cast<opxy::i32>(data[4 * i] | data[4 * i + 1] << 8 | data[4 * i + 2] << 16 |
                                                     static_cast<u32>(data[4 * i + 3]) << 24);
            sdk_aux.restore(t, p, controls);
        }
    }
}

// After a new project: every machine that keeps data gets nothing back, and
// every aux track has its stock role.
void forget_kept() {
    sdk_control_forget();
    for (u32 i = 0; i < sdk_control_machine_count; ++i) {
        const opxy::platform::ControlMachine& m = sdk_control_machines[i];
        if (!m.load || m.ready() != 1) continue;
        opxy::platform::control_loaded(m);
        m.load(kept, 0);
    }
    if (sdk_aux.forget) sdk_aux.forget();
}
}

// "open-xy.control": by aux track index, the stock role's controls kept aside
// for each pattern a machine holds, by pattern index, and what each track
// control machine keeps, by machine ID, in the canonical form
// (docs/projects.md): keys sorted, two-space indentation.
extern "C" u32 sdk_control_kept_write(void* file) {
    auto& out = *static_cast<opxy::platform::CompanionWriter*>(file);
    u32 held = 0, listed = 0;
    for (u32 t : kKeyOrder) {
        u32 patterns = 0;
        for (u32 p : kKeyOrder) {
            const opxy::i32* controls = sdk_aux.kept ? sdk_aux.kept(t, p) : nullptr;
            if (!controls) continue;
            if (!patterns++) {
                out.put(held++ ? "\n        },\n        \"" : "    \"open-xy.control\": {\n      \"aux\": {\n        \"");
                out.put(kAuxKeys[t]);
                out.put("\": {\n          \"");
            } else {
                out.put(",\n          \"");
            }
            out.put(kAuxKeys[p]);
            out.put("\": \"");
            for (u32 i = 0; i < kAuxControls; ++i)
                for (u32 b = 0; b < 4; ++b)
                    kept[4 * i + b] = static_cast<unsigned char>(static_cast<u32>(controls[i]) >> (8 * b));
            out.base64(kept, kAuxControls * 4);
            out.byte('"');
        }
    }
    if (held) out.put("\n        }\n      },\n");
    // Machines by ID, as the canonical form sorts keys.
    const char* last = nullptr;
    for (u32 n = 0; n < sdk_control_machine_count; ++n) {
        const opxy::platform::ControlMachine* next = nullptr;
        for (u32 i = 0; i < sdk_control_machine_count; ++i) {
            const opxy::platform::ControlMachine& c = sdk_control_machines[i];
            if (c.name && (!last || before(last, c.name)) && (!next || before(c.name, next->name))) next = &c;
        }
        if (!next) break;
        last = next->name;
        const opxy::platform::ControlMachine& m = *next;
        if (!m.save || m.ready() != 1) continue;
        const u32 count = m.save(kept);
        if (!count) continue;
        if (count > m.saved_bytes) {
            out.failed = true;
            return 0;
        }
        out.put(listed++ ? ",\n        \"" : held ? "      \"machines\": {\n        \""
                                                 : "    \"open-xy.control\": {\n      \"machines\": {\n        \"");
        out.put(m.name);
        out.put("\": \"");
        out.base64(kept, count);
        out.byte('"');
    }
    if (listed) out.put("\n      },\n");
    if (held || listed) out.put("      \"version\": 1\n    },\n");
    return held + listed;
}

// From the companion's load hook, after a read that succeeded, before stock makes the
// project pending.
void sdk_control_kept_load(const char*) { load_kept(); }

u32 sdk_project_clear(u32 a, u32 b, u32 c) {
    const bool cleared = !opxy::platform::word(kProjectLoading);
    const u32 result = stock<u32(u32, u32, u32)>(0x8d588114)(a, b, c);
    if (cleared) forget_kept();
    return result;
}

u32 sdk_project_clear_random(u32 a, u32 b, u32 c) {
    const bool cleared = !opxy::platform::word(kProjectLoading);
    const u32 result = stock<u32(u32, u32, u32)>(0x8d588988)(a, b, c);
    if (cleared) forget_kept();
    return result;
}
