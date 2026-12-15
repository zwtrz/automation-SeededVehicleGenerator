# Automation Seed

[Leia em português do Brasil](README.pt-BR.md)

Automation Seed is a Windows tool that turns a text seed into a car for Automation and BeamNG.drive. I wanted the same seed to give me the same design, whether it was a normal commuter, an ugly hatchback, or something with a frankly ridiculous engine. The important part was being able to drive the result.

I built this as a personal experiment. I wish I still had the motivation to keep going, but it was using up time I wanted for other things. Development has ended. If this sounds like something you would enjoy working on, please fork it and take it in your own direction.

## What you can use

| Workflow | Behavior |
| --- | --- |
| .car only | Builds a candidate from the locally installed Automation catalog with both games closed. |
| Fast | Imports, calculates and exports through Automation, then inspects the resulting BeamNG ZIP. |
| Verified | Adds a BeamNG physics check on Small Grid for startup, ground contact and powered movement. |
| Play | Opens the exported car in an isolated interactive BeamNG profile. |
| Save ZIP / Install | Copies the export to a chosen location or installs it to the regular BeamNG mods folder. Auto-install is off by default. |

**Seed** uses arbitrary text as entropy. **Inspired** interprets some Portuguese and English vehicle, class and performance terms. **AS1** reproduction codes pin a candidate and its revisions. The seed can be recovered from the code. Match the catalog build and any local reference data to replay historical designs.

Playable V2 is the ordinary desktop default for new preferences. Playable V3 adds experimental animated steering and instruments. Touring 2 adds body fitting, cosmetics and cabin work. The final V4 snapshot retains unfinished code for electric propulsion, separate body and engine requests, and revised physical branding. It keeps the existing GUI and defaults. V4 entry points, gauges and live game acceptance are incomplete. See the [release notes](RELEASE_NOTES.md) and [technical record](docs/PROJECT.md).

## Run on Windows

1. Install Automation and, for Verified or Play, BeamNG.drive. The verified Automation Steam build was **25030173** and the BeamNG build used for the documented tests was **0.40.6.0.312033**. Build checks may refuse a newer Automation version.
2. Install the [Microsoft Visual C++ v14 x64 Redistributable](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist) if it is missing. Then download the unsigned Windows executable from [Releases](../../releases). Compare its SHA-256 with the checksum file using `Get-FileHash .\AutomationSeed.exe -Algorithm SHA256`. Keep the accompanying third-party notices.
3. Open the app, enter a seed, and choose **.car only** for an offline first run. For a native export, use the isolated Automation session. Keep its English UI in front with a 1280 × 800 client area and Windows English OCR installed. The driver pauses when focus is lost. Return to Car Manager and resume the same vehicle in the app.
4. Use **Reveal vehicle** to inspect the result. Use **Play in BeamNG**, **Save ZIP** or **Install to BeamNG** once export completes.

Steam discovery normally locates the games. Set `AUTOMATION_SEED_AUTOMATION_DIR` and `AUTOMATION_SEED_BEAMNG_DIR` for custom locations. Source runs use `.local`; the portable app uses `%LOCALAPPDATA%/AutomationSeed`. Override either with `AUTOMATION_SEED_HOME`. The native exporter can also touch exporter preferences, logs and the selected mods destination. The driver tracks these separately from the isolated saves. Back up saves before experimenting.

The public checkout contains source, tests and small compatibility/measurement manifests. It needs the installed game catalog for actual generation. Optional local control artifacts used during development are absent. Some historical paths and geometry tests require those artifacts and skip when unavailable.

## Build and test

Install 64-bit Python 3.11 or newer and [uv](https://docs.astral.sh/uv/). Run these commands in PowerShell from the checkout.

```powershell
uv sync --locked --group build --python 3.11
uv run --locked python -m unittest discover -s tests -v
uv run --locked --group build pyinstaller --distpath dist/release --noconfirm packaging/AutomationSeed.spec
Get-FileHash .\dist\release\AutomationSeed.exe -Algorithm SHA256
```

Build output is `dist/release/AutomationSeed.exe`. The binary is unsigned and repeat builds may differ at the byte level. Use `Launch-GUI.cmd` to run the source GUI, or use the CLI and local stdio MCP entry points.

```powershell
uv run --locked automation-seed environment
uv run --locked automation-seed generate --seed 'banana' --profile playable-v3
uv run --locked automation-seed generate --seed 'Longtail 353' --profile playable-v4
uv run --locked automation-seed native-queue
uv run --locked automation-seed reveal <job-id>
uv run --locked automation-seed-mcp
```

V4 Inspired options are available experimentally through the Python job service. The CLI rejects the combination of `--profile playable-v4` and `--inspired-refined` in this snapshot. See the [job service example](docs/PROJECT.md).

## Project record

- [Architecture, development history and technical discoveries](docs/PROJECT.md)
- [Selected prompts and how AI was used](docs/PROMPTS.md)
- [Recorded token usage and cost limits](docs/USAGE.md)
- [Third-party material](THIRD_PARTY.md)

The original project code is available under the [MIT License](LICENSE). Third-party material retains its own terms.
