#!/usr/bin/env bash
# FrameDrive installer. Run on the Raspberry Pi:  sudo ./install.sh
# Safe to re-run: it upgrades the code and leaves photos and settings alone.
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Please run with sudo:  sudo $0 $*" >&2
  exit 1
fi

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FORCE=0
[[ "${1:-}" == "--force" ]] && FORCE=1

say() { printf '\n==> %s\n' "$*"; }

# --- Can this Pi act as a USB drive at all? ---------------------------------
MODEL="$(tr -d '\0' </proc/device-tree/model 2>/dev/null || echo unknown)"
say "Detected: $MODEL"
GADGET=1
case "$MODEL" in
  *Zero*|*"Pi 4"*|*"Pi 5"*|*"Model A"*|*"Compute Module"*)
    ;;
  *)
    GADGET=0
    cat >&2 <<EOF
This model cannot act as a USB drive: its USB ports are host-only (they sit
behind a hub chip), so a TV will never see it as a memory stick. Models that
work: Pi Zero / Zero W / Zero 2 W, Pi 4, Pi 5, Pi 3A+, and Compute Modules.
Re-run with --force to install anyway (the web UI will work, the USB side won't).
EOF
    [[ $FORCE -eq 1 ]] || exit 1
    ;;
esac

# --- Packages ----------------------------------------------------------------
PACKAGES=(python3-flask python3-pil python3-waitress rsync dosfstools fdisk)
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
install -d -o root -g root -m 755 /var/lib/framedrive-usb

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
install -m 755 "$SRC/system/framedrive-usb" "$SRC/system/framedrive-remote" /usr/local/sbin/
install -m 755 "$SRC/system/framedrive-kiosk" "$SRC/system/framedrive-live" /usr/local/bin/
install -m 644 "$SRC"/system/*.service "$SRC"/system/*.path /etc/systemd/system/

# --- Settings ----------------------------------------------------------------
if [[ ! -f /etc/framedrive.conf ]]; then
  # Each picture is stored three times on the SD card: the full-quality master,
  # the display-sized photo, and the copy on the drive image the TV reads. So
  # give the drive at most a quarter of the free space, capped at 4 GB.
  free_mb="$(df -Pm /var/lib | awk 'NR==2 {print $4}')"
  size_mb=$(( free_mb / 4 / 256 * 256 ))
  (( size_mb > 4096 )) && size_mb=4096
  if (( size_mb < 256 )); then
    echo "Not enough free space on the SD card (${free_mb} MB free; need about 1100 MB)." >&2
    exit 1
  fi
  cat >/etc/framedrive.conf <<EOF
# FrameDrive settings. After editing:  sudo systemctl restart framedrive-web
# (a changed drive size takes effect on the next "Push to TV").

# Size of the USB drive the TV sees, in MB. Allow about four times this on the SD card.
FRAMEDRIVE_IMAGE_SIZE_MB=$size_mb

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
  echo "Drive size set to ${size_mb} MB (/etc/framedrive.conf)"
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

# --- Saving the new photos on the TV by itself -------------------------------
# Off unless someone turns it on: it replays button presses recorded on one TV.
if ! grep -q '^FRAMEDRIVE_AUTO_IMPORT=' /etc/framedrive.conf; then
  cat >>/etc/framedrive.conf <<EOF

# After a push, press the TV's buttons to save the new photos into Art Mode: on or off.
# The Pi is then a USB keyboard to the TV as well as a drive. The presses were recorded
# on one Samsung Frame; read "Saving the new photos automatically" in the README first.
FRAMEDRIVE_AUTO_IMPORT=off
EOF
fi
if ! grep -q '^FRAMEDRIVE_TV_ADDRESS=' /etc/framedrive.conf; then
  cat >>/etc/framedrive.conf <<EOF

# Optional, with FRAMEDRIVE_AUTO_IMPORT=on: the TV's address on your network (for
# example 192.168.1.50). The Pi then asks the TV what it saved rather than assuming,
# and turns the mat off on the new photos. Empty = the Pi never contacts the TV.
FRAMEDRIVE_TV_ADDRESS=
EOF
fi

# --- The bus picture ----------------------------------------------------------
if ! grep -q '^FRAMEDRIVE_BUS_STOPS=' /etc/framedrive.conf; then
  cat >>/etc/framedrive.conf <<EOF

# The bus picture: a map of the buses near you and their next arrivals, which the Pi
# keeps up to date on the TV while it is the picture chosen in Art Mode. Needs
# FRAMEDRIVE_TV_ADDRESS above, the three addresses of your transit agency's data, and
# the numbers of the stops you use, separated by commas (they are printed on the stop
# signs); the routes that call there are followed. Empty stops = off.
# Read "The bus picture" in the README first: every update writes to the TV's own
# storage. After changing these:  sudo systemctl restart framedrive-live
FRAMEDRIVE_BUS_STOPS=
# Your agency's timetable (a GTFS zip) and its live feeds (GTFS-realtime).
FRAMEDRIVE_BUS_GTFS=
FRAMEDRIVE_BUS_VEHICLES=
FRAMEDRIVE_BUS_ARRIVALS=
# Where to centre the map and mark "home": latitude,longitude. Empty = the middle of the stops.
FRAMEDRIVE_BUS_HOME=
# Seconds between updates (30 or more), and minutes after which it stops by itself.
FRAMEDRIVE_BUS_EVERY=60
FRAMEDRIVE_BUS_MINUTES=30
# dark or light.
FRAMEDRIVE_BUS_THEME=dark
EOF
fi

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
  echo uinput >/etc/modules-load.d/framedrive-remote.conf
fi

# --- USB gadget mode ---------------------------------------------------------
CONFIG=/boot/firmware/config.txt
[[ -f $CONFIG ]] || CONFIG=/boot/config.txt
REBOOT=0
if [[ $GADGET -eq 0 ]]; then
  # On these boards the same USB controller runs the USB ports and wired
  # network, so switching it to device mode would only break them.
  say "Skipping USB gadget mode (not possible on this model)"
elif [[ ! -f $CONFIG ]]; then
  echo "Could not find config.txt. Add this line to it yourself, then reboot:" >&2
  echo "  dtoverlay=dwc2,dr_mode=peripheral" >&2
elif ! grep -Eq '^[[:space:]]*dtoverlay=dwc2,dr_mode=peripheral' "$CONFIG"; then
  cp "$CONFIG" "$CONFIG.framedrive-backup"
  printf '\n# FrameDrive: let the Pi act as a USB drive\n[all]\ndtoverlay=dwc2,dr_mode=peripheral\n' >>"$CONFIG"
  echo "Added dtoverlay=dwc2,dr_mode=peripheral to $CONFIG (backup: $CONFIG.framedrive-backup)"
  REBOOT=1
fi
[[ $GADGET -eq 1 ]] && say "USB gadget mode is enabled" && echo dwc2 >/etc/modules-load.d/framedrive.conf

CMDLINE="$(dirname "$CONFIG")/cmdline.txt"
if grep -Eqs 'g_ether|g_serial|g_cdc|g_multi' "$CMDLINE" /etc/modules /etc/modules-load.d/*.conf; then
  echo "WARNING: another USB gadget (g_ether / g_serial / ...) is configured on this Pi."
  echo "Only one can use the port at a time; remove it or FrameDrive's drive won't appear."
fi

# --- Start -------------------------------------------------------------------
say "Starting services"
systemctl daemon-reload
systemctl enable --now framedrive-sync.path framedrive-power.path framedrive-web.service >/dev/null
systemctl restart framedrive-web.service
# The bus picture: it exits at once unless the TV's address, the feeds and some stops are set.
systemctl enable framedrive-live.service >/dev/null
systemctl restart --no-block framedrive-live.service
[[ $GADGET -eq 1 ]] && systemctl enable framedrive-usb.service >/dev/null
# Start the USB drive if it is not already up. Leave a running one alone: a
# restart would make the TV see the drive unplug, and code updates don't need it.
if [[ $GADGET -eq 1 && $REBOOT -eq 0 ]] && ! systemctl is-active --quiet framedrive-usb.service; then
  systemctl start framedrive-usb.service || echo "USB drive did not start; see: journalctl -u framedrive-usb"
fi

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
if [[ $REBOOT -eq 1 ]]; then
  echo "USB drive mode needs one reboot to switch on:  sudo reboot"
fi
