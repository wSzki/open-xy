/// @file
/// @brief Optional synth note hook, shared by native and preview adapters.
#pragma once

#include <opxy/core/TypeTraits.hpp>
#include <opxy/types.hpp>

namespace sdk_voice_hook {
/// @return A reference for unevaluated callback expressions only.
template <class T> T& argument();

/// @brief Detect a callable note by argument-dependent lookup, without a fallback in scope.
/// @return True when the machine accepts the three arguments.
template <class V, class S, class = decltype(note(argument<V>(), argument<S>(), opxy::u32{}))>
constexpr bool viable(int)
{
    return true;
}

/// @return False when substitution removed the first overload.
template <class V, class S> constexpr bool viable(long)
{
    return false;
}

/// @return Whether to retain a velocity for this machine's notes.
template <class V, class S> constexpr bool declared()
{
    return viable<V, S>(0);
}
} // namespace sdk_voice_hook

namespace sdk_voice_note {
/// Full-scale note-on when the caller has no velocity.
constexpr opxy::u32 kFullVelocity = 127;

/// An exact machine overload wins over this template. A near miss that needs a conversion
/// would instead select it, which the assertion in call() diagnoses. Never called.
struct Fallback {};
template <class V, class S> Fallback note(V&, S&, opxy::u32);

/// @brief Deliver each onset before start, after initialize for a new voice. Audio thread only.
/// @param voice The machine's initialized voice.
/// @param shared The machine's shared state.
/// @param velocity Note-on velocity, 1..127. Use full velocity when no value is available.
template <class V, class S> void call(V& voice, S& shared, opxy::u32 velocity = kFullVelocity)
{
    if constexpr (sdk_voice_hook::declared<V, S>()) {
        using Result = decltype(note(voice, shared, velocity));
        static_assert(opxy::core::IsSame<Result, void>::kValue,
                      "note must be void note(Voice&, Shared&, opxy::u32) in the machine namespace");
        note(voice, shared, velocity);
    }
}
} // namespace sdk_voice_note
