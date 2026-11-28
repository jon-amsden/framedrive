#!/bin/bash
# Runs on the Pi at boot until FrameDrive is installed (framedrive-firstboot.service).
# Waits for the network and a correct clock, runs the installer that was copied
# onto the boot partition, then reboots so USB drive mode switches on.
set -u
exec >>/var/log/framedrive-firstboot.log 2>&1
echo "=== $(date) first-boot install starting"

SRC=/boot/firmware/framedrive
[[ -f /opt/framedrive/framedrive_web.py ]] && exit 0

for _ in $(seq 60); do            # up to 5 minutes for Wi-Fi to come up
  getent hosts deb.debian.org >/dev/null && break
  sleep 5
done
for _ in $(seq 36); do            # no clock battery: wait for network time, or apt rejects the package lists
  [[ "$(timedatectl show -p NTPSynchronized --value)" == yes ]] && break
  sleep 5
done

# --force: on a Pi that cannot act as a USB drive, still install the web page.
if bash "$SRC/install.sh" --force; then
  systemctl disable framedrive-firstboot.service
  echo "=== $(date) installed; rebooting"
  systemctl reboot
else
  echo "=== $(date) install failed; will retry"
  exit 1
fi
