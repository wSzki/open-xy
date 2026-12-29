# SDK worklog

## 2026-12-29 — Synth velocity

- Port the optional note callback to the shared voice pool and WebAssembly preview on staging `d1ddedb3`.
- The earlier diagnostic firmware produced all six expected pitch bands for a fixed USB MIDI note in emu-xy. The new diagnostic uses a distinct frequency for each velocity to test the current adapter.
- Keep private firmware, recordings and snapshots outside the checkout. Physical device behavior and timing remain unverified.
