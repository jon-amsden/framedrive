#!/bin/bash
# Push the code in this folder to the Pi and restart FrameDrive there.
#
#   ./deploy.sh                      # to pi@framedrive.local
#   ./deploy.sh pi@192.168.1.50      # or name the Pi yourself
#
# Photos and settings on the Pi are left alone. Asks for the Pi's password once, unless an SSH key is set up.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

TARGET="${1:-pi@framedrive.local}"
read -r -a SSH <<<"${FRAMEDRIVE_SSH:-ssh}"   # override to connect some other way

# The files that end up installed, in a fixed order, for the check at the end.
fingerprint_files=(app/framedrive_web.py app/sources.py app/frametv.py app/tvart.py app/transit.py
                   app/buses.py app/weather.py app/health.py app/radar.py app/places.py app/traffic.py app/closures.py app/ecobee.py app/albums.py app/home.py
                   app/static/app.js app/static/index.html app/static/style.css
                   system/framedrive-power system/framedrive-remote system/framedrive-roomlight system/framedrive-kiosk)
local_print="$(cat "${fingerprint_files[@]}" | shasum -a 256 | cut -c1-12)"

echo "Pushing to $TARGET ..."
echo "(The first push that adds the TV screen downloads a browser onto the Pi: allow several minutes.)"
if ! output="$(
  COPYFILE_DISABLE=1 tar -czf - --exclude '__pycache__' --exclude '.DS_Store' install.sh app system card |
    "${SSH[@]}" "$TARGET" '
      set -e
      rm -rf ~/framedrive.new && mkdir ~/framedrive.new
      tar -xzf - -C ~/framedrive.new 2>/dev/null
      rm -rf ~/framedrive && mv ~/framedrive.new ~/framedrive
      sudo bash ~/framedrive/install.sh
      cd /opt/framedrive
      echo "FINGERPRINT $(cat framedrive_web.py sources.py frametv.py tvart.py transit.py buses.py weather.py health.py radar.py places.py traffic.py closures.py ecobee.py albums.py home.py static/app.js static/index.html static/style.css /usr/local/sbin/framedrive-power /usr/local/sbin/framedrive-remote /usr/local/sbin/framedrive-roomlight /usr/local/bin/framedrive-kiosk | sha256sum | cut -c1-12)"
      echo "WEB $(systemctl is-active framedrive-web)"
    '
)"; then
  echo "$output"
  echo
  echo "Deploy failed. If the error is 'No route to host' and you ran this from VS Code's"
  echo "terminal, macOS is blocking VS Code from your local network: allow it under System"
  echo "Settings > Privacy & Security > Local Network, or run this from the Terminal app."
  exit 1
fi

echo "$output" | grep -vE '^(FINGERPRINT|WEB) ' || true
remote_print="$(echo "$output" | awk '/^FINGERPRINT / {print $2}')"
web="$(echo "$output" | awk '/^WEB / {print $2}')"
if [[ "$remote_print" == "$local_print" && "$web" == active ]]; then
  echo "Deployed and verified: the Pi is running this folder's code ($local_print)."
else
  echo "PROBLEM: the Pi's code ($remote_print) does not match this folder ($local_print), or the web page is not running ($web)." >&2
  exit 1
fi
