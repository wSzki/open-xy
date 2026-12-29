#pragma once
#include <opxy/types.hpp>

// SDK 1.32: a synth may define void note(Voice&, Shared&, opxy::u32 velocity)
// in its own namespace. Dispatch just before start, never on a pitch retune.
// This also builds freestanding, without C++ library headers.
namespace sdk_voice_note {
namespace probe {
template<class T> T&& argument();  // unevaluated only
struct Yes { static const bool value = true; };
struct No { static const bool value = false; };
template<class T> struct IsVoid : No {};
template<> struct IsVoid<void> : Yes {};

// ADL only, before the fallback is declared. A by-value or const-reference
// parameter would also accept a temporary and could lose the strike.
template<class V, class S>
auto accepts(int) -> decltype(void(note(argument<V>(), argument<S>(), argument<opxy::u32&>())), Yes());
template<class V, class S> No accepts(long);
template<class V, class S> using Accepts = decltype(accepts<V, S>(0));
}

// An exact non-template overload beats this fallback. Its distinct result
// lets the package report the callback actually selected by the compiler.
struct Absent {};
template<class V, class S> inline Absent note(V&, S&, opxy::u32) { return {}; }
template<class V, class S> constexpr bool enabled() {
    return probe::IsVoid<decltype(note(probe::argument<V&>(), probe::argument<S&>(),
                                       probe::argument<opxy::u32&>()))>::value;
}

template<class V, class S> inline void call(V& voice, S& shared, opxy::u32 velocity) {
    static_assert(!probe::Accepts<V&&, S&>::value && !probe::Accepts<V&, S&&>::value,
                  "note must be void note(Voice&, Shared&, opxy::u32); pass both states by mutable reference");
    static_assert(!probe::Accepts<V&, S&>::value || enabled<V, S>(),
                  "note must return void and take opxy::u32 velocity");
    note(voice, shared, velocity);
}

inline opxy::u8 bounded(opxy::u32 velocity) {
    return static_cast<opxy::u8>(velocity < 1u ? 1u : velocity > 127u ? 127u : velocity);
}
}
