#!/usr/bin/env bash
# Builds dist/localtodomain-server_<version>_all.deb. Run on any Debian/Ubuntu machine (needs dpkg-deb).
set -euo pipefail
HERE="$(dirname "$(readlink -f "$0")")"; TOP="$HERE/.."
VERSION="$(cat "$TOP/VERSION")"
OUT="$TOP/dist/localtodomain-server_${VERSION}_all.deb"
PKG="$(mktemp -d)"; chmod 755 "$PKG"; trap 'rm -rf "$PKG"' EXIT
install -d "$PKG/DEBIAN" "$PKG/opt/localtodomain/server" "$PKG/lib/systemd/system" \
  "$PKG/usr/lib/localtodomain" "$PKG/usr/share/localtodomain" "$TOP/dist"
for f in server.py dashboard.html login.html requirements.txt; do install -m 644 "$TOP/server/$f" "$PKG/opt/localtodomain/server/$f"; done
install -m 644 "$TOP/client/localtodomain.py" "$PKG/opt/localtodomain/server/localtodomain.py"
for f in VERSION REPO; do install -m 644 "$TOP/$f" "$PKG/opt/localtodomain/$f"; done
sed 's|^EnvironmentFile=|EnvironmentFile=-|' "$TOP/server/localtodomain.service" > "$PKG/lib/systemd/system/localtodomain.service"

cat > "$PKG/DEBIAN/control" <<CTL
Package: localtodomain-server
Version: $VERSION
Architecture: all
Maintainer: LocalToDomain
Depends: python3 (>= 3.10), python3-venv, curl, caddy
Description: LocalToDomain server - Local Services. Public Domains.
 Self-hosted tunneling server with a web dashboard, served through Caddy.
CTL

cat > "$PKG/usr/share/localtodomain/Caddyfile" <<'CF'
# LocalToDomain
{
    on_demand_tls {
        ask http://127.0.0.1:8766/tls-check
    }
}

https:// {
    tls {
        on_demand
    }
    reverse_proxy 127.0.0.1:8766
}
CF

cat > "$PKG/usr/lib/localtodomain/firstboot" <<'FB'
#!/bin/bash
set -e
umask 077
TOKEN=$(python3 -c 'import secrets;print(secrets.token_hex(32))')
PASS=$(python3 -c 'import secrets;print(secrets.token_urlsafe(16))')
printf 'LTD_TOKEN=%s\nLTD_ADMIN_PASSWORD=%s\n' "$TOKEN" "$PASS" > /etc/localtodomain.env
printf 'LocalToDomain dashboard: http://%s:8767\nPassword: %s\nThen open Settings and set your domain.\n' \
  "$(hostname -I | awk '{print $1}')" "$PASS" > /root/LOCALTODOMAIN-LOGIN.txt
printf '\nLocalToDomain: run  cat /root/LOCALTODOMAIN-LOGIN.txt  for the dashboard login.\n\n' > /etc/motd
FB
chmod 755 "$PKG/usr/lib/localtodomain/firstboot"

cat > "$PKG/lib/systemd/system/localtodomain-firstboot.service" <<'SVC'
[Unit]
Description=LocalToDomain first boot setup
ConditionPathExists=!/etc/localtodomain.env
ConditionPathExists=!/opt/localtodomain/server/data/settings.json
Before=localtodomain.service
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/lib/localtodomain/firstboot

[Install]
WantedBy=multi-user.target
SVC

cat > "$PKG/DEBIAN/postinst" <<'POST'
#!/bin/sh
set -e
if [ "$1" = configure ]; then
  [ -x /opt/localtodomain/venv/bin/python ] || python3 -m venv /opt/localtodomain/venv
  /opt/localtodomain/venv/bin/pip install --no-cache-dir -q -r /opt/localtodomain/server/requirements.txt
  CF=/etc/caddy/Caddyfile
  if [ ! -f "$CF" ] || grep -q '/usr/share/caddy' "$CF"; then
    cp /usr/share/localtodomain/Caddyfile "$CF"
  else
    echo "LocalToDomain: kept your existing $CF. Add the blocks from /usr/share/localtodomain/Caddyfile yourself."
  fi
  systemctl daemon-reload >/dev/null 2>&1 || true
  systemctl enable localtodomain-firstboot.service localtodomain.service caddy.service >/dev/null 2>&1 || true
  if [ -d /run/systemd/system ]; then
    systemctl start localtodomain-firstboot.service || true
    systemctl restart localtodomain.service || true
    systemctl reload-or-restart caddy.service || true
  fi
fi
POST
cat > "$PKG/DEBIAN/prerm" <<'PRE'
#!/bin/sh
set -e
if [ "$1" = remove ] && [ -d /run/systemd/system ]; then systemctl stop localtodomain.service || true; fi
PRE
chmod 755 "$PKG/DEBIAN/postinst" "$PKG/DEBIAN/prerm"

dpkg-deb --root-owner-group --build "$PKG" "$OUT" >/dev/null
echo "Built: $OUT"
