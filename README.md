# grist-backup

CLI tool to back up [Grist](https://www.getgrist.com/) documents as their
native SQLite (`.grist`) files — equivalent to the **Download → Document
(with history)** action in the Grist web UI.

Written in pure Python standard library: **zero runtime dependencies**.

## Features

- Downloads the original SQLite `.grist` file (full edit history by default)
- Multiple accounts in a single config file (e.g. work + personal)
- Multiple documents per account, backed up in one command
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
git clone <this-repo> grist-backup
cd grist-backup
uv sync
```

Then invoke via:

```bash
uv run grist-backup --help
```

Or install as a tool for the whole user:

```bash
uv tool install .
grist-backup --help
```

## Configuration

Create a TOML config file in one of (searched in order):

1. `./grist-backup.toml` (current directory)
2. `~/.config/grist-backup/config.toml`
3. `~/.grist-backup.toml`

Or override with `--config /path/to/file.toml`.

**Example** (see `grist-backup.example.toml`):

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

### Getting an API key

In Grist: click your profile avatar (top right) → **Profile Settings** →
**API** section → **Create**.

API keys inherit the user's permissions.

## Usage

```text
grist-backup (-a ACCOUNT | --all) [-d DOC_ID] [-o OUTPUT] [-c CONFIG]
             [--no-history] [--no-compress]
```

Exactly one of `-a` or `--all` is required.

| Flag | Description |
|------|-------------|
| `-a, --account` | Account name in config |
| `--all` | Back up every document of every account in config |
| `-d, --doc` | Single document ID (requires `-a`, overrides config `docs` list) |
| `-o, --output` | Output file or directory (overrides `backup_dir`) |
| `-c, --config` | Config file path (overrides default search) |
| `--no-history` | Exclude edit history from the backup |
| `--no-compress` | Disable xz/lzma compression |
| `-V, --version` | Show version and exit |

**Default filename:** `{doc_name}_{YYYY-MM-DD}_{HHMMSS}.grist.xz`
(without compression: `.grist`).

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

Back up one specific document, saved to a custom directory:

```bash
grist-backup -a work -d mno345PQR678 -o /mnt/nas/grist_backups/
```

Back up uncompressed with a custom filename:

```bash
grist-backup -a perso -d abc123 --no-compress -o today_budget.grist
```

Without history (smaller file, no undo):

```bash
grist-backup -a perso --no-history
```

### Exit codes

| Code | Meaning |
|------|---------|
| 0 | All downloads succeeded |
| 1 | Partial failure (some succeeded, some failed) |
| 2 | Total failure or config/argument error |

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

## Automation (cron)

Example daily backup of every account at 3 AM:

```cron
0 3 * * * cd $HOME && /usr/local/bin/grist-backup --all >> /var/log/grist_backup.log 2>&1
```

The tool always logs to stderr — the redirection above captures both channels.

## Development

```bash
uv run ruff check src/
uv run ruff format src/
```
