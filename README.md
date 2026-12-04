# OpenCode expense

A bar widget for the Omarchy shell that answers three questions at a glance:

- **What has OpenCode cost this month?** The bar shows the month-to-date spend.
  The panel shows the Console's own headline: cost, requests, tokens, and the
  time the reading was taken.
- **Where did the money go?** A table in the Console's own columns (Model,
  Requests, Input, Cache Read, Cache Write, Output, Cost), one row per model
  and provider, with a total row.
- **How much budget and Go allowance is left?** A monthly budget card with
  remaining spend, a spent/limit meter, and the reset date, followed by the
  OpenCode Go rolling (5h), weekly (7d), and monthly windows.

![OpenCode expense panel](preview.png)

## Requirements

- Omarchy 4.5 or newer (developed and tested on 4.5) with the Omarchy
  shell.
- Python 3, used by `collect.py`; it reads only the standard library.
- The OpenCode CLI and its local database are optional. They are used as a
  fallback when the Console API cannot be reached; without them the panel
  shows an error instead of a local estimate.
- An OpenCode API key, tried from `OPENCODE_API_KEY` / `OPENCODE_GO_API_KEY`,
  the active `credential` row in the database, then
  `~/.local/share/opencode/auth.json`.

## Data sources

The Console API is the primary source, because its numbers match the Console
page. The local CLI and database are a fallback for when it cannot be reached.

1. `GET https://opencode.ai/console/api/activity/usage?view=personal` supplies
   the month headline (cost, requests, tokens, as-of).
2. `GET https://opencode.ai/console/api/v2/usage/export?range=90d` supplies
   the per-model CSV, filtered to the current UTC month. It carries no
   variant, so console rows show the provider only.
3. `GET https://opencode.ai/console/api/activity/budgets` supplies the
   workspace budget card; the older `policies/current-budgets` list is the
   fallback when it has a reset time.
4. When the Console month request fails, the collector falls back to
   `opencode stats --json --days N` (N = today's day of month), then to the
   SQLite database read read-only: `session_v2`, then `session`. Those
   readings are marked **Local estimate** in the panel and keep the per-model
   variant in the table.
5. Go limits come from `https://opencode.ai/inference/go/v1/usage`.

The key is tried from `OPENCODE_API_KEY` / `OPENCODE_GO_API_KEY`, the active
`credential` row in the database, then `~/.local/share/opencode/auth.json`.
It is never printed, logged, or stored by the plugin.

The collector prints one JSON object and always exits 0, so a failed refresh
leaves the last good reading on screen. Nothing outside this folder is
modified.

## Settings

- `refreshIntervalSec` — seconds between refreshes (30–3600, default 120). The
  panel also refreshes when it opens, and right-click or `r` refreshes on
  demand.

## Install

```sh
omarchy plugin add https://github.com/geidelguerra/opencode-expense --enable
```

Or from this checkout:

```sh
omarchy shell rescanPlugins
omarchy plugin enable io.github.geidelguerra.opencode-expense --section right --after omarchy.agents
```

## Disable and remove

```sh
omarchy plugin disable io.github.geidelguerra.opencode-expense
omarchy plugin remove io.github.geidelguerra.opencode-expense
```

## Versioning

The plugin follows [Semantic Versioning](https://semver.org/). The version in
`manifest.json` (`version`) is the single source of truth.

1. Bump `version` in `manifest.json`.
2. Add a matching entry to `CHANGELOG.md`.
3. Run `make check` (plugin validation and `qmllint`).
4. Run `make release` to create the annotated `vX.Y.Z` tag.

Pushing commits and tags is manual; the Makefile never talks to a remote.

## Publishing to the Omarchy marketplace

- One plugin per public GitHub repository, with `manifest.json`, `README.md`,
  and `LICENSE` at the repository root; `preview.png` is optional but
  recommended.
- The plugin ID is namespaced as `io.github.geidelguerra.opencode-expense`,
  matching the repository owner and name.
- The checkout must contain no symlinks; everything the plugin needs lives
  inside the plugin folder.
- Passing Omarchy's static checks (`omarchy plugin validate .` and
  `qmllint -I /usr/share/omarchy/shell *.qml`) is required before publishing.

## License

MIT — see [LICENSE](LICENSE).
