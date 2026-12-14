# Shared by the scripts in this folder. Reads your private settings file.
# Settings file: $DBO_ENV, or ~/.dbo.env by default. It holds your API key,
# so keep it private (chmod 600) and never put it in the repo.
set -u
# cron starts jobs with a bare PATH; add the usual places, Termux included
PATH="/data/data/com.termux/files/usr/bin:/usr/local/bin:/usr/bin:/bin:$PATH"
DBO_ENV="${DBO_ENV:-$HOME/.dbo.env}"
if [ ! -f "$DBO_ENV" ]; then
  echo "Settings file $DBO_ENV not found. See docs/setup-termux.md or docs/setup-linux-vm.md." >&2
  exit 2
fi
set -a
. "$DBO_ENV"
set +a
DBO_HOME="$(cd "$(dirname "$0")/.." && pwd)"
export DBO_DATA_DIR="${DBO_DATA_DIR:-$HOME/dbo-data}"
mkdir -p "$DBO_DATA_DIR/logs" "$DBO_DATA_DIR/state"
cd "$DBO_HOME"
PY="${DBO_PYTHON:-python3}"
command -v "$PY" >/dev/null 2>&1 || PY=python
