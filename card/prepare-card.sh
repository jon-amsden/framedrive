#!/bin/bash
# Run on the Mac after writing Raspberry Pi OS (Trixie or newer) to an SD card.
# Puts Wi-Fi, a login, and the FrameDrive first-boot installer on the card's
# boot partition, which the Pi reads through cloud-init on its first start.
#
#   WIFI_NAME=... WIFI_PASSWORD=... LOGIN_HASH='$6$...' card/prepare-card.sh [/Volumes/bootfs]
#
# LOGIN_HASH is the login password hashed with:  openssl passwd -6   (on Linux)
# Optional: PI_HOSTNAME (framedrive), LOGIN_USER (pi), and WIFI_COUNTRY (two-letter
# code) and TIMEZONE, which default to this Mac's own region and time zone.
set -euo pipefail

BOOT="${1:-/Volumes/bootfs}"
PROJECT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
: "${WIFI_NAME:?set WIFI_NAME}" "${WIFI_PASSWORD:?set WIFI_PASSWORD}" "${LOGIN_HASH:?set LOGIN_HASH}"
PI_HOSTNAME="${PI_HOSTNAME:-framedrive}"
LOGIN_USER="${LOGIN_USER:-pi}"
mac_country="$(defaults read -g AppleLocale 2>/dev/null | sed -nE 's/^[a-z]+_([A-Z]{2}).*/\1/p')"
mac_zone="$(readlink /etc/localtime 2>/dev/null | sed -n 's|.*/zoneinfo/||p')"
WIFI_COUNTRY="${WIFI_COUNTRY:-$mac_country}"
TIMEZONE="${TIMEZONE:-${mac_zone:-Etc/UTC}}"
[[ "$WIFI_COUNTRY" =~ ^[A-Z]{2}$ ]] || { echo "set WIFI_COUNTRY to your two-letter country code, e.g. WIFI_COUNTRY=US" >&2; exit 1; }

[[ -f "$BOOT/user-data" && -f "$BOOT/config.txt" ]] || {
  echo "$BOOT does not look like a Raspberry Pi OS boot partition with cloud-init" >&2; exit 1; }

# YAML double-quoted string: escape backslashes and double quotes.
quote() { local v="${1//\\/\\\\}"; printf '"%s"' "${v//\"/\\\"}"; }

# --- FrameDrive itself -------------------------------------------------------
rm -rf "$BOOT/framedrive"
mkdir -p "$BOOT/framedrive"
COPYFILE_DISABLE=1 cp -RX "$PROJECT/install.sh" "$PROJECT/app" "$PROJECT/system" "$PROJECT/card" "$BOOT/framedrive/"
find "$BOOT/framedrive" \( -name '._*' -o -name '.DS_Store' -o -name '__pycache__' \) -prune -exec rm -rf {} +

# --- Network -----------------------------------------------------------------
cat >"$BOOT/network-config" <<YAML
# Written by FrameDrive's prepare-card.sh. Read once, on the Pi's first boot.
network:
  version: 2
  ethernets:
    eth0:
      dhcp4: true
      optional: true
  wifis:
    wlan0:
      dhcp4: true
      optional: true
      regulatory-domain: $WIFI_COUNTRY
      access-points:
        $(quote "$WIFI_NAME"):
          password: $(quote "$WIFI_PASSWORD")
YAML

# --- Login, name, and the first-boot installer ---------------------------------
{
cat <<YAML
#cloud-config
# Written by FrameDrive's prepare-card.sh. Read once, on the Pi's first boot.
hostname: $PI_HOSTNAME
manage_etc_hosts: true
timezone: $TIMEZONE

users:
  - name: $LOGIN_USER
    gecos: FrameDrive
    shell: /bin/bash
    groups: [adm, sudo, users, netdev, plugdev, video, audio, dialout, input]
    sudo: "ALL=(ALL) NOPASSWD:ALL"
    lock_passwd: false
    passwd: $(quote "$LOGIN_HASH")
ssh_pwauth: true

# The Pi has no clock battery; don't let apt reject package lists over the date.
apt:
  conf: |
    Acquire { Check-Date "false"; };

write_files:
  - path: /etc/systemd/system/framedrive-firstboot.service
    permissions: "0644"
    content: |
YAML
sed 's/^/      /' "$PROJECT/card/framedrive-firstboot.service"
cat <<YAML

runcmd:
  - [sh, -c, "raspi-config nonint do_wifi_country $WIFI_COUNTRY || true"]
  - [sh, -c, "rfkill unblock wifi || true"]
  - [systemctl, enable, --now, ssh]
  - [systemctl, daemon-reload]
  - [systemctl, enable, framedrive-firstboot.service]
  - [systemctl, start, --no-block, framedrive-firstboot.service]
YAML
} >"$BOOT/user-data"

echo "Card prepared: $BOOT"
echo "  name: $PI_HOSTNAME.local   login: $LOGIN_USER   Wi-Fi: $WIFI_NAME ($WIFI_COUNTRY)"
