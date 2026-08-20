#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
APP_DIR=${XDG_DATA_HOME:-"$HOME/.local/share"}/space-weather-monitor
BIN_DIR="$HOME/.local/bin"
APPLICATIONS_DIR=${XDG_DATA_HOME:-"$HOME/.local/share"}/applications
AUTOSTART_DIR=${XDG_CONFIG_HOME:-"$HOME/.config"}/autostart
ENABLE_AUTOSTART=false

for arg in "$@"; do
  case "$arg" in
    --enable-autostart) ENABLE_AUTOSTART=true ;;
    --help)
      printf 'Usage: %s [--enable-autostart]
' "$0"
      exit 0
      ;;
    *) printf 'Unknown option: %s
' "$arg" >&2; exit 2 ;;
  esac
done

if pgrep -f '/usr/bin/python3 -m [s]pace_weather_monitor' >/dev/null 2>&1; then
  printf 'INSTALL_RESULT=FAIL_RUNNING_INSTANCE
' >&2
  printf 'Close Space Weather Monitor before upgrading. Verify with:
' >&2
  printf "  pgrep -af 'space-weather-monitor|space_weather_monitor'
" >&2
  exit 4
fi

missing=()
python3 - <<'PYGTK' >/dev/null 2>&1 || missing+=(python3-gi gir1.2-gtk-3.0)
import gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk
PYGTK
command -v notify-send >/dev/null 2>&1 || missing+=(libnotify-bin)
command -v spd-say >/dev/null 2>&1 || missing+=(speech-dispatcher)

if ((${#missing[@]})); then
  printf 'Missing recommended Debian packages: %s
' "${missing[*]}" >&2
  printf 'Install them with:
  sudo apt install python3-gi gir1.2-gtk-3.0 libnotify-bin speech-dispatcher
' >&2
  exit 3
fi

"$ROOT/run-tests.sh"
python3 -m compileall -q "$ROOT/space_weather_monitor"

mkdir -p "$BIN_DIR" "$APPLICATIONS_DIR" "$AUTOSTART_DIR"
if [[ -e "$APP_DIR" ]]; then
  backup="${APP_DIR}.backup.$(date +%Y%m%dT%H%M%S)"
  mv -- "$APP_DIR" "$backup"
  printf 'Previous installation backed up: %s
' "$backup"
fi
mkdir -p "$APP_DIR"
cp -a -- "$ROOT/space_weather_monitor" "$APP_DIR/"
cp -- "$ROOT/README.md" "$ROOT/BEHAVIOR_CONTRACT.md" "$ROOT/CHANGELOG.md" "$APP_DIR/"

cat > "$BIN_DIR/space-weather-monitor" <<EOF
#!/usr/bin/env bash
set -euo pipefail
export PYTHONPATH="$APP_DIR"
exec /usr/bin/python3 -m space_weather_monitor "\$@"
EOF
chmod 0755 "$BIN_DIR/space-weather-monitor"

cat > "$BIN_DIR/kp-history-sidecar" <<EOF
#!/usr/bin/env bash
set -euo pipefail
export PYTHONPATH="$APP_DIR"
exec /usr/bin/python3 -m space_weather_monitor.history_sidecar "\$@"
EOF
chmod 0755 "$BIN_DIR/kp-history-sidecar"

cat > "$APPLICATIONS_DIR/space-weather-monitor.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Space Weather Monitor
Comment=Monitor NOAA planetary Kp and geomagnetic alerts
Exec=$BIN_DIR/space-weather-monitor
Icon=weather-severe-alert
Terminal=false
Categories=Utility;Science;
StartupNotify=true
EOF

cat > "$APPLICATIONS_DIR/kp-history-sidecar.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Kp History Viewer
Comment=View persisted Kp history and factual visualization
Exec=$BIN_DIR/kp-history-sidecar
Icon=weather-severe-alert
Terminal=false
Categories=Utility;Science;
StartupNotify=true
EOF

if [[ "$ENABLE_AUTOSTART" == true ]]; then
  cat > "$AUTOSTART_DIR/space-weather-monitor.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Space Weather Monitor
Comment=Monitor NOAA planetary Kp and geomagnetic alerts
Exec=$BIN_DIR/space-weather-monitor
Icon=weather-severe-alert
Terminal=false
X-GNOME-Autostart-enabled=true
Hidden=false
EOF
  printf 'Autostart enabled: %s
' "$AUTOSTART_DIR/space-weather-monitor.desktop"
fi

printf 'INSTALL_RESULT=PASS
'
printf 'APPLICATION=%s
' "$APP_DIR"
printf 'LAUNCHER=%s
' "$BIN_DIR/space-weather-monitor"
printf 'HISTORY_LAUNCHER=%s
' "$BIN_DIR/kp-history-sidecar"
printf 'DESKTOP_ENTRY=%s
' "$APPLICATIONS_DIR/space-weather-monitor.desktop"
printf 'HISTORY_DESKTOP_ENTRY=%s
' "$APPLICATIONS_DIR/kp-history-sidecar.desktop"
printf 'RUN=space-weather-monitor
'
printf 'HISTORY_RUN=kp-history-sidecar
'
