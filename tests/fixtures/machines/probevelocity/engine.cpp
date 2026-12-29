#include "core.h"

namespace probevelocity {
inline void initialize(Voice& voice, Shared&, opxy::u32) { voice.velocity = 0; }
// Only start converts a raw strike to an output word. A late note would
// leave the raw byte, and a missing note would produce silence.
inline void start(Voice& voice, Shared&, opxy::u32) { voice.velocity = (voice.velocity & 127u) << 16; }
inline void destroy(Voice&, Shared&, opxy::u32) {}
inline void note(Voice& voice, Shared&, opxy::u32 velocity) { voice.velocity = velocity; }
inline void render(Voice& voice, Shared&, opxy::u32, opxy::Output output,
                   opxy::Parameters, opxy::Pitch) {
    for (unsigned i = 0; i < opxy::block_frames; ++i)
        output[i] = static_cast<opxy::i32>(voice.velocity);
}
}
