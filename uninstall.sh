#!/usr/bin/env bash
set -euo pipefail
PURGE=false
[[ ${1:-} == --purge ]] && PURGE=true
APP_DIR=${XDG_DATA_HOME:-"$HOME/.local/share"}/space-weather-monitor
rm -rf -- "$APP_DIR"
rm -f -- "$HOME/.local/bin/space-weather-monitor"
rm -f -- "$HOME/.local/bin/kp-history-sidecar"
rm -f -- "${XDG_DATA_HOME:-"$HOME/.local/share"}/applications/space-weather-monitor.desktop"
rm -f -- "${XDG_DATA_HOME:-"$HOME/.local/share"}/applications/kp-history-sidecar.desktop"
rm -f -- "${XDG_CONFIG_HOME:-"$HOME/.config"}/autostart/space-weather-monitor.desktop"
if [[ "$PURGE" == true ]]; then
  rm -rf -- "${XDG_CONFIG_HOME:-"$HOME/.config"}/space-weather-monitor"
  rm -rf -- "${XDG_STATE_HOME:-"$HOME/.local/state"}/space-weather-monitor"
fi
printf 'UNINSTALL_RESULT=PASS
'
printf 'CONFIG_RETAINED=%s
' "$([[ "$PURGE" == true ]] && echo false || echo true)"
