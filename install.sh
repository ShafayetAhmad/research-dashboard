#!/usr/bin/env bash
# Installer for the personal dashboard. One step at a time, in this order for a new machine:
#
#   ./install.sh check            read-only: dependencies, hardware.conf, devices (no sudo needed)
#   sudo ./install.sh users       create the service users kiosk, dashctl, dashboard (no sudo rights, no passwords)
#   sudo ./install.sh app         backend, frontend, configs (only if missing), backend + backup units, dashboardctl
#   sudo ./install.sh display     udev rule, display helper and its units; starts the helper
#   sudo ./install.sh kiosk       kiosk session (labwc + browser) on its own VT, kiosk unit, memory cap
#   sudo ./install.sh start       start the backend and check its health
#   sudo ./install.sh enable      start backend, display helper, kiosk and nightly backup at boot
#
# Other steps:
#   ./install.sh status           read-only overview
#   sudo ./install.sh config      copy config/*.toml over /etc/dashboard (old files are backed up first)
#   sudo ./install.sh google      copy secrets/google_client.json and google_token.json for the backend
#   sudo ./install.sh ntfy        create a private ntfy topic for "Send to my devices" and print it once
#   sudo ./install.sh power       optional: short power-key press ignored, long press powers off (systemd >= 255)
#   sudo ./install.sh stop        stop the backend
#   sudo ./install.sh disable     undo enable
#   sudo ./install.sh remove      remove everything installed; keeps /var/lib/dashboard, /etc/dashboard and the users
#   sudo ./install.sh remove-users   delete the three service users
#
# Any system file that already exists is copied to backups/<date>/ in this folder first.
# Nothing here reboots the machine, restarts the display manager, or changes networking or other services.
set -eu

HERE="$(cd "$(dirname "$0")" && pwd)"
DEPLOY="$HERE/deploy"
OPT=/opt/personal-dashboard
ETC=/etc/dashboard
HW="$ETC/hardware.conf"
STATE=/var/lib/dashboard
UNITS=/etc/systemd/system
RULE=/etc/udev/rules.d/70-dashboard-display.rules
PORT=8750
SOCK=/run/dashboard/display.sock
ME="${SUDO_USER:-$(id -un)}"
BK="$HERE/backups/$(date +%F)"
PY_MODULES="fastapi uvicorn httpx feedparser pydantic"

run() { echo "+ $*"; "$@"; }
need_root() { [ "$(id -u)" -eq 0 ] || { echo "Run this with sudo."; exit 1; }; }
die() { echo "$*"; exit 1; }
backup() {   # backup <path>: copy a file or directory into backups/<date>/ keeping its path
  local f="$1"
  [ -e "$f" ] || return 0
  mkdir -p "$BK$(dirname "$f")"
  cp -a "$f" "$BK$(dirname "$f")/"
  chown -R "$ME":"$ME" "$BK" 2>/dev/null || true
  echo "  backed up $f -> $BK$(dirname "$f")/"
}
listening() { ss -ltn 2>/dev/null | awk -v p=":$PORT" '$4 ~ p"$" {f=1} END{exit !f}'; }
health() { curl -fsS --max-time 3 "http://127.0.0.1:$PORT/api/health" 2>/dev/null; }
hwfile() { if [ -r "$HW" ]; then echo "$HW"; else echo "$DEPLOY/hardware.conf.example"; fi; }
hw() { python3 -I "$DEPLOY/render.py" check "$(hwfile)" | sed -n "s/^$1=//p"; }
render() {   # render <template> <destination> <mode>: fill a template from hardware.conf and install it as root
  local tmp; tmp="$(mktemp)"
  python3 -I "$DEPLOY/render.py" render "$HW" "$1" "$tmp" || { rm -f "$tmp"; die "Stop: fix $HW first."; }
  backup "$2"
  run install -o root -g root -m "$3" "$tmp" "$2"
  rm -f "$tmp"
}
touch_node() {   # /sys/class/input/eventN of the touchscreen, found by name (the number changes between boots)
  local name d; name="$(hw TOUCH_DEVICE)"
  [ -n "$name" ] || return 1
  for d in /sys/class/input/event*; do
    [ "$(cat "$d/device/name" 2>/dev/null)" = "$name" ] && { echo "$d"; return 0; }
  done
  return 1
}
units_list() { echo dashboard-backend.service dashboard-display.socket dashboard-display.service dashboard-kiosk.service dashboard-backup.timer; }

case "${1:-}" in

check)
  ok=1
  echo "-- commands:"
  for c in python3 curl ss systemctl udevadm setfacl getfacl chvt fgconsole labwc wlr-randr flock systemd-run; do
    if command -v "$c" >/dev/null; then printf '   %-12s ok\n' "$c"; else printf '   %-12s MISSING\n' "$c"; ok=0; fi
  done
  echo "-- python modules:"
  for m in $PY_MODULES; do
    if python3 -s -c "import $m" 2>/dev/null; then printf '   %-12s ok\n' "$m"; else printf '   %-12s MISSING\n' "$m"; ok=0; fi
  done
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "   python 3.11 or newer is required (tomllib)"; ok=0; }
  echo "-- hardware settings from $(hwfile):"
  if vals="$(python3 -I "$DEPLOY/render.py" check "$(hwfile)")"; then
    echo "$vals" | sed 's/^/   /'
    bl="$(hw BACKLIGHT)"; br="$(hw BROWSER)"
    if [ -d "/sys/class/backlight/$bl" ]; then echo "   backlight $bl: found"
    else echo "   backlight $bl: NOT FOUND (choose from: $(ls /sys/class/backlight 2>/dev/null | paste -sd' '))"; ok=0; fi
    if [ -z "$(hw TOUCH_DEVICE)" ]; then echo "   touchscreen: not set (Screen off stays disabled)"
    elif touch_node >/dev/null; then echo "   touchscreen: found"
    else echo "   touchscreen: NOT FOUND (see TOUCH_DEVICE in hardware.conf)"; ok=0; fi
    command -v "$br" >/dev/null && echo "   browser $br: found" || { echo "   browser $br: NOT FOUND"; ok=0; }
  else
    ok=0
  fi
  [ "$ok" = 1 ] && echo "All checks passed." || { echo "Some checks failed (see above)."; exit 1; }
  ;;

status)
  echo "-- units:"
  for u in $(units_list); do
    printf '   %-30s %-10s %s\n' "$u" "$(systemctl is-active "$u" 2>&1 | head -1)" "$(systemctl is-enabled "$u" 2>&1 | head -1)"
  done
  echo "-- port $PORT: $(listening && echo listening || echo 'nothing listening')"
  echo "-- health: $(health || echo 'no answer')"
  echo "-- installed:"; ls -ld $OPT/backend $OPT/frontend $OPT/display $OPT/kiosk $OPT/VERSION $ETC $STATE 2>&1 | sed 's/^/   /'
  [ -r $OPT/VERSION ] && sed 's/^/   /' $OPT/VERSION
  [ -S $SOCK ] && echo "-- display socket: present" || echo "-- display socket: absent"
  ;;

users)
  need_root
  for f in /etc/passwd /etc/group /etc/subuid /etc/subgid; do backup "$f"; done
  getent passwd kiosk >/dev/null || run useradd --create-home --home-dir /home/kiosk --shell /bin/bash \
      --comment "Dashboard kiosk session" kiosk
  chmod 700 /home/kiosk
  getent passwd dashctl >/dev/null || run useradd --system --no-create-home --home-dir /nonexistent \
      --shell /usr/sbin/nologin --comment "Dashboard display helper" dashctl
  getent passwd dashboard >/dev/null || run useradd --system --no-create-home --home-dir $STATE \
      --shell /usr/sbin/nologin --comment "Dashboard backend" dashboard
  echo; echo "Users now:"; getent passwd kiosk dashctl dashboard | cut -d: -f1,3,6,7
  echo "Groups (none should be sudo/wheel/adm):"; for u in kiosk dashctl dashboard; do id "$u"; done
  echo "Passwords are locked: none of these accounts can log in with a password."
  ;;

app)
  need_root
  getent passwd dashboard >/dev/null || die "User dashboard is missing. Run: sudo ./install.sh users"
  for m in $PY_MODULES; do python3 -s -c "import $m" 2>/dev/null || die "Python module $m is missing. Stop."; done
  [ -f "$HERE/backend/dashboard/__main__.py" ] && [ -f "$HERE/frontend/index.html" ] || die "Source tree incomplete. Stop."
  for p in $OPT/backend $OPT/frontend $OPT/bin $OPT/VERSION $UNITS/dashboard-backend.service \
           $UNITS/dashboard-backup.service $UNITS/dashboard-backup.timer /usr/local/bin/dashboardctl; do backup "$p"; done
  run install -d -o root -g root -m 0755 $OPT $ETC $OPT/bin
  for d in backend frontend; do
    run rm -rf "${OPT:?}/$d"
    run cp -r --no-preserve=mode,ownership "$HERE/$d" "$OPT/$d"
  done
  find $OPT/backend $OPT/frontend -name __pycache__ -prune -exec rm -rf {} +
  run chown -R root:root $OPT/backend $OPT/frontend
  find $OPT/backend $OPT/frontend -type d -exec chmod 0755 {} +
  find $OPT/backend $OPT/frontend -type f -exec chmod 0644 {} +
  for f in dashboard.toml sources.toml topics.toml; do
    if [ -e "$ETC/$f" ]; then echo "  $ETC/$f exists: kept (use 'sudo ./install.sh config' to replace it)."
    else run install -o root -g root -m 0644 "$HERE/config/$f" "$ETC/$f"; fi
  done
  if [ -e "$HW" ]; then echo "  $HW exists: kept."
  else run install -o root -g root -m 0644 "$DEPLOY/hardware.conf.example" "$HW"; echo "  Edit $HW for your screen before 'display' and 'kiosk'."; fi
  run install -o root -g root -m 0755 "$HERE/scripts/backup-db.py" $OPT/bin/backup-db.py
  run install -o root -g root -m 0755 "$DEPLOY/svc/kiosk-to-front" $OPT/bin/kiosk-to-front
  run install -o root -g root -m 0644 "$DEPLOY/svc/dashboard-backend.service" "$DEPLOY/svc/dashboard-backup.service" \
      "$DEPLOY/svc/dashboard-backup.timer" $UNITS/
  run install -o root -g root -m 0755 "$HERE/scripts/dashboardctl" /usr/local/bin/dashboardctl
  # Read-only git calls as root: safe.directory because the repo belongs to you; --no-optional-locks so git writes nothing.
  G="git -c safe.directory=$HERE -C $HERE --no-optional-locks"
  commit="$($G rev-parse --short HEAD 2>/dev/null || true)"; [ -n "$commit" ] || commit=unknown
  if [ -n "$($G status --porcelain 2>/dev/null)" ]; then dirty=yes; else dirty=no; fi
  [ "$commit" != unknown ] || dirty=unknown
  printf 'commit=%s\ndirty=%s\ninstalled=%s\nsource=%s\n' "$commit" "$dirty" "$(date '+%F %T')" "$HERE" > $OPT/VERSION
  chmod 0644 $OPT/VERSION
  run systemctl daemon-reload
  echo; cat $OPT/VERSION
  echo "Installed. Nothing started. Next: sudo ./install.sh start   (after a code update: sudo ./install.sh app && dashboardctl restart)"
  ;;

config)
  need_root
  run install -d -o root -g root -m 0755 $ETC
  for f in dashboard.toml sources.toml topics.toml; do
    backup "$ETC/$f"
    run install -o root -g root -m 0644 "$HERE/config/$f" "$ETC/$f"
  done
  echo "Replaced. Apply with: dashboardctl restart"
  ;;

display)
  need_root
  [ -r "$HW" ] || die "$HW is missing. Run 'sudo ./install.sh app' first, then edit it."
  for c in chgrp chmod setfacl; do [ -x "/usr/bin/$c" ] || die "/usr/bin/$c missing: the udev rule uses these paths. Stop."; done
  getent passwd dashctl >/dev/null || die "User dashctl is missing. Run: sudo ./install.sh users"
  BL="/sys/class/backlight/$(hw BACKLIGHT)"
  [ -d "$BL" ] || die "$BL not found. Set BACKLIGHT in $HW (choose from: $(ls /sys/class/backlight 2>/dev/null | paste -sd' ')). Stop."
  node=""
  if [ -n "$(hw TOUCH_DEVICE)" ]; then
    node="$(touch_node)" || die "Touchscreen '$(hw TOUCH_DEVICE)' not found. Check TOUCH_DEVICE in $HW. Stop."
  else
    echo "  No TOUCH_DEVICE set: brightness works, Screen off stays disabled (nothing could wake the panel)."
  fi
  render "$DEPLOY/display/70-dashboard-display.rules" "$RULE" 0644
  run udevadm control --reload
  # Re-run the rules for exactly the backlight and the touchscreen. Nothing else is triggered.
  run udevadm trigger --action=change "$BL"
  [ -n "$node" ] && run udevadm trigger --action=change "$node"
  run udevadm settle --timeout=5
  if [ -n "$node" ]; then
    getfacl -p "/dev/input/${node##*/}" 2>/dev/null | grep -q '^user:dashctl:r--' \
      || die "FAILED: the touch node has no 'user:dashctl:r--' entry, so the helper could not read it."
  fi
  for f in $OPT/display/helper.py $UNITS/dashboard-display.service $UNITS/dashboard-display.socket; do backup "$f"; done
  run install -d -o root -g root -m 0755 $OPT $OPT/display
  run install -o root -g root -m 0755 "$HERE/display/helper.py" $OPT/display/helper.py
  run install -o root -g root -m 0644 "$DEPLOY/display/dashboard-display.socket" $UNITS/
  render "$DEPLOY/display/dashboard-display.service" $UNITS/dashboard-display.service 0644
  run systemctl daemon-reload
  run systemctl restart dashboard-display.socket dashboard-display.service
  sleep 1
  systemctl --no-pager --lines=8 status dashboard-display.service || true
  echo "Display helper running (not enabled at boot yet)."
  echo "If the panel is ever dark: touch it, or 'sudo systemctl stop dashboard-display.service', or 'echo 0 | sudo tee $BL/bl_power'."
  ;;

kiosk)
  need_root
  [ -r "$HW" ] || die "$HW is missing. Run 'sudo ./install.sh app' first, then edit it."
  getent passwd kiosk >/dev/null || die "User kiosk is missing. Run: sudo ./install.sh users"
  for c in labwc wlr-randr chvt fgconsole "$(hw BROWSER)"; do command -v "$c" >/dev/null || die "$c is not installed. Stop."; done
  vt="$(hw KIOSK_VT)"; kuid="$(id -u kiosk)"
  GETTY="$UNITS/getty@tty$vt.service.d/autologin.conf"
  SLICE="$UNITS/user-$kuid.slice.d/50-dashboard-kiosk.conf"
  for f in $OPT/kiosk /home/kiosk/.bash_profile $UNITS/dashboard-kiosk.service "$GETTY" "$SLICE"; do backup "$f"; done
  run install -d -o root -g root -m 0755 $OPT $OPT/bin $OPT/kiosk $OPT/kiosk/labwc "$(dirname "$GETTY")" "$(dirname "$SLICE")"
  render "$DEPLOY/kiosk/labwc/rc.xml" $OPT/kiosk/labwc/rc.xml 0644
  render "$DEPLOY/kiosk/labwc/environment" $OPT/kiosk/labwc/environment 0644
  run install -o root -g root -m 0755 "$DEPLOY/kiosk/labwc/autostart" $OPT/kiosk/labwc/autostart
  run install -o root -g root -m 0755 "$DEPLOY/kiosk/kiosk-run" "$DEPLOY/kiosk/start-session" $OPT/kiosk/
  tmp="$(mktemp)"; python3 -I "$DEPLOY/render.py" render "$HW" "$DEPLOY/kiosk/bash_profile" "$tmp"
  run install -o kiosk -g kiosk -m 0644 "$tmp" /home/kiosk/.bash_profile; rm -f "$tmp"
  run install -o root -g root -m 0644 "$DEPLOY/kiosk/systemd/getty-autologin.conf" "$GETTY"
  render "$DEPLOY/svc/dashboard-kiosk.service" $UNITS/dashboard-kiosk.service 0644
  render "$DEPLOY/svc/kiosk-slice.conf" "$SLICE" 0644
  run install -o root -g root -m 0755 "$DEPLOY/svc/kiosk-to-front" $OPT/bin/kiosk-to-front
  run systemctl daemon-reload
  echo "-- kiosk slice limits: $(systemctl show "user-$kuid.slice" -p MemoryHigh -p MemoryMax | paste -sd' ')"
  echo
  echo "Installed, not enabled. Try it now: sudo systemctl start dashboard-kiosk.service  (the screen switches to VT $vt)."
  echo "Back to the desktop: Ctrl+Alt+F1 or F2. End the kiosk session: dashboardctl kiosk stop"
  echo "Check the touch mapping on the screen: http://127.0.0.1:$PORT/touchtest.html"
  ;;

start)
  need_root
  listening && ! systemctl is-active --quiet dashboard-backend.service && die "Port $PORT is in use by something else (a dev backend?). Stop it first."
  [ -d $OPT/backend ] && [ -e $UNITS/dashboard-backend.service ] || die "Run 'sudo ./install.sh app' first."
  run systemctl start dashboard-backend.service
  for i in $(seq 1 20); do health >/dev/null && break; sleep 1; done
  echo "-- health:"; health || die "NO ANSWER. See: sudo journalctl -u dashboard-backend -n 40 --no-pager"
  echo; echo "-- display helper, as the backend sees it:"; curl -s --max-time 4 "http://127.0.0.1:$PORT/api/display"; echo
  echo "Open http://127.0.0.1:$PORT/ in a browser on this machine."
  ;;

stop)
  need_root
  run systemctl stop dashboard-backend.service
  ;;

enable)
  need_root
  systemctl is-active --quiet dashboard-backend.service && health >/dev/null || die "The backend is not running and healthy. Not enabling anything."
  list="dashboard-backend.service dashboard-backup.timer"
  [ -e $UNITS/dashboard-display.service ] && list="$list dashboard-display.socket dashboard-display.service"
  [ -e $UNITS/dashboard-kiosk.service ] && list="$list dashboard-kiosk.service"
  run systemctl enable $list
  run systemctl start dashboard-backup.timer
  echo "Enabled at boot: $list"
  ;;

disable)
  need_root
  run systemctl disable $(units_list) 2>/dev/null || true
  run systemctl stop dashboard-backup.timer || true
  ;;

google)
  need_root
  SRC="$HERE/secrets"; FILES="google_client.json google_token.json"
  getent passwd dashboard >/dev/null || die "User dashboard is missing. Stop."
  run install -d -o dashboard -g dashboard -m 0750 $STATE
  for f in $FILES; do
    p="$SRC/$f"
    [ -f "$p" ] && [ ! -L "$p" ] || die "$p is missing or is a link. See README (Google modules). Stop."
    [ "$(stat -c %U "$p")" = "$ME" ] || die "$p is not owned by $ME. Stop."
    case "$(stat -c %a "$p")" in 600|400) ;; *) die "$p must be mode 600 (chmod 600 $p). Stop.";; esac
  done
  # Shape check without printing anything from the files.
  python3 -I - "$SRC/google_client.json" "$SRC/google_token.json" <<'PY' || die "Stop."
import json, sys
c, t = (json.load(open(p)) for p in sys.argv[1:3])
ci = c.get("installed") if isinstance(c, dict) else None
if not (isinstance(ci, dict) and ci.get("client_id") and ci.get("client_secret")):
    sys.exit('google_client.json: no "installed" client_id/client_secret (the OAuth client must be type Desktop app)')
if not (isinstance(t, dict) and t.get("refresh_token")):
    sys.exit("google_token.json: no refresh_token (run scripts/google-auth.py)")
PY
  for f in $FILES; do
    backup "$STATE/$f"
    run install -o dashboard -g dashboard -m 0600 "$SRC/$f" "$STATE/.$f.new"
    run mv -f "$STATE/.$f.new" "$STATE/$f"     # same directory: atomic swap, the backend never sees half a file
  done
  chmod -R go-rwx "$BK" 2>/dev/null || true
  echo "Installed. Contents were not printed."
  echo "Next: add calendar, gmail, gtasks to [modules] in $ETC/dashboard.toml, then: dashboardctl restart"
  ;;

ntfy)
  need_root
  SRC="$HERE/secrets/ntfy_topic"
  getent passwd dashboard >/dev/null || die "User dashboard is missing. Stop."
  install -d -o "$ME" -g "$ME" -m 0700 "$HERE/secrets"
  [ -s "$SRC" ] || python3 -I -c 'import secrets; print("dash-" + secrets.token_urlsafe(24).replace("=",""))' > "$SRC"
  chown "$ME": "$SRC"; chmod 600 "$SRC"
  run install -d -o dashboard -g dashboard -m 0750 $STATE
  backup "$STATE/ntfy_topic"; chmod -R go-rwx "$BK" 2>/dev/null || true
  install -m 600 -o dashboard -g dashboard "$SRC" "$STATE/ntfy_topic"
  echo "Done. Your topic is: $(cat "$SRC")"
  echo "The topic name works like a password. Subscribe to exactly that name in the ntfy app; do not share it."
  ;;

power)
  need_root
  systemctl --version | head -1 | awk '{ if ($2 < 255) { print "systemd " $2 " is too old for HandlePowerKeyLongPress. Stop."; exit 1 } }'
  F=/etc/systemd/logind.conf.d/50-dashboard-power.conf
  backup "$F"
  run install -d -o root -g root -m 0755 /etc/systemd/logind.conf.d
  run install -o root -g root -m 0644 "$DEPLOY/svc/50-dashboard-power.conf" "$F"
  # Re-read the config. This does NOT restart logind and does not end any session.
  run systemctl kill -s HUP --kill-whom=main systemd-logind.service
  echo "Done. Undo: sudo rm $F && sudo systemctl kill -s HUP --kill-whom=main systemd-logind.service"
  ;;

remove)
  need_root
  systemctl disable $(units_list) 2>/dev/null || true
  systemctl stop dashboard-backup.timer dashboard-backup.service dashboard-backend.service dashboard-kiosk.service 2>/dev/null || true
  loginctl terminate-user kiosk 2>/dev/null || true
  systemctl stop dashboard-display.service dashboard-display.socket 2>/dev/null || true
  bl="$(hw BACKLIGHT 2>/dev/null)"; BL="/sys/class/backlight/${bl:-none}"
  [ -e "$BL/bl_power" ] && echo 0 > "$BL/bl_power"
  vt="$(hw KIOSK_VT 2>/dev/null)"; vt="${vt:-3}"; kuid="$(id -u kiosk 2>/dev/null || echo none)"
  if n="$(touch_node 2>/dev/null)"; then setfacl -x u:dashctl "/dev/input/${n##*/}" 2>/dev/null || true; fi
  [ -d "$BL" ] && for f in brightness bl_power; do chgrp root "$BL/$f" 2>/dev/null || true; chmod g-w "$BL/$f" 2>/dev/null || true; done
  rm -f -v $UNITS/dashboard-backend.service $UNITS/dashboard-kiosk.service $UNITS/dashboard-backup.service \
           $UNITS/dashboard-backup.timer $UNITS/dashboard-display.service $UNITS/dashboard-display.socket \
           "$UNITS/getty@tty$vt.service.d/autologin.conf" "$UNITS/user-$kuid.slice.d/50-dashboard-kiosk.conf" \
           /etc/systemd/logind.conf.d/50-dashboard-power.conf /usr/local/bin/dashboardctl "$RULE" /dev/input/dash-touch \
           /home/kiosk/.bash_profile
  rmdir "$UNITS/getty@tty$vt.service.d" "$UNITS/user-$kuid.slice.d" 2>/dev/null || true
  rm -rf -v "${OPT:?}"
  systemctl daemon-reload
  udevadm control --reload
  systemctl kill -s HUP --kill-whom=main systemd-logind.service 2>/dev/null || true
  echo "Removed. Kept: $STATE (database, backups, credentials), $ETC and the users (sudo ./install.sh remove-users)."
  ;;

remove-users)
  need_root
  loginctl terminate-user kiosk 2>/dev/null || true
  for u in kiosk dashctl dashboard; do getent passwd "$u" >/dev/null && run userdel -r "$u" 2>/dev/null || true; done
  ;;

*)
  sed -n '2,25p' "$0" | sed 's/^# \{0,1\}//'
  exit 2
  ;;
esac
