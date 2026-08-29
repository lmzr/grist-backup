#!/bin/sh
#
# install-launchagent.sh -- schedule grist-backup with launchd on macOS.
#
# Installs grist-backup-scheduled into ~/.local/bin, generates a LaunchAgent
# from the template next to this script, and loads it. Idempotent: running it
# again just replaces the schedule.
#
# Why launchd and not cron: cron silently skips an occurrence that falls while
# the Mac is asleep or off, so a weekly backup can be missed for weeks without
# a trace. launchd remembers a missed StartCalendarInterval and runs the job as
# soon as the machine is available again.

set -eu

LABEL="io.github.lmzr.grist-backup"
WRAPPER_NAME="grist-backup-scheduled"

SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
BIN_DIR="$HOME/.local/bin"
AGENT_DIR="$HOME/Library/LaunchAgents"
LOG_DIR="$HOME/Library/Logs/grist-backup"

WRAPPER="$BIN_DIR/$WRAPPER_NAME"
PLIST="$AGENT_DIR/$LABEL.plist"
TEMPLATE="$SCRIPT_DIR/$LABEL.plist.in"
DOMAIN="gui/$(id -u)"

# Defaults: Monday at 06:00. launchd counts Sunday as 0, Monday as 1.
WEEKDAY=1
HOUR=6
MINUTE=0
UNINSTALL=0

usage() {
    cat <<EOF
Usage: $0 [--weekday N] [--hour H] [--minute M]
       $0 --uninstall

  --weekday N   0=Sunday .. 6=Saturday (default: $WEEKDAY, Monday)
  --hour H      0-23 (default: $HOUR)
  --minute M    0-59 (default: $MINUTE)
  --uninstall   unload and remove the agent and the wrapper; logs are kept
EOF
}

die() { printf '%s\n' "$*" >&2; exit 1; }

require_range() {
    # require_range <value> <min> <max> <flag name>
    case "$1" in
        ''|*[!0-9]*) die "$4 must be a number, got '$1'" ;;
    esac
    if [ "$1" -lt "$2" ] || [ "$1" -gt "$3" ]; then
        die "$4 must be between $2 and $3, got '$1'"
    fi
}

while [ $# -gt 0 ]; do
    case "$1" in
        --weekday) WEEKDAY=${2:-}; shift 2 ;;
        --hour)    HOUR=${2:-};    shift 2 ;;
        --minute)  MINUTE=${2:-};  shift 2 ;;
        --uninstall) UNINSTALL=1;  shift ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; die "Unknown option: $1" ;;
    esac
done

if [ "$UNINSTALL" -eq 1 ]; then
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    rm -f "$PLIST" "$WRAPPER"
    printf 'Removed %s and %s.\n' "$PLIST" "$WRAPPER"
    printf 'Logs kept in %s.\n' "$LOG_DIR"
    exit 0
fi

require_range "$WEEKDAY" 0 6 --weekday
require_range "$HOUR" 0 23 --hour
require_range "$MINUTE" 0 59 --minute

[ -f "$TEMPLATE" ] || die "Template not found: $TEMPLATE"
[ -f "$SCRIPT_DIR/$WRAPPER_NAME" ] || die "Wrapper not found: $SCRIPT_DIR/$WRAPPER_NAME"

GRIST_BIN="${GRIST_BACKUP_BIN:-$(command -v grist-backup 2>/dev/null || true)}"
[ -n "$GRIST_BIN" ] || die "grist-backup is not in PATH. Install it first, or set GRIST_BACKUP_BIN."

# launchd starts jobs with a bare PATH. Homebrew's prefix goes in so that
# terminal-notifier is found when installed; ~/.local/bin so that grist-backup
# itself is, for the common pip/uv/pipx layouts.
BREW_PREFIX=$(brew --prefix 2>/dev/null || true)
[ -n "$BREW_PREFIX" ] || { [ -d /opt/homebrew/bin ] && BREW_PREFIX=/opt/homebrew; } || true
[ -n "$BREW_PREFIX" ] || { [ -d /usr/local/bin ] && BREW_PREFIX=/usr/local; } || true
AGENT_PATH="$BIN_DIR:/usr/bin:/bin:/usr/sbin:/sbin"
[ -z "$BREW_PREFIX" ] || AGENT_PATH="$BREW_PREFIX/bin:$AGENT_PATH"

xml_escape() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }
sed_escape() { printf '%s' "$1" | sed -e 's/[\\&|]/\\&/g'; }
subst()      { sed_escape "$(xml_escape "$1")"; }

mkdir -p "$BIN_DIR" "$AGENT_DIR" "$LOG_DIR"

# Copied rather than symlinked, so the cloned repository can be deleted
# afterwards without breaking the scheduled task.
install -m 755 "$SCRIPT_DIR/$WRAPPER_NAME" "$WRAPPER"

sed \
    -e "s|@LABEL@|$(subst "$LABEL")|g" \
    -e "s|@WRAPPER@|$(subst "$WRAPPER")|g" \
    -e "s|@LOG_DIR@|$(subst "$LOG_DIR")|g" \
    -e "s|@PATH@|$(subst "$AGENT_PATH")|g" \
    -e "s|@WEEKDAY@|$WEEKDAY|g" \
    -e "s|@HOUR@|$HOUR|g" \
    -e "s|@MINUTE@|$MINUTE|g" \
    "$TEMPLATE" >"$PLIST"

plutil -lint "$PLIST" >/dev/null || die "Generated plist is not valid: $PLIST"

launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
launchctl bootstrap "$DOMAIN" "$PLIST"

DAY=$(awk -v d="$WEEKDAY" 'BEGIN {
    split("Sunday Monday Tuesday Wednesday Thursday Friday Saturday", n, " ")
    print n[d + 1]
}')

cat <<EOF

Installed $LABEL
  runs      $DAY at $(printf '%02d:%02d' "$HOUR" "$MINUTE"), caught up on wake if missed
  wrapper   $WRAPPER
  agent     $PLIST
  logs      $LOG_DIR/grist-backup.log

Check it:
  launchctl print $DOMAIN/$LABEL
  $WRAPPER --dry-run          # full rehearsal, downloads nothing
  launchctl kickstart -k $DOMAIN/$LABEL

EOF

command -v terminal-notifier >/dev/null 2>&1 || cat <<'EOF'
Optional: brew install terminal-notifier
  Without it, notifications still appear but cannot be clicked. With it, a
  click opens the log.

  Send one notification by hand after installing it, and approve the macOS
  permission prompt. Until that is done terminal-notifier waits on the prompt
  instead of returning, and no notification is delivered:

    terminal-notifier -title 'grist-backup' -message 'Approve this prompt'

EOF

cat <<'EOF'
If your backup_dir is under ~/Documents, ~/Desktop or ~/Downloads, macOS
blocks writes from a launchd job without ever prompting. Run the kickstart
above and read the log: on a denial, grant Full Disk Access to the Python
interpreter running grist-backup in
System Settings > Privacy & Security > Full Disk Access.
EOF
