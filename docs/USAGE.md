# Recorded usage and costs

A local audit found **36 distinct Codex session records** whose initial working directory matched this project checkout and whose logs had a cumulative token counter. These sessions were created from **11 to 14 December 2026**, based on their recorded timestamps. This deliberately narrow query excludes other working directories, agent worktrees, other AI tools, earlier unavailable logs and sessions that were never retained locally.

| Counter | Sum of last recorded cumulative value per matching session |
| --- | ---: |
| Input tokens | 759,746,524 |
| Cached input tokens, included in input | 745,707,382 |
| Input less cached input, calculated | 14,039,142 |
| Output tokens | 2,802,296 |
| Reasoning output tokens, reported as part of output | 1,428,770 |
| Total input plus output | 762,548,820 |

Method. Read session metadata and token-count events from the local active and archived session records. Normalize the initial working directory, select exact matches, deduplicate by session ID, and take the last event containing cumulative usage in each log. Sum those fields once per session. Long retained contexts and repeated cached input contribute to the reported input. Session coverage and any inherited context make this a local telemetry total. It does not establish unique tokens or a billing total.

The project records mention usage limits and interrupted work. No project-specific invoice, model-by-model billing export or reliable time sheet was available for this publication. The actual cash cost and total personal hours are unknown. No API price conversion was applied. Subscription limits and usage telemetry alone cannot establish the amount paid for this project.

Raw logs, authentication data, unrelated sessions and local identifiers remain private.
