# grist-backup

CLI tool to back up [Grist](https://www.getgrist.com/) documents as their
native SQLite (`.grist`) files — equivalent to the **Download → Document
(with history)** action in the Grist web UI.

Written in pure Python standard library: **zero runtime dependencies**.

## Features

- Downloads the original SQLite `.grist` file (full edit history by default)
- Multiple accounts in a single config file (e.g. work + personal)
- Multiple documents per account, backed up in one command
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

1. `./grist_backup.toml` (current directory)
2. `~/.config/grist_backup/config.toml`
3. `~/.grist_backup.toml`

Or override with `--config /path/to/file.toml`.

**Example** (see `grist_backup.example.toml`):

```toml
backup_dir = "~/grist_backups"

[accounts.perso]
api_key = "your-api-key-here"
server  = "https://docs.getgrist.com"

[[accounts.perso.docs]]
id   = "abc123DEF456"
name = "personal_notes"

[[accounts.perso.docs]]
id   = "xyz789UVW012"
name = "budget"

[accounts.work]
api_key = "another-api-key"
server  = "https://grist.mycompany.com"

[[accounts.work.docs]]
id   = "mno345PQR678"
name = "team_roster"
```

Lock the file down — it contains API keys:

```bash
chmod 600 grist_backup.toml
```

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

When `--all` targets more than one account, files are organized in per-account
subdirectories to avoid collisions:
```
~/grist_backups/
├── perso/personal_notes_2026-04-16_081948.grist.xz
└── work/
    ├── team_roster_2026-04-16_081948.grist.xz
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
