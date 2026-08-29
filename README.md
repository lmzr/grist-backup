# grist-backup

CLI tool to back up [Grist](https://www.getgrist.com/) documents as their
native SQLite (`.grist`) files — equivalent to the **Download → Document
(with history)** action in the Grist web UI.

Written in pure Python standard library: **zero runtime dependencies**.

## Features

- Downloads the original SQLite `.grist` file (full edit history by default)
- Multiple accounts in a single config file (e.g. work + personal)
- Explicit doc list **or** auto-discovery via the API (optionally scoped by
  workspace name)
- Auto-discovers document name, workspace and team via the Grist API
- Configurable subdirectory layout by `account` / `team` / `workspace`
- `xz` (LZMA) compression by default — `.grist` files compress extremely well
- Streaming download + on-the-fly compression (no double disk write)
- Atomic writes via temp file + rename
- Clear exit codes for scripting / cron jobs
- All errors logged to stderr

## Installation

Requires Python 3.11+.

```bash
pip install grist-backup
```

### From source (development)

```bash
git clone https://github.com/lmzr/grist-backup.git
cd grist-backup
uv sync
uv run grist-backup --help
```

## Configuration

Create a TOML config file in one of (searched in order):

1. `./grist-backup.toml` (current directory)
2. `~/.config/grist-backup/config.toml`
3. `~/.grist-backup.toml`

Or override with `--config /path/to/file.toml`.

Generate an example config file with:

```bash
grist-backup --example-config > ~/.config/grist-backup/config.toml
```

**Example:**

```toml
backup_dir = "~/grist_backups"
subdirs = ["team"]     # optional — default: ["team"]

[accounts.perso]
api_key = "your-api-key-here"
server  = "https://docs.getgrist.com"

# Only `id` is required. Name is auto-fetched from the Grist API.
[[accounts.perso.docs]]
id = "abc123DEF456"

# Override the fetched name explicitly:
[[accounts.perso.docs]]
id   = "xyz789UVW012"
name = "budget_override"

[accounts.work]
api_key = "another-api-key"
server  = "https://grist.mycompany.com"

[[accounts.work.docs]]
id = "mno345PQR678"
```

Lock the file down — it contains API keys:

```bash
chmod 600 grist-backup.toml
```

### Self-hosted Grist instances

The tool works with self-hosted Grist (grist-core). All API endpoints used
are part of the core project. A few things to keep in mind:

**`server` must point to the root URL** — not to an org-specific path:

```toml
# Correct:
server = "https://grist.example.com"

# Wrong (will break /api/orgs discovery):
server = "https://grist.example.com/o/myorg"
```

On self-hosted multi-org instances (`GRIST_SINGLE_ORG` unset), Grist uses
URL path prefixes (`/o/orgname/`) to distinguish teams. The `/api/orgs`
endpoint lives at the root level and won't respond correctly if the server
URL already includes an org path.

On single-org instances (`GRIST_SINGLE_ORG=myorg`), the root URL is the
only option — no special handling needed.

### Metadata auto-discovery

For each document, grist-backup calls `GET /api/docs/{docId}` to retrieve its
name, workspace and team — unless the name is already set in the config
**and** `subdirs` doesn't reference `team` or `workspace` (no API call needed
in that case).

If the metadata call fails (no network, bad key, deleted doc…), the tool
falls back silently: doc name defaults to the doc id, and any missing
`team` / `workspace` subdirectory level is dropped.

### Subdirectory layout (`subdirs`)

Controls how backups are organized under `backup_dir`:

| Value | Result |
|-------|--------|
| `[]` | Flat — all files directly in `backup_dir` |
| `["team"]` *(default)* | One subdir per team |
| `["account"]` | One subdir per account config name |
| `["account", "team"]` | Nested: account → team |
| `["team", "workspace"]` | Nested: team → workspace |
| `["account", "team", "workspace"]` | Full nesting |

`team` and `workspace` come from the Grist API; `account` is the name you
defined in the config (`[accounts.<name>]`).

Two teams can legitimately share a name — every user's personal site is
called `Personal`, so one shared with you collides with your own. When
auto-discovery returns documents from two teams of the same name **within one
account**, both directories are suffixed to keep them apart:
`Personal (mysite)` / `Personal (othersite)`, falling back to the org id when
Grist reports no domain.

Three limits to know:

- Only teams contributing at least one document take part, so a name you use
  alone is never suffixed. The flip side is that a label depends on the rest
  of the run: a homonym team appearing — or losing its last document — moves
  the other team's backups to a different directory.
- Detection is **per account**. Two accounts each holding a team named
  `Personal` still write to the same `Personal/` directory under `--all`; use
  `subdirs = ["account", "team"]` to separate them.
- It applies to discovery only — the explicit `docs` list resolves each
  document on its own and structurally cannot detect a collision.

### Auto-discovery of documents

Instead of listing each doc in the config, you can let the tool fetch the
list from the Grist API. The selection is **hierarchical**: everything, or
one or more teams (in full), or specific workspaces within a team.

```toml
# Everything
[accounts.everything]
api_key  = "..."
server   = "https://docs.getgrist.com"
discover = true

# Scoped — array of entries, each qualifies a team
[accounts.scoped]
api_key  = "..."
server   = "https://mycompany.getgrist.com"
discover = [
  { team = "MyCompany" },                                        # whole team
  { team = "PartnerOrg", workspaces = ["Finance", "Product"] },  # scoped
]

# Or equivalent array-of-tables (better for many entries):
[accounts.scoped2]
api_key = "..."
server  = "https://mycompany.getgrist.com"

[[accounts.scoped2.discover]]
team = "MyCompany"

[[accounts.scoped2.discover]]
team = "PartnerOrg"
workspaces = ["Finance", "Product"]
```

If the same team is listed twice, once as "whole team" and once with
workspaces, the whole-team entry wins and the scoped ones are dropped
(logged at info level).

CLI flag `--discover` forces discovery at runtime (scope = everything),
taking precedence over any `discover` / `docs` setting:

```bash
grist-backup -a perso --discover
grist-backup --all --discover       # back up everything for every account
```

Precedence per account:

| config `discover` | config `docs` | CLI `--discover` | Used |
|-------------------|---------------|------------------|------|
| absent / `false` | non-empty | — | explicit docs |
| absent / `false` | empty | absent | **error** (exit 2) |
| `true` / list | — | — | discovery (with warning if docs also present) |
| — | — | present | discovery (scope = everything) |

Discovery enumerates teams via `GET /api/orgs`, then workspaces+docs via
`GET /api/orgs/{orgId}/workspaces`. Because those responses already contain
team and workspace names, per-doc metadata fetches are skipped during the
download phase.

Workspaces flagged `isSupportWorkspace` by the API are **always excluded**,
scope or no scope. That flag marks the read-only sample workspace Grist shares
with every account — usually named `Examples & Templates`, though its contents
vary. Those documents are not yours, you cannot delete them, and the Grist web
UI hides them too. The skip is logged at debug level, except when the
workspace was named explicitly in a `discover` scope: that run would otherwise
end on an unexplained "no docs found", so it warns instead. Documents genuinely
shared *with* you in read-only are unaffected and still backed up — filtering
those is left to a future config option.

If the discovery API call fails (network, auth…), the account is treated
as failed: exit code 2 with `-a`, or skipped with a warning under `--all`.

### Documents discovery cannot download

Being able to *see* a document is not being able to *download* it. A document
shared with you under partial access appears in the API listing, then answers
`403` on the download endpoint; one deleted between the listing and its turn in
the queue answers `404`. Neither is a backup failure — a nightly job would
otherwise report a permanent error for a document that will never be
downloadable.

So during discovery, both statuses are logged as a warning, the document is
skipped, and the run carries on:

```text
WARNING: [work] Skipping 'Org chart 2026' (id: abc123DEF456): no permission to download (HTTP 403)
INFO: Done: 4 succeeded, 0 failed, 1 skipped (no access)
```

Skipped documents are counted apart and **do not affect the exit code**: a run
whose documents were all skipped still exits 0.

The tolerance applies to discovery only. A document listed in `docs` or passed
to `-d` was asked for by name, so a `403` or a `404` on it remains a failure and
degrades the exit code as any other download error would. Any other status
(`500`, a connection error…) is a failure in both cases.

### Getting an API key

In Grist: click your profile avatar (top right) → **Profile Settings** →
**API** section → **Create**.

API keys inherit the user's permissions.

## Usage

```text
grist-backup (-a ACCOUNT | --all) [-d DOC_ID] [-o OUTPUT] [-c CONFIG]
             [--no-history] [--no-compress] [--discover] [-n]
```

Exactly one of `-a` or `--all` is required.

| Flag | Description |
|------|-------------|
| `-a, --account` | Account name in config |
| `--all` | Back up every document of every account in config |
| `-d, --doc` | Document ID or config doc name (requires `-a`, overrides config `docs` list) |
| `-o, --output` | Output file or directory (overrides `backup_dir`) |
| `-c, --config` | Config file path (overrides default search) |
| `--no-history` | Exclude edit history from the backup |
| `--no-compress` | Disable xz/lzma compression |
| `--discover` | Fetch the doc list from the API (overrides config) |
| `-n, --dry-run` | Print what would be backed up, write nothing |
| `--example-config` | Print an example config file to stdout and exit |
| `-V, --version` | Show version and exit |

**Default filename:** `{doc_name}_{YYYY-MM-DD}_{HHMMSS}.grist.xz`
(without compression: `.grist`).

The timestamp format can be customized in the config file with `timestamp_format`
([strftime syntax](https://docs.python.org/3/library/datetime.html#strftime-and-strptime-format-codes)):

```toml
timestamp_format = "%Y%m%d"   # → budget_20260420.grist.xz
```

Example tree with default `subdirs = ["team"]` and `--all` across two
accounts on different teams:
```
~/grist_backups/
├── MyCompany/
│   ├── budget_2026-04-16_081948.grist.xz
│   └── roadmap_2026-04-16_081948.grist.xz
└── Personal/
    └── notes_2026-04-16_081948.grist.xz
```

With `subdirs = ["account", "team"]`:
```
~/grist_backups/
├── perso/Personal/notes_2026-04-16_081948.grist.xz
└── work/MyCompany/
    ├── budget_2026-04-16_081948.grist.xz
    └── roadmap_2026-04-16_081948.grist.xz
```

### Examples

Back up all documents for one account:

```bash
grist-backup -a perso
```

Back up every document of every account (ideal for cron):

```bash
grist-backup --all
```

Back up one specific document by ID, saved to a custom directory:

```bash
grist-backup -a work -d mno345PQR678 -o /mnt/nas/grist_backups/
```

Back up one document by its config name (the `name` field in `[[accounts.<acct>.docs]]`):

```bash
grist-backup -a perso -d budget_override
```

Back up uncompressed with a custom filename:

```bash
grist-backup -a perso -d abc123 --no-compress -o today_budget.grist
```

Without history (smaller file, no undo):

```bash
grist-backup -a perso --no-history
```

Preview what would be backed up, without writing anything:

```bash
grist-backup --all --dry-run
```

```text
DRY RUN - no files will be written

[perso] Budget (abc123DEF456)
  -> /home/user/grist-backups/Personal/Finance/Budget_2026-04-20_081948.grist.xz

[perso] Invoices (xyz789UVW012)
  -> /home/user/grist-backups/Personal/Finance/Invoices_2026-04-20_081948.grist.xz

2 document(s) would be backed up.
```

A dry run resolves the real document list and the exact destination paths, so it
**does call the API** (discovery and metadata) — which also validates the API key.
It never creates a file or a directory. The plan goes to stdout while logs stay on
stderr, so `grist-backup --all --dry-run 2>/dev/null` prints the plan alone.

A target that already exists is flagged with `[overwrites existing file]`: a real
run would replace it silently.

### Exit codes

| Code | Meaning |
|------|---------|
| 0 | All downloads succeeded |
| 1 | Partial failure (some succeeded, some failed) |
| 2 | Total failure or config/argument error |

Documents a discovery run skipped for lack of access count in none of the
three — see [Documents discovery cannot
download](#documents-discovery-cannot-download).

## Decompressing `.grist.xz` files

**macOS** (native Archive Utility, or CLI):
```bash
unxz backup.grist.xz        # replaces file in place
# or
xz -d -k backup.grist.xz    # keeps the .xz file
```

Installing `xz` if missing: `brew install xz`.

**Linux**: `unxz` / `xz -d` (usually pre-installed).

**Windows**: [7-Zip](https://www.7-zip.org/) or PeaZip.

**Python**:
```python
import lzma, shutil
with lzma.open("backup.grist.xz") as src, open("backup.grist","wb") as dst:
    shutil.copyfileobj(src, dst)
```

The resulting `.grist` is a standard SQLite database — inspectable with
`sqlite3 backup.grist ".tables"` or any SQLite GUI.

## Automation

### macOS (launchd)

**Do not use cron on macOS.** It has no catch-up: an occurrence falling while
the Mac is asleep or powered off is silently skipped, and a weekly backup can
go missing for weeks without leaving a trace. `launchd` remembers a missed
`StartCalendarInterval` and runs the job as soon as the machine is available
again.

| At the scheduled time | cron | launchd agent |
|---|---|---|
| Mac awake | runs | runs |
| Mac asleep | **skipped** | runs on wake |
| Mac powered off | **skipped** | runs shortly after login |
| Several occurrences missed | — | one catch-up run, not a burst |

`contrib/macos/` holds everything needed:

```bash
contrib/macos/install-launchagent.sh                       # Monday 06:00
contrib/macos/install-launchagent.sh --weekday 0 --hour 3  # Sunday 03:00
contrib/macos/install-launchagent.sh --uninstall
```

It installs `grist-backup-scheduled` into `~/.local/bin`, generates a
LaunchAgent into `~/Library/LaunchAgents`, and loads it. Re-running it just
replaces the schedule.

The wrapper supplies what this CLI deliberately leaves out — a log file at
`~/Library/Logs/grist-backup/grist-backup.log`, rotated at 1 MiB; a wait for
the network, since Wi-Fi is not up yet when a Mac wakes; and a macOS
notification carrying the run's tally. With
[`terminal-notifier`](https://github.com/julienXX/terminal-notifier) installed
(`brew install terminal-notifier`) that notification is clickable and opens the
log -- still so hours later, since macOS relaunches the tool to handle the
click. Without it, a plain notification is sent instead, and the wrapper falls
back to logging alone on a machine that has neither.

Send one notification by hand after installing terminal-notifier and approve
the macOS permission prompt, once: until that is done it waits on the prompt
rather than returning, and nothing is delivered.

```bash
terminal-notifier -title 'grist-backup' -message 'Approve this prompt'
```

Arguments are passed straight through, so the whole thing can be rehearsed
without downloading anything:

```bash
~/.local/bin/grist-backup-scheduled --dry-run
```

Settings are read from the environment — `GRIST_BACKUP_BIN`,
`GRIST_BACKUP_CONFIG`, `GRIST_BACKUP_LOG_DIR`, `GRIST_BACKUP_LOG_MAX_BYTES`,
`GRIST_BACKUP_NET_PROBE` (point it at your own server if self-hosted),
`GRIST_BACKUP_NET_TIMEOUT`, `GRIST_BACKUP_LOG_VIEWER`. See the header of
`contrib/macos/grist-backup-scheduled`.

**One macOS trap worth knowing.** If `backup_dir` lives under `~/Documents`,
`~/Desktop` or `~/Downloads`, macOS denies a launchd job write access without
ever prompting — the backup fails silently while the same command works fine
from a terminal. Force a run and read the log:

```bash
launchctl kickstart -k gui/$(id -u)/io.github.lmzr.grist-backup
tail -40 ~/Library/Logs/grist-backup/grist-backup.log
```

On a denial, grant Full Disk Access to the Python interpreter running
grist-backup in System Settings → Privacy & Security → Full Disk Access.

Inspecting the agent afterwards: `launchctl print gui/$(id -u)/io.github.lmzr.grist-backup`
shows its state, last exit code and next fire date; System Settings → General →
Login Items & Extensions lists it under "Allow in the Background".

### cron (Linux and other Unix)

Example daily backup of every account at 3 AM:

```cron
0 3 * * * cd $HOME && /usr/local/bin/grist-backup --all >> /var/log/grist_backup.log 2>&1
```

The tool always logs to stderr — the redirection above captures both channels.

## Development

```bash
uv sync                            # install dev dependencies
uv run pytest --cov=grist_backup --cov-report=term-missing
uv run ruff check src/ tests/
uv run ruff format src/ tests/
```

CI runs the same commands on Python 3.11 through 3.14
(`.github/workflows/ci.yml`).

`api.py`, `config.py` and `cli.py` are fully covered, statements and branches
alike -- including `main()` end to end: argument parsing, the discovery priority
ladder, the download loop and every exit code. No test touches the network:
`urlopen` is stubbed for the whole suite, and an unstubbed call fails the test
rather than reaching out.

### Deliberate behaviours

Some behaviours are surprising but deliberate, and are pinned by ordinary
tests — notably `discover = []` and `workspaces = []`, which select **no
document at all** while reporting success.

## Building & Publishing

```bash
# Build the package (creates dist/*.tar.gz and dist/*.whl)
uvx --from build pyproject-build

# Check that the README renders correctly for PyPI
uvx twine check dist/*

# Upload to TestPyPI
uvx twine upload --repository testpypi dist/*

# Upload to PyPI (production)
uvx twine upload dist/*
```
