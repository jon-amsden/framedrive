#!/usr/bin/env bash
# FrameDrive installer. Run on the Raspberry Pi:  sudo ./install.sh
# Safe to re-run: it upgrades the code and leaves photos and settings alone.
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Please run with sudo:  sudo $0 $*" >&2
  exit 1
fi

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

say() { printf '\n==> %s\n' "$*"; }

MODEL="$(tr -d '\0' </proc/device-tree/model 2>/dev/null || echo unknown)"
say "Detected: $MODEL"

# --- Packages ----------------------------------------------------------------
PACKAGES=(python3-flask python3-pil python3-waitress python3-skyfield)
export DEBIAN_FRONTEND=noninteractive
# Wait rather than fail if the system is busy with its own package work (common
# in the first minutes after a fresh install boots).
APT=(apt-get -q -o DPkg::Lock::Timeout=600)
APT_UPDATED=0
apt_update() {
  [[ $APT_UPDATED -eq 1 ]] || "${APT[@]}" update
  APT_UPDATED=1
}
if dpkg -s "${PACKAGES[@]}" >/dev/null 2>&1; then
  say "Packages already installed"   # keeps code updates (deploy.sh) quick
else
  say "Installing packages"
  apt_update
  "${APT[@]}" install -y "${PACKAGES[@]}"
  if ! "${APT[@]}" install -y python3-pillow-heif 2>/dev/null; then
    echo "Note: HEIC support isn't packaged for this OS release. JPEG/PNG/WebP still work,"
    echo "and iPhones convert to JPEG automatically when uploading from the browser."
  fi
fi

# --- User, folders, code -----------------------------------------------------
say "Installing FrameDrive"
if ! id framedrive &>/dev/null; then
  useradd --system --home-dir /var/lib/framedrive --shell /usr/sbin/nologin framedrive
fi
install -d -o framedrive -g framedrive -m 755 \
  /var/lib/framedrive /var/lib/framedrive/photos /var/lib/framedrive/thumbs /var/lib/framedrive/tmp

# --- Coming from the version that was a USB drive -----------------------------
# The TV now gets its pictures over the network. Photos that version put on the
# TV are already there: note which, so they are not sent a second time. Then
# take away what only the drive needed (its copy of the photos is disposable).
if [[ -f /var/lib/framedrive-usb/synced.list && ! -f /var/lib/framedrive/tv.json ]]; then
  install -o framedrive -g framedrive -m 644 /var/lib/framedrive-usb/synced.list /var/lib/framedrive/earlier-on-tv.list
fi
OLD_UNITS=(framedrive-usb.service framedrive-sync.path framedrive-sync.service framedrive-live.service)
for unit in "${OLD_UNITS[@]}"; do
  if [[ -e /etc/systemd/system/$unit ]]; then
    systemctl disable --now "$unit" >/dev/null 2>&1 || true
    rm -f "/etc/systemd/system/$unit"
  fi
done
if [[ -d /sys/kernel/config/usb_gadget/framedrive ]]; then
  echo "" >/sys/kernel/config/usb_gadget/framedrive/UDC 2>/dev/null || true
fi
rm -f /usr/local/sbin/framedrive-usb /usr/local/bin/framedrive-live /etc/modules-load.d/framedrive.conf
rm -rf /var/lib/framedrive-usb /var/lib/framedrive/live

# Note which of the TV-screen pieces are about to change, so that only those
# are restarted at the end: restarting the browser blanks the TV for a moment.
differs() { ! cmp -s "$1" "$2"; }
KIOSK_CHANGED=0
REMOTE_CHANGED=0
if differs "$SRC/system/framedrive-kiosk" /usr/local/bin/framedrive-kiosk ||
   differs "$SRC/system/framedrive-kiosk.service" /etc/systemd/system/framedrive-kiosk.service; then
  KIOSK_CHANGED=1
fi
if differs "$SRC/system/framedrive-remote" /usr/local/sbin/framedrive-remote ||
   differs "$SRC/system/framedrive-remote.service" /etc/systemd/system/framedrive-remote.service; then
  REMOTE_CHANGED=1
fi

install -d -m 755 /opt/framedrive /opt/framedrive/static
install -m 644 "$SRC"/app/*.py /opt/framedrive/
install -m 644 "$SRC"/app/static/* /opt/framedrive/static/
install -m 755 "$SRC/system/framedrive-power" "$SRC/system/framedrive-remote" \
  "$SRC/system/framedrive-netwatch" "$SRC/system/framedrive-roomlight" /usr/local/sbin/
install -m 755 "$SRC/system/framedrive-kiosk" /usr/local/bin/framedrive-kiosk
install -m 644 "$SRC"/system/*.service "$SRC"/system/*.path /etc/systemd/system/

# --- Settings ----------------------------------------------------------------
if [[ ! -f /etc/framedrive.conf ]]; then
  free_mb="$(df -Pm /var/lib | awk 'NR==2 {print $4}')"
  if (( free_mb < 600 )); then
    echo "Not enough free space on the SD card (${free_mb} MB free; need about 600 MB)." >&2
    exit 1
  fi
  cat >/etc/framedrive.conf <<EOF
# FrameDrive settings. After editing:  sudo systemctl restart framedrive-web

# The TV panel's resolution. Every photo is cropped and resampled to exactly
# this size, so it fills the screen without a mat. Use 2160x3840 for a portrait-mounted TV.
FRAMEDRIVE_DISPLAY=3840x2160

# Port for the web page.
FRAMEDRIVE_PORT=80

# Optional password for the web page (any username). Empty = no password.
FRAMEDRIVE_PASSWORD=
EOF
  chown root:framedrive /etc/framedrive.conf
  chmod 640 /etc/framedrive.conf
fi

# --- The page on the TV screen (HDMI) ----------------------------------------
if ! grep -q '^FRAMEDRIVE_SCREEN=' /etc/framedrive.conf; then
  # The full-screen browser wants about 1 GB of memory, so it is on by default
  # only on a Pi that has it (a Pi Zero does not).
  mem_mb=$(( $(awk '/^MemTotal:/ {print $2}' /proc/meminfo) / 1024 ))
  screen=on
  (( mem_mb < 700 )) && screen=off
  cat >>/etc/framedrive.conf <<EOF

# Show the page on the TV screen over HDMI, driven by the TV's own remote: on or off.
# After changing this, run the installer again:  sudo ./install.sh
FRAMEDRIVE_SCREEN=$screen
EOF
  echo "TV screen (HDMI) set to: $screen (/etc/framedrive.conf)"
fi
SCREEN="$(sed -n 's/^FRAMEDRIVE_SCREEN=//p' /etc/framedrive.conf | tail -n 1)"

# --- The TV, the buses, the weather ------------------------------------------
if ! grep -q '^FRAMEDRIVE_TV_ADDRESS=' /etc/framedrive.conf; then
  cat >>/etc/framedrive.conf <<EOF

# The TV's address on your network (for example 192.168.1.50). The Pi puts your
# pictures into the TV's Art Mode through it, and removes the ones you delete.
# Give the TV a fixed address in your router, or this will go stale.
# Empty = the Pi never contacts the TV, and pictures stay on the Pi.
FRAMEDRIVE_TV_ADDRESS=
EOF
fi

if ! grep -q '^FRAMEDRIVE_TV_WHITE=' /etc/framedrive.conf; then
  cat >>/etc/framedrive.conf <<EOF

# The colour pure white is sent to the TV as, R,G,B (for example 217,192,160:
# dimmer and warmer). A TV's white is bluer than paper under warm lamps and
# glows; this makes pictures read as prints. The library is not changed.
# Changing it sends every picture again. Empty = pictures go as they are.
FRAMEDRIVE_TV_WHITE=
EOF
fi

if ! grep -q '^FRAMEDRIVE_ROOM_TONE=' /etc/framedrive.conf; then
  cat >>/etc/framedrive.conf <<EOF

# With a Canon camera running CHDK plugged in (see README), the TV's colour
# tone follows the room's light. Pairs of camera reading:tone, for example
# 0.77:2,1.01:-1 (warm lamps, then daylight). Empty = readings are only logged.
FRAMEDRIVE_ROOM_TONE=
EOF
fi

if ! grep -q '^FRAMEDRIVE_IDLE_MINUTES=' /etc/framedrive.conf; then
  cat >>/etc/framedrive.conf <<EOF

# When the Pi's page has been on the TV this many minutes with no press of the
# remote, the TV goes back to Art Mode (needs FRAMEDRIVE_TV_ADDRESS). 0 = never.
FRAMEDRIVE_IDLE_MINUTES=5
EOF
fi

if ! grep -q '^FRAMEDRIVE_BUS_STOPS=' /etc/framedrive.conf; then
  cat >>/etc/framedrive.conf <<EOF

# The Buses screen: a map of the buses on your routes and when the next ones reach
# your stops. Give the numbers of the stops you use, separated by commas (they are
# printed on the stop signs); the routes that call there are followed. Empty = off.
FRAMEDRIVE_BUS_STOPS=
# Your transit agency's timetable (a GTFS zip) and live feeds (GTFS-realtime).
FRAMEDRIVE_BUS_GTFS=
FRAMEDRIVE_BUS_VEHICLES=
FRAMEDRIVE_BUS_ARRIVALS=
# Where to centre the map and mark "home": latitude,longitude. Empty = the middle of the stops.
FRAMEDRIVE_BUS_HOME=
EOF
fi
if ! grep -q '^FRAMEDRIVE_WEATHER_PLACE=' /etc/framedrive.conf; then
  cat >>/etc/framedrive.conf <<EOF

# The Weather screen: latitude,longitude of your town, and the name to show for it.
# Only a rounded position (about 10 km) is ever sent to the forecast service. Empty = off.
FRAMEDRIVE_WEATHER_PLACE=
FRAMEDRIVE_WEATHER_NAME=
EOF
fi
if ! grep -q '^FRAMEDRIVE_TOMTOM_KEY=' /etc/framedrive.conf; then
  cat >>/etc/framedrive.conf <<EOF

# Optional: a TomTom key with the Traffic API, for the colours on the Traffic screen
# (free, no card needed, from developer.tomtom.com). Empty = the roads without traffic.
FRAMEDRIVE_TOMTOM_KEY=
EOF
fi
if ! grep -q '^FRAMEDRIVE_PLANES=' /etc/framedrive.conf; then
  cat >>/etc/framedrive.conf <<EOF

# The Planes screen, around the weather place. Empty = the free public feeds
# (adsb.lol, adsb.fi); "off" = no Planes screen; or the address of your own
# receiver's aircraft.json, e.g. http://localhost/tar1090/data/aircraft.json
FRAMEDRIVE_PLANES=
EOF
fi
if ! grep -q '^FRAMEDRIVE_CLOSURES=' /etc/framedrive.conf; then
  cat >>/etc/framedrive.conf <<EOF

# Optional: road closures on the Traffic screen. The addresses of the ArcGIS layers your
# city publishes them on, in quotes, separated by spaces; and the credit to print for them.
# The README shows how. Empty = none.
FRAMEDRIVE_CLOSURES=
FRAMEDRIVE_CLOSURES_CREDIT=
EOF
fi
if ! grep -q '^FRAMEDRIVE_GOOGLE_KEY=' /etc/framedrive.conf; then
  cat >>/etc/framedrive.conf <<EOF

# Optional: a Google Maps Platform key with "Places API (New)" enabled. The Places
# screen then takes each place's hours from Google once a day, holiday hours
# included. Google needs a billing account for a key; FrameDrive stops at 900
# lookups a month, under Google's free 1,000. Empty = only the hours you type in.
FRAMEDRIVE_GOOGLE_KEY=
EOF
fi
if ! grep -q '^FRAMEDRIVE_SMITHSONIAN_KEY=' /etc/framedrive.conf; then
  cat >>/etc/framedrive.conf <<EOF

# Optional: a free api.data.gov key (https://api.data.gov/signup/) for searching
# the Smithsonian in Explore. Empty = a shared demo key, a few searches an hour.
FRAMEDRIVE_SMITHSONIAN_KEY=
EOF
fi
if ! grep -q '^FRAMEDRIVE_THERMOSTAT_FROM=' /etc/framedrive.conf; then
  cat >>/etc/framedrive.conf <<EOF

# Optional: the address of a computer in the house (such as a Home Assistant server) that
# reads the thermostat and sends the readings here. Empty = none are accepted.
FRAMEDRIVE_THERMOSTAT_FROM=
EOF
fi
if ! grep -q '^FRAMEDRIVE_VIDEOS=' /etc/framedrive.conf; then
  cat >>/etc/framedrive.conf <<EOF

# Optional: the "player" address of a video library on your network (tv-downloader's
# /player/, e.g. https://tv.example.home/player). Adds the Videos screen: its channels,
# played full-screen with the remote. Empty = no Videos screen.
FRAMEDRIVE_VIDEOS=
# The certificate authority that library's https address is signed by, if the Pi does
# not already trust it (a file on the Pi, e.g. /etc/framedrive-videos-ca.crt).
FRAMEDRIVE_VIDEOS_CA=
EOF
fi
# Settings of the USB-drive version that nothing reads any more.
sed -i -E '/^FRAMEDRIVE_(IMAGE_SIZE_MB|AUTO_IMPORT|BUS_EVERY|BUS_MINUTES)=/d' /etc/framedrive.conf

# cage shows one program full-screen; chromium is that program; cec-utils and
# python3-evdev turn the TV remote's buttons into key presses.
SCREEN_PACKAGES=(cage wlr-randr cec-utils python3-evdev fonts-inter)
have_browser() { command -v chromium >/dev/null || command -v chromium-browser >/dev/null; }
install_screen_packages() {
  apt_update || return 1
  "${APT[@]}" install -y --no-install-recommends "${SCREEN_PACKAGES[@]}" || return 1
  have_browser ||
    "${APT[@]}" install -y --no-install-recommends chromium ||
    "${APT[@]}" install -y --no-install-recommends chromium-browser
}
if [[ "$SCREEN" == on ]]; then
  if dpkg -s "${SCREEN_PACKAGES[@]}" >/dev/null 2>&1 && have_browser; then
    say "TV screen: packages already installed"
  else
    free_mb="$(df -Pm /usr | awk 'NR==2 {print $4}')"
    if (( free_mb < 1500 )); then
      echo "Not enough free space on the SD card for the browser that shows the page on the"
      echo "TV screen (${free_mb} MB free; it needs about 1500 MB). Leaving the TV screen off;"
      echo "everything else is unaffected."
      SCREEN=skipped
    else
      say "TV screen: installing a browser (a large download; allow several minutes)"
      # A failure here must not stop the rest of FrameDrive from being set up.
      if ! install_screen_packages; then
        echo "WARNING: could not install the packages for the TV screen. Everything else"
        echo "is unaffected; run the installer again to retry."
        SCREEN=skipped
      fi
    fi
  fi
fi
if [[ "$SCREEN" == on ]]; then
  # The browser runs as its own user, with no rights beyond showing the page.
  if ! id framedrive-kiosk &>/dev/null; then
    useradd --system --create-home --home-dir /var/lib/framedrive-kiosk \
      --shell /usr/sbin/nologin framedrive-kiosk
  fi
  install -m 644 "$SRC/system/framedrive-kiosk.pam" /etc/pam.d/framedrive-kiosk
  # At boot a Pi announces itself to the TV as the thing to watch, and the TV
  # leaves what it was showing (Art Mode, say) for the Pi's input. Stop that:
  # the Pi's page is something you switch to, not something that takes over.
  BOOT_CONFIG=/boot/firmware/config.txt
  [[ -f $BOOT_CONFIG ]] || BOOT_CONFIG=/boot/config.txt
  if [[ -f $BOOT_CONFIG ]] && ! grep -Eq '^[[:space:]]*hdmi_ignore_cec_init=1' "$BOOT_CONFIG"; then
    printf '\n# FrameDrive: do not make the TV switch to the Pi every time the Pi starts\n[all]\nhdmi_ignore_cec_init=1\n' >>"$BOOT_CONFIG"
    echo "Set hdmi_ignore_cec_init=1 in $BOOT_CONFIG (takes effect the next time the Pi starts)"
  fi
  # The graphics driver reserves 512 MB by default; on a 1 GB Pi that starved
  # everything else until the kernel killed the browser. 256 MB is plenty for
  # one 1080p page.
  if [[ -f $BOOT_CONFIG ]] && grep -Eq '^dtoverlay=vc4-kms-v3d[[:space:]]*$' "$BOOT_CONFIG"; then
    sed -i -E 's/^dtoverlay=vc4-kms-v3d[[:space:]]*$/dtoverlay=vc4-kms-v3d,cma-256/' "$BOOT_CONFIG"
    echo "Set the graphics memory to 256 MB in $BOOT_CONFIG (takes effect the next time the Pi starts)"
  fi
  echo uinput >/etc/modules-load.d/framedrive-remote.conf
fi

# --- Staying online ---------------------------------------------------------
# A Pi 4 that drops off Wi-Fi often stays off. Wi-Fi power saving is the usual
# cause, so turn it off; framedrive-netwatch then repairs any drop that still
# happens (reconnect, reload the driver, and as a last resort restart the Pi).
if [[ -d /etc/NetworkManager/conf.d ]]; then
  printf '# FrameDrive: Wi-Fi power saving makes the Pi drop off the network\n[connection]\nwifi.powersave = 2\n' \
    >/etc/NetworkManager/conf.d/framedrive-wifi.conf
  nmcli general reload conf 2>/dev/null || true   # applies from the next connection
fi
# Keep the system log across restarts (capped), so a drop can be explained later.
mkdir -p /etc/systemd/journald.conf.d /var/log/journal
# (Raspberry Pi OS ships 40-rpi-volatile-storage.conf; a later name overrides it.)
rm -f /etc/systemd/journald.conf.d/framedrive.conf
printf '[Journal]\nStorage=persistent\nSystemMaxUse=50M\n' >/etc/systemd/journald.conf.d/90-framedrive.conf
# If the whole Pi freezes, the chip's own watchdog restarts it.
mkdir -p /etc/systemd/system.conf.d
printf '[Manager]\nRuntimeWatchdogSec=15s\n' >/etc/systemd/system.conf.d/framedrive-watchdog.conf

# --- Start -------------------------------------------------------------------
say "Starting services"
systemctl daemon-reload
systemctl daemon-reexec   # picks up the hardware watchdog setting
systemctl restart systemd-journald
journalctl --flush 2>/dev/null || true
systemctl enable --now framedrive-power.path framedrive-web.service framedrive-netwatch.service >/dev/null
systemctl restart framedrive-netwatch.service
# The room-light camera (optional): starts only once chdkptp is in /opt/chdkptp (see README).
systemctl enable framedrive-roomlight.service >/dev/null
systemctl restart framedrive-roomlight.service
systemctl restart framedrive-web.service

# The TV screen. A running browser is left alone unless its own files changed:
# the page reloads itself when the web page's code is updated.
if [[ "$SCREEN" == on ]]; then
  systemctl enable framedrive-remote.service framedrive-kiosk.service >/dev/null
  if [[ $REMOTE_CHANGED -eq 1 ]] || ! systemctl is-active --quiet framedrive-remote.service; then
    systemctl restart framedrive-remote.service
  fi
  if [[ $KIOSK_CHANGED -eq 1 ]] || ! systemctl is-active --quiet framedrive-kiosk.service; then
    systemctl restart --no-block framedrive-kiosk.service
  fi
else
  systemctl disable --now framedrive-kiosk.service framedrive-remote.service >/dev/null 2>&1 || true
fi

PORT="$(sed -n 's/^FRAMEDRIVE_PORT=//p' /etc/framedrive.conf)"
SUFFIX=""; [[ "${PORT:-80}" != 80 ]] && SUFFIX=":$PORT"
IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
say "Done"
echo "Web page:  http://$(hostname).local$SUFFIX   or   http://${IP:-<pi address>}$SUFFIX"
if [[ "$SCREEN" == on ]]; then
  echo "TV screen: connect the Pi's HDMI port to the TV and choose it as the source."
  echo "           The TV's remote moves the highlight (HDMI-CEC / Anynet+ must be on)."
fi
