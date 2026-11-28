# FrameDrive

Turns a Raspberry Pi into a USB memory stick for a Samsung Frame TV, with a web
page on your home network for managing the photos on it. The TV needs no
network connection: it only ever sees a read-only USB drive.

```
phone / laptop ──Wi-Fi──▶ Pi web page ──▶ photo library on the SD card
                                               │  "Push to TV"
                                               ▼
                          TV ◀──USB cable── FAT32 drive image (read-only)
```

## Status

A personal project, shared as is. The Pi side runs on a Raspberry Pi 4: it
installs itself, serves the web page, and presents the USB drive. The TV side
(the Frame reading the drive and importing from it) has not been confirmed yet.
Not affiliated with or endorsed by Samsung or Raspberry Pi; pictures you add
from the collections in Explore keep their own licences.

## Security

FrameDrive is meant for a home network you trust, and nothing else.

- The web page has **no login by default**. Anyone on your network can add or
  delete photos and shut down the Pi. `FRAMEDRIVE_PASSWORD` adds a password,
  but the page is plain HTTP, so the password crosses your network unencrypted.
- **Never expose it to the internet** (no port forwarding).
- `card/prepare-card.sh` creates a `pi` user with password SSH login and full
  admin rights. Choose a real password.
- The code has had no independent security review.

## What to expect on the TV

The Frame cannot show Art Mode pictures straight off a USB drive. It copies
them into its own memory first, and that step is done with the remote:

1. In the web page, add photos and press **Push to TV**. The TV sees the drive
   unplug and plug back in.
2. On the TV: Art Mode → **My Collection** (or **My Photos**) → the USB drive →
   **Save** → pick the photos → confirm.

So the Pi replaces carrying a memory stick back and forth, not the import step.
Photos deleted in the web page leave the drive, but stay in the TV's memory
until removed there. The TV's memory is limited (people report a few hundred
photos).

**Before setting up the Pi, try this with an ordinary USB stick** holding two
or three JPEGs. If the TV's menus do what you want with a stick, the Pi will
behave the same way.

## Which Pi works

The Pi has to act as a USB *device*, and only some models can:

| Model | Works? | Port to connect to the TV |
|---|---|---|
| Pi Zero, Zero W, Zero 2 W | Yes, the easy case | micro-USB port marked **USB** (not PWR) |
| Pi 4, Pi 5 | Yes, with a catch | the **USB-C power port**, the only one that can do it |
| Pi 3A+ | Yes | the USB-A port, with an A-to-A cable |
| Pi 3B, 3B+, 2B, B+ | **No** | USB ports are host-only |

Check yours with `cat /proc/device-tree/model`.

Pi 4 / Pi 5 catch: the USB-C port is also the power input, and a TV USB port
(0.5–1 A) cannot power these boards. Use a USB-C power/data splitter, or power
the Pi through the GPIO header or a PoE HAT and use the USB-C port for data only.

A Pi Zero can usually run from the TV's USB port alone. If the TV cuts power to
its USB ports in standby, the Pi loses power abruptly each time; if that
happens, power the Pi separately.

## Install

On the Pi, with Raspberry Pi OS Lite (Bookworm or newer) on your Wi-Fi:

```sh
# from your Mac, in this folder
scp -r . pi@raspberrypi.local:framedrive

# on the Pi
cd framedrive
sudo ./install.sh
sudo reboot
```

Then open `http://raspberrypi.local` (or the address the installer prints) and
connect the Pi to the TV. The status pill at the top of the page says whether
the TV is reading the drive.

Re-running `install.sh` upgrades the code and keeps photos and settings.

### Pushing code changes to a running Pi

```sh
./deploy.sh                    # sends this folder to pi@framedrive.local
./deploy.sh pi@192.168.1.50    # or name the Pi yourself
```

It copies the code over SSH, re-runs the installer, and checks that what the
Pi is running matches this folder. It takes about ten seconds, keeps photos and
settings, and leaves a drive the TV is reading connected. It asks for the Pi's
password once.

On a Mac, run it from the Terminal app. VS Code's built-in terminal is blocked
from the local network ("No route to host") until you allow Visual Studio Code
under System Settings > Privacy & Security > Local Network.

### Or: prepare a card that installs itself

Write Raspberry Pi OS Lite (64-bit, Trixie or newer) to the SD card, leave it
mounted on the Mac, then:

```sh
WIFI_NAME='...' WIFI_PASSWORD='...' LOGIN_HASH='$6$...' card/prepare-card.sh /Volumes/bootfs
```

`LOGIN_HASH` is the login password run through `openssl passwd -6` (on Linux;
macOS's own openssl cannot do it). The script puts the Wi-Fi details, a `pi`
login with SSH, and a copy of FrameDrive on the boot partition. On its first
start the Pi joins the Wi-Fi, installs FrameDrive, and reboots; allow about ten
minutes, then open `http://framedrive.local`. Progress is logged on the Pi in
`/var/log/framedrive-firstboot.log`.

These settings are read only on the very first boot. To change the Wi-Fi
afterwards, write the card again, or log in and use `sudo nmtui`.

## Using it

- **Add photos**: button or drag and drop. Each photo is rotated upright,
  converted to sRGB, and saved as a baseline JPEG, the format the TV reads most
  reliably.
- **No mattes**: every photo on the drive is cropped and resampled to exactly
  the TV's resolution (3840×2160 unless you change it), so the TV has no reason
  to add a matte. *New pictures* chooses the starting point: **Fill the screen**
  crops the edges; **Show the whole picture** keeps everything and bakes bars
  of a colour you choose into the image.
- **Adjust the crop**: click any photo. The box in the editor has the TV's
  proportions and shows exactly what the TV will show. Drag to move, scroll or
  pinch (or use the slider or + and −) to zoom, then **Save**. You can change
  it again at any time without losing quality, because the Pi keeps the
  original and re-renders from it. The editor warns when a crop is zoomed in so
  far that it will look soft.
- **Delete**: tick photos, then Delete.
- **Push to TV**: nothing reaches the drive until you press this, so the TV is
  not interrupted while you are still adding photos. Tiles marked *not pushed*
  are not on the drive yet.
- **Shut down / Restart**: at the bottom of the page. Use Shut down before
  unplugging the Pi; cutting power while it is running can damage the SD card.
  After a shut down, unplug and replug the power to turn it on again.

## Explore: finding pictures online

The **Explore** tab searches open collections and adds pictures to *My photos*.
Click a result to see it in the same crop editor, choose what the TV will show,
and press **Add to my photos**; or press **Add** on a tile to take it with the
*New pictures* setting. Nothing reaches the TV until you press **Push to TV**.

| Collection | What is in it | Feeds to browse | Largest size it gives |
|---|---|---|---|
| Wikimedia Commons | The pictures behind Wikipedia: paintings, photographs, maps. Only results at least 2000 px wide. | Featured pictures | Full original (3840 px wide for enormous files) |
| NASA | Space, Earth and spaceflight photographs. Only results at least 1600 px on the long side. | Image of the Day, Most popular, Newest | Full original |
| Art Institute of Chicago | Public-domain works | | 3000 px wide |
| The Met | Public-domain works | | Full original |
| Cleveland Museum of Art | Open-access (CC0) works | | About 3400 px |
| Internet Archive | A mixed bag of scans and photographs; many items have no usable picture | | Full original, up to 80 MB |

A collection with feeds shows one as soon as you select it, with no search
needed; type in the search box to search instead, and clear it to go back.
*Landscape only* hides portrait pictures where the size is known.

The Pi does the searching and downloading, so it needs internet access; the TV
still needs none. The Pi only downloads from these collections' own servers.
To add a collection, add `search` and `resolve` functions (and optionally
feeds) to `app/sources.py` and list its image host in `DOWNLOAD_HOSTS`.

## Settings

`/etc/framedrive.conf`, then `sudo systemctl restart framedrive-web`:

| Setting | Meaning |
|---|---|
| `FRAMEDRIVE_IMAGE_SIZE_MB` | Size of the drive the TV sees. Each picture is stored three times (original, display-sized photo, drive), so allow about four times this on the SD card. |
| `FRAMEDRIVE_DISPLAY` | The TV panel's resolution, default `3840x2160`. Every photo is rendered at exactly this size. Use `2160x3840` for a portrait-mounted TV. Photos already in the library keep their size until you open and save them. |
| `FRAMEDRIVE_PORT` | Web page port (default 80). |
| `FRAMEDRIVE_PASSWORD` | Optional password for the web page; any username. Sent unencrypted over your LAN. |

## How it is put together

| Piece | Runs as | Job |
|---|---|---|
| `framedrive-web.service` → `/opt/framedrive/framedrive_web.py` (+ `sources.py` for Explore) | `framedrive` (unprivileged, sandboxed) | Web page and library in `/var/lib/framedrive`: `masters/` (originals), `photos/` (display-sized, what the TV gets), `meta/` (each photo's crop) |
| `framedrive-sync.path` | systemd | Watches for the web page's "push" request file |
| `framedrive-sync.service` → `framedrive-usb sync` | root | Unplugs from the TV, copies the library into `/var/lib/framedrive-usb/usb.img`, plugs back in |
| `framedrive-usb.service` → `framedrive-usb attach` | root | Presents the drive at boot |
| `framedrive-power.path` → `framedrive-usb power` | root | Shuts down or restarts the Pi when the web page asks |

The web process cannot touch the drive image or the USB gadget; it can only ask
for a sync. The drive image is a disposable copy and is rebuilt automatically
if it is missing or damaged.

## Troubleshooting

```sh
sudo framedrive-usb status              # last sync result, whether the gadget is loaded
journalctl -u framedrive-sync -u framedrive-usb -u framedrive-web -e
cat /sys/class/udc/*/state              # "configured" = the TV is talking to the drive
```

- **"USB drive mode unavailable"**: not rebooted since install, or this model /
  port cannot do gadget mode (see the table above).
- **"Not plugged into the TV"**: wrong port on the Pi, or a charge-only cable.
- **TV shows nothing after a push**: open the TV's source list / Connected
  Devices and pick the USB drive, or unplug and replug the cable once.

## Licence

MIT. See [LICENSE](LICENSE).
