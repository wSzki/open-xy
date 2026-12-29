# SDK worklog

## 2026-12-29 | Trio, OS 1.2.1

Preserve the combined SDK on top of the OneZeroOne save fix. The Wurli display reads held pitches from the unused pad controls. The native voice adapter applies the requested gain after rendering. The browser preview does not apply this gain.

## 2026-12-29 | OneZeroOne, OS 1.2.1

Preserve the SDK used for the emulator build on top of upstream `9a6b1b8a`. The native build, project storage, compiler checks and preview share the same machine records. This branch is a snapshot, not an upstream release.

OneZeroOne uses Shift slot 13 for note priority and slot 16 for automatic portamento. Normal slots retain their numbering. Live and sequencer keys have separate priority orders. Poly keeps independent voices.

Repeated autosaves left a duplicate `.oxy.new` because the old cleanup call only checked whether the file existed. Use stock unlink and preserve verified duplicates as `.oxy.old`. The emulator reproduced the warning and verified recovery on a previously affected workspace.
