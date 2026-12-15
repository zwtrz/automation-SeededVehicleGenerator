# V4 experimental final snapshot

Automation Seed was a personal experiment in generating strange, drivable cars from text seeds. This is the last development snapshot. The standalone app keeps the established Playable V2 and experimental V3 workflows while preserving unfinished V4 code in the shared job service.

V4 adds a composition parser that separates body and engine references, a native electric export directive and ZIP adapter, early electric telemetry checks, revised fictional badge projection and more guarded export click recovery. The fresh electric path, gauge integration, new branding across arbitrary bodies and performance targets remain experimental. The desktop selector and release defaults were left as they were.

## What was verified for publication

- The original working tree ran 318 regression tests successfully with the local development artifacts available.
- The clean snapshot on Python 3.11.15 ran 318 tests, with **302 passing and 16 skipped**. The skipped cases require local reference cars or archived exports.
- Three V4 source smoke cases serialized candidates offline. These used a literal combustion-engine seed, a BYD Dolphin Mini-inspired electric plan, and a Kwid with a Ferrari-style engine request.
- The exact executable serialized a Playable V2 candidate in a Unicode workspace. Archive inspection confirmed the V4 composition and EV modules were packaged. This smoke does not run the V4 feature path in either game.
- Neither game was launched for this publication. Earlier native and runtime findings are recorded in the [technical record](docs/PROJECT.md).

The implementation starts from private checkpoint `6a1dacf` plus the pending V4 working tree. Publication adjustments preserve the Python 3.11 compatibility of the badge identifier calculation, keep test fixture paths portable, and use the system-installed Microsoft C++ runtime. The release tag identifies the exact published source tree.

## Artifacts

- `AutomationSeed.exe` is the unsigned Windows x64 app, built with CPython **3.11.15**, PyInstaller **6.16.0** and the checked-in `uv.lock`. Size **26,060,003 bytes**. SHA-256 `81ad974efd0bd2897ed1a6aa461dbe4581880605428c2ef119f093ca230696e8`.
- `SHA256SUMS.txt` lists the executable and notices archive checksums.
- `AutomationSeed-third-party-notices.zip` contains the notices from the build environment. The [third-party notes](THIRD_PARTY.md) explain the boundaries of the distribution.

For the required game builds, startup steps, source compilation and V4 access, see the [README](README.md).
