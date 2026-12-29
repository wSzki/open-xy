// Project companions (docs/projects.md): what a saved project's machine numbers meant.
#pragma once
#include <opxy/types.hpp>

namespace opxy { namespace platform {
// A machine's ID and the absolute symbols holding its engine or effect number and page.
struct CompanionMachine {
    const char* id;
    const char* number;
    const char* page;
    bool effect;
};

// Valid only during sdk_project_loaded. These are the last entries decoded by
// the hook that accepted the binding, never a second read of either file.
const u8* companion_machine_data(const char* name, u32& size);
const u8* companion_aux_data(u32 track, u32 pattern);
}}

// The selected machines, sorted by ID and ending with a null ID: the table startup builds
// from their records (machine_tables.cpp).
extern "C" const opxy::platform::CompanionMachine* sdk_companion_machines __asm__("sdk_companion_machines");

// What track control machines keep, written to CompanionWriter: generated in
// startup.cpp, which reaches the control service (track_control_project.cpp) when the
// collection links it.
extern "C" opxy::u32 sdk_project_kept(void* file) __asm__("sdk_project_kept");
