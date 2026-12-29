/// @file

// GUI-side note gates. Only this platform layer knows stock's note map and
// release routing. No audio callback reads or writes this state.
#pragma once
#include <opxy/draw.hpp>

extern "C" {
/// @brief Collect GUI note counters and any requested live pitch mask in one scan.
/// @param track Instrument track 0..7. Other tracks have no live gates.
/// @param input Initialized screen input. Extended synths call prepareHeldPitches first;
///     the request travels in the unused drum controls to keep the loadable ABI unchanged.
void sdk_display_note_activity(opxy::u32 track, opxy::draw::Input* input) __asm__("sdk_display_note_activity");
opxy::u32 sdk_note_off(opxy::u32 track, opxy::u32 note) __asm__("sdk_note_off");
// A track's gate map and each pitch's release count (wrapping), so the screen
// can tell which pitches started between two frames.
void sdk_note_pitches(opxy::u32 track, opxy::u8* held, opxy::u8* released) __asm__("sdk_note_pitches");
}
