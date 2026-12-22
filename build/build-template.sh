#!/usr/bin/env bash
# Run as root on the Proxmox host. Builds a LocalToDomain LXC template from the official Debian 12 template.
set -euo pipefail
HERE="$(dirname "$(readlink -f "$0")")"; TOP="$HERE/.."
VERSION="$(cat "$TOP/VERSION")"
CACHE=/var/lib/vz/template/cache
BASE="${1:-$CACHE/debian-12-standard_12.12-1_amd64.tar.zst}"
OUT="${2:-$CACHE/localtodomain-${VERSION}_amd64.tar.zst}"
[ "$(id -u)" = 0 ] || { echo "Run as root"; exit 1; }
[ -f "$BASE" ] || { echo "Missing $BASE. Run: pveam download local debian-12-standard_12.12-1_amd64.tar.zst"; exit 1; }
command -v zstd >/dev/null || apt-get install -y zstd
bash "$HERE/build-deb.sh"
DEB="$TOP/dist/localtodomain-server_${VERSION}_all.deb"

ROOT="$(mktemp -d /var/tmp/ltd-build.XXXXXX)"
cleanup() {
  umount -l "$ROOT/dev" "$ROOT/proc" 2>/dev/null || true
  if mountpoint -q "$ROOT/dev" || mountpoint -q "$ROOT/proc"; then echo "Still mounted, not deleting $ROOT"; return; fi
  rm -rf --one-file-system "$ROOT"
}
trap cleanup EXIT

tar --zstd -xpf "$BASE" --numeric-owner --xattrs --xattrs-include='*' -C "$ROOT"
mount -t proc proc "$ROOT/proc"
mount --bind /dev "$ROOT/dev"
cp --remove-destination /etc/resolv.conf "$ROOT/etc/resolv.conf"
printf '#!/bin/sh\nexit 101\n' > "$ROOT/usr/sbin/policy-rc.d"; chmod +x "$ROOT/usr/sbin/policy-rc.d"
cp "$DEB" "$ROOT/tmp/ltd.deb"

chroot "$ROOT" /bin/bash -eu <<'CH'
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends curl gnupg ca-certificates apt-transport-https
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt > /etc/apt/sources.list.d/caddy-stable.list
apt-get update
apt-get install -y /tmp/ltd.deb
apt-get clean
CH

rm -rf "$ROOT/tmp/ltd.deb" "$ROOT/var/lib/apt/lists/"* "$ROOT/usr/sbin/policy-rc.d" "$ROOT/root/.cache"
: > "$ROOT/etc/resolv.conf"; : > "$ROOT/etc/machine-id"
umount "$ROOT/dev" "$ROOT/proc"

tar --zstd -cpf "$OUT" --numeric-owner --xattrs --xattrs-include='*' -C "$ROOT" .
echo "Template ready: $OUT"
echo "Create a container: pct create 200 local:vztmpl/$(basename "$OUT") --hostname localtodomain --unprivileged 1 --features nesting=1 --memory 512 --rootfs local-lvm:4 --net0 name=eth0,bridge=vmbr0,ip=dhcp --password --start 1"
