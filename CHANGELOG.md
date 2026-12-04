# Changelog

All notable changes to this plugin are documented here.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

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

[Unreleased]: https://github.com/geidelguerra/opencode-expense/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/geidelguerra/opencode-expense/releases/tag/v1.0.0
