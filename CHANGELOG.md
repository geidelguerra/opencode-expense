# Changelog

All notable changes to this plugin are documented here.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.0.7] - 2026-12-17
### Fixed
- Avoid double-counting the cost label width on Omarchy 4.6+ where `BarIconButton` already widens `fixedWidth` by `labelExtent`, keeping the Omarchy 4.5 fallback.

## [1.0.6] - 2026-12-05
### Security
- Model identifiers from SQLite, `opencode stats`, and the Console CSV are capped at 2 KB raw and 128 characters per field, with control characters removed. Oversized DB values group under `unknown` using a BLOB-length check that an early NUL cannot bypass.
- The emitted JSON is capped at 1 MiB. Oversized reports degrade in order: top 12 models plus a rebuilt `Other models` row, then no models, then no budget, then the last-resort shape, keeping totals reconciled where models remain.
- CSV field errors now degrade to `Model breakdown unavailable` instead of collapsing the report, and the panel refuses to parse more than 2 MiB of collector text.

## [1.0.5] - 2026-12-05
### Security
- Credential discovery is bounded. `auth.json` is read only when it is a small regular file: symlinks are followed, but FIFOs, devices, files over 64 KB, and an inode swapped after stat are rejected without blocking. The credential DB query uses the same progress-handler deadline, and both reads share a 3 s cap.
- The local SQLite snapshot and its fallback read are bounded by daemon workers, so a stalled database cannot prevent the panel from receiving local data.
- The collector flushes and closes stdout after emitting its JSON, so the panel sees EOF even if an abandoned daemon worker outlives the run.

## [1.0.4] - 2026-12-05
### Fixed
- HTTP stages now run in daemon worker threads joined for their stage budget. A resolver stalled in `getaddrinfo` can no longer hold the main flow, and a timed-out stage is abandoned without printing or writing anything.
- The collector takes a bounded local SQLite snapshot before Go, Console, or budget requests, so the panel receives local data even when every network stage stalls.
- Go limits still run first, now safely bounded by the worker join and the shared 45 s deadline.

## [1.0.3] - 2026-12-05
### Fixed
- Corrected the 1.0.2 deadline claim: the real-time timer interrupts connect, TLS, header parsing, redirect hops, and body reads, while DNS remains resolver-bounded.
- `opencode stats` and the SQLite fallback keep the top 200 models by cost and add an `Other models` row for the remainder, so the panel's Total row reconciles with the month.
- A truncated Console CSV no longer replaces the activity-usage token split with partial sums, and reports `Model breakdown truncated`.
- The panel now shows the collector's `modelsError` beneath the model table when a breakdown is truncated or unavailable.
- Go limits are fetched before the Console month and budget, so a slow Console cannot starve them out of the shared deadline.

## [1.0.2] - 2026-12-05
### Security
- HTTP stages now run under a real-time interval timer that interrupts connect, TLS, header parsing, redirect hops, and body reads, backed by a 45 s global collector budget; DNS remains resolver-bounded. A body trickled at one byte per socket timeout can no longer outlive its stage.
- `opencode stats` runs in its own session, is capped at 8 MB and 20 s, and its whole process group is killed on timeout or overflow. A SIGTERM from the panel watchdog also cleans up that group, so npm wrappers cannot orphan Node.
- The panel watchdog counts one-second ticks instead of wall-clock time, escalates from SIGTERM to SIGKILL, and is aligned with the collector's 45 s budget.
- Model lists keep the top 200 by cost (SQL top-200 for the database, two-pass top-200 for CSV with an exact "Other models" remainder), truncation counts are truthful, and a CSV row-cap hit is reported instead of silently corrupting totals.

## [1.0.1] - 2026-12-05
### Security
- Console and Go requests, including every redirect, are restricted to the documented `https://opencode.ai` HTTPS origin so the bearer token cannot be forwarded to another host.
- An initial byte cap and panel watchdog reduced exposure, but the deadline was only checked between socket reads and a trickled response could still hold it open; superseded by 1.0.2.
- The local fallback caps `opencode stats` output, database model groups, and Console CSV groups (folding the tail into "Other models"), so a large history cannot exhaust memory or stall the panel.

## [1.0.0] - 2026-12-04
### Added
- Month-to-date Console cost, requests, and tokens in the bar and panel headline.
- Workspace monthly budget card with remaining spend, a spent/limit meter, and the reset date.
- Per-model Console table (Model, Requests, Input, Cache Read, Cache Write, Output, Cost) with a total row.
- OpenCode Go rolling (5h), weekly (7d), and monthly limit windows.
- Themed OpenCode bar mark that follows the bar's foreground and accent colors.
- Console API as the primary source, with local `opencode stats` and SQLite fallback marked as a local estimate.
- Configurable refresh interval (30–3600 seconds), plus refresh on open and on demand.
- Keyboard-driven panel: arrows scroll, `r` refreshes, `Esc` closes.

[Unreleased]: https://github.com/geidelguerra/opencode-expense/compare/v1.0.7...HEAD
[1.0.7]: https://github.com/geidelguerra/opencode-expense/releases/tag/v1.0.7
[1.0.6]: https://github.com/geidelguerra/opencode-expense/releases/tag/v1.0.6
[1.0.5]: https://github.com/geidelguerra/opencode-expense/releases/tag/v1.0.5
[1.0.4]: https://github.com/geidelguerra/opencode-expense/releases/tag/v1.0.4
[1.0.3]: https://github.com/geidelguerra/opencode-expense/releases/tag/v1.0.3
[1.0.2]: https://github.com/geidelguerra/opencode-expense/releases/tag/v1.0.2
[1.0.1]: https://github.com/geidelguerra/opencode-expense/releases/tag/v1.0.1
[1.0.0]: https://github.com/geidelguerra/opencode-expense/releases/tag/v1.0.0
