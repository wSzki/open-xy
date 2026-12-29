# SDK changelog

## 2026-12-29

- The trio branch supports Wurli's held-key display and native output gain alongside OneZeroOne and Chance.
- Repeated saves no longer leave a duplicate `.oxy.new` that blocks later saves. The next save archives an unambiguous duplicate as `.oxy.old`.
- Synths can assign automatic portamento to a continuous Shift control. This leaves a normal control free for stock modulation.
- AUTO synths can use a Shift enum for high, low and last-note priority in Mono and Legato. Poly keeps its independent voices.

## 2026-12-12

- ABI 1 synths can receive strike velocity without losing AUTO portamento in Poly mode. A pitch change alone never triggers another strike. Voice reuse no longer carries stale state or Shift values to a new owner.
- [Project companions](docs/projects.md) now preserve matching third-party sections across saves. The reader validates the whole document before it applies machines, locks or controls. A separate warning reports companion failure after a successful project save.
- External UI and kit builds require fresh output. Native builds reject output paths that overlap inputs, even with `--overwrite`.
- [Native packages](docs/build.md) must link every requested machine. Browser fit analysis can still examine subsets without publishing a partial package. Verification checks the source files and `layout.json`. Use `--source-root OLD NEW` only for matching source trees.
- On Apple silicon, [`toolchain fetch --target-runtime`](docs/toolchain.md) accepts the pinned Blackfin GCC 8 `libgcc.a` from the Windows bundle. It leaves the host tools and compiler pins unchanged.
- The browser installer requires consent and verified backups before replacement. It writes the OS last and retains recovery files across reloads after an interrupted transfer.
- After a failed project companion replacement, a later save can recover one unambiguous staged copy bound to the current project. Conflicting copies still block replacement.
- Direct browser copies require persistent storage. Recovery requires the original serial number and verified original files. Importing a machine pack retires the previous download and prevents copying a stale build.
- Verification now accepts equivalent relocated compilation inputs. Browser fit reports check omitted voices against a fresh build of the full set.
