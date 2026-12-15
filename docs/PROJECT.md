# Technical record

## Architecture

1. The desktop GUI, CLI and local stdio MCP server share `JobService`. A job records the input, catalog fingerprint, profile, option revisions and attempt index. A bounded retry derives a new candidate from the same seed after a classified mechanical rejection. A loss of focus or unreadable screen pauses the exact candidate.
2. The catalog layer reads the installed competitor database. The generator starts from observed relationships among body, model, trim, engine family and variant, then varies supported parameters and writes a `.car` with fresh linked identifiers. Independent seeded streams handle different design choices. The procedure can combine compatible donor families and can produce geometry and fixtures independently of the selected stock car.
3. The native driver submits the `.car` to an isolated Automation Sandbox, checks the active foreground window, and waits for UI, database and export evidence. Automation performs the engineering calculations and native export. The queue pins candidate hashes and can resume after a desktop interruption.
4. Postprocessing works on a copy of the exported ZIP. Depending on the profile, it fits the driver camera and cockpit, animates the wheel and instruments, projects original fictional emblems and lettering onto the body, assigns the exact display name, and adjusts supported gearbox ratios. The original native ZIP stays separate.
5. Archive validation checks the file and vehicle structure. Optional BeamNG validation runs with a small isolated profile on Small Grid and records physics telemetry. A separate visual tool can capture exterior, underside and cockpit views. A static ZIP pass, a render and a powered run are three different results.

The code is organized around `generator.py`, `generation_profiles.py`, `jobs.py`, `native.py`, `interior.py`, `cockpit.py`, `exterior.py`, `beam_validation.py` and `beam_runtime.py`. The versioned JSON files are small asset-ID indexes and measured fit parameters. The source of native meshes, engineering data and export geometry is the user's installation.

## Development history

| Stage | What came out of it |
| --- | --- |
| Format and automation work | Parsed native configurations, validated exporter archives, built a seed-based generator and added the original desktop and MCP interfaces. |
| Native construction | Indexed the competitor catalog, combined observed components, added bounded parameter changes, fixtures and body morphs. At least one independently composed cross-family export kept five fixtures and spawned, started, idled and drove in BeamNG. |
| Campaign investigation | Generated a mechanical vehicle through Campaign's player-facing AI action. Native logs reported worker execution and completion. The saved car had positive reliability. The read-only bridge mapped Campaign records into a standalone Sandbox `.car`. A complete export and BeamNG pass for that bridge remained unverified. |
| Playable profiles | Added a driver camera, native export recovery, seed names, reproducible attempts, separate static/runtime modes and an opt-in install workflow. V3 added animated steering and instruments. |
| Touring and Inspired | Measured shell and cabin geometry, fit some front and rear seats, sampled body morph responses, improved fixture placement and split recognized body references from power requests. Added stable fictional manufacturer traits and physical branding. Optimized-v2 gearing was exercised on manual, automatic and DCT archives. |
| Last V4 attempt | Added guarded reclick recovery, revised badge projection, experimental electric part selection and validation code, and typed body/engine request parsing. Work ended before the full live acceptance plan. |

Reference checkpoints from the private development history include `28fae1b` (first preserved parser/ZIP validator), `577a587` (observed packages and repair), `6ddd46e` (previous verified desktop source), `6b870e5` (click recovery), and `6a1dacf` (updated badge projection). The public snapshot consolidates the source and interrupted changes. The local Git history and raw reports are retained privately because they contain personal metadata, machine paths and evidence references.

## Findings and limits

- Automation's player-facing AI generator and low-level engine calculators both exist. Finding reflected types, symbols and an archive entry did not establish a callable complete vehicle constructor. The packed script archive opens as a ZIP, but its extracted AI entries remained opaque. No programmatic RNG seeding, deterministic worker invocation or installable in-game UI was established.
- Zero post-engineering reliability, MTTF and trim reliability repeatedly accompanied disabled exports. This was useful for classifying some failed candidates. The underlying failure could vary, and the project never established a universal repair or bypass.
- The external OCR driver improved with region and scale checks and bounded retries. It still depends on window focus, supported screen dimensions, English OCR and a specific native workflow. The exporter has paths and preferences outside the isolated Sandbox save directory.
- Body and cabin fitting use measured geometry and bounded deterministic placement. Some bodies can support compact rear seats, and unsupported configurations can omit them. Shell and fixture changes were verified only on subsets of the catalog. A projected badge that passed a geometry check could still be hard to see in game.
- The last matched Fusca exhaust experiment changed Automation-calculated output from **407.05 to 450.95 kW** for that car. Its request was **735.50 kW**. These values establish neither full target attainment nor a general tuning improvement. The new Kwid/Ferrari composition has no verified realized power.
- A separate donor exported electric parts via Automation's `!ev!` directive, including a battery, motor and controller. The archive retained stale combustion-engine metadata. The new code adapts selected electric components, describes carrier results separately and adds electric telemetry checks. The fresh BYD-inspired candidate imported and calculated, then export paused on focus loss. It has no V4 live physics result. The Tesla, revised badges and requested Ferrari-style swap did not complete full acceptance.
- A previous portable build passed 304 offline tests, 10 historical replay comparisons and four cross-process fixed-ID comparisons. Those older results belong to their checkpoint. The final release notes report current build checks separately.

The ideas left open include a complete deterministic Campaign hybrid, a reversible in-game extension, reliable use of more body families, full V4 desktop and CLI integration, wider electric runtime coverage, better native engine targeting and more visual acceptance. Snorkels were dropped from scope.

## Offline V4 job service example

This uses an installed supported Automation catalog. It serializes a candidate and starts neither game.

```python
from automation_seed.jobs import JobService

service = JobService()
try:
    result = service.start(
        "BYD Dolphin Mini",
        generation_profile="playable-v4",
        generation_options={"input_mode": "inspired-v5", "propulsion": "ev"},
    )
    job_id = result["job_id"]
    pending = service.process_jobs.get(job_id)
    if pending:
        pending.result()
    print(service.report(job_id, reveal=True))
finally:
    service.pool.shutdown()
```
