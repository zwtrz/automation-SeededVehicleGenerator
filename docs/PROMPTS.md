# Prompts and development process

I worked from continuation prompts and handoffs. The prompts tried to keep a long project coherent across agents and sessions. They covered the expected behavior, the files or logs to inspect, what had already been proved, and the exact work to resume. Below are selected excerpts from the instructions that shaped the project. Paths, machine details and job identifiers are omitted. A task in an old prompt can still be unfinished.

## Native AI and the Campaign bridge

> The original project is a deterministic procedural vehicle generator using arbitrary text seeds.
>
> The native AI should be considered a potential construction and compatibility backend, while our generator supplies deterministic chaos.
>
> Do not present cached replay as true deterministic regeneration.

The Phase 6 prompt asked for the actual Campaign feature to be exercised, the saved database inspected, and its configuration extracted into the existing Sandbox pipeline. It also called for investigation of seed control, smaller native constructors and a reversible runtime extension. The project retained the external serializer while testing these ideas.

## Cutting scope to a playable MVP

> Stop expanding the project scope. The immediate objective is to deliver a usable random-car generator that I can actually play with.
>
> When a candidate is genuinely mechanically invalid, derive a new candidate from the original seed and attempt index.

This instruction prioritized the native import/export driver, retries, verified fixtures, body morphs and a single workflow for generating and driving a car. The follow-up on BeamNG specified Small Grid, full native physics and low system load. It asked for separate Fast, Verified and Play modes.

## Geometry and performance

> Turn remaining geometry diagnostics into deterministic placement corrections.
>
> Aesthetic chaos is desirable; accidental assembly defects are not.

The Touring 2 work asked for shape fitting, surface-relative placement, supported seats and driver alignment. The Fusca and Kwid requests tested whether the system could balance recognizable proportions with a mechanical target. It was important to read actual native power rather than substitute catalog horsepower or make up a number from a BeamNG multiplier.

## V4 continuation

> User-visible outcomes take precedence over additional calibration revisions and reports.
>
> One owner controls games; never launch parallel instances.
>
> User examples are two separate semantic roles: `kwid tunado motor de ferrari` and `tuned kwid with Ferrari's engine` mean **Kwid recipient body**, **tuner styling**, **Ferrari-inspired engine donor/architecture**.

The final development prompt split export reliability, physical branding and EV work among workers. Integration handled composition and the release interface. It asked for a compact BYD-like EV and a Tesla-like sedan, real electric-drive evidence, a compact Kwid with a convincingly different powertrain and ordinary combustion-engine controls. Those were acceptance conditions. They remain incomplete.

## How I used agents

Agents wrote code, inspected local archives, compared database records, built executables and exercised the games when I made the desktop available. I used some agents in parallel on separate files and gave the integrator the shared job service. Handoffs pinned revisions, seed attempts and archive hashes so the next session could resume.

There were genuine improvements. There was also a lot of repeated work. I had to restate priorities, switch agents when they hit usage limits, and check whether an apparent improvement came from a real export, a screenshot, or an offline diagnostic. Some fixes only helped the one vehicle used to develop them. The foreground requirement meant I also had to plan around when I could give the Automation window my attention. Managing all of that took more of my own time than I wanted to keep spending.
