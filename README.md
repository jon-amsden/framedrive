# FrameDrive

Turns a Raspberry Pi into a USB memory stick for a Samsung Frame TV, with a web
page on your home network for managing the photos on it. The TV needs no
network connection: it only ever sees a read-only USB drive. With an HDMI cable
as well, the same page appears on the TV itself and the TV's own remote drives
it.

```
phone / laptop ──Wi-Fi──▶ Pi web page ──▶ photo library on the SD card
                             │                 │  "Push to TV"
          the same page,     │                 ▼
          full-screen        ▼            FAT32 drive image (read-only)
   TV ◀──HDMI cable── browser on the Pi        │
   TV ◀──USB cable─────────────────────────────┘
```

## Status

A personal project, shared as is. The Pi side runs on a Raspberry Pi 4: it
installs itself, serves the web page, and presents the USB drive. It has been
used with one Samsung Frame: the TV reads the drive and imports from it, the
page shows on the TV screen and follows the remote, and the Pi can do the
import itself. Other TVs and model years are untested.
Not affiliated with or endorsed by Samsung or Raspberry Pi; pictures you add
from the collections in Explore keep their own licences.

## Security

FrameDrive is meant for a home network you trust, and nothing else.

- The web page has **no login by default**. Anyone on your network can add or
  delete photos and shut down the Pi. `FRAMEDRIVE_PASSWORD` adds a password,
  but the page is plain HTTP, so the password crosses your network unencrypted.
- The page on the TV screen never asks for the password: whoever holds the
  remote can do everything the page can.
- **Never expose it to the internet** (no port forwarding).
- `card/prepare-card.sh` creates a `pi` user with password SSH login and full
  admin rights. Choose a real password.
- The code has had no independent security review.

## What to expect on the TV

The Frame cannot show Art Mode pictures straight off a USB drive. It copies
them into its own memory first, and that step is done with the remote:

1. In the web page, add photos and press **Push to TV**. The TV sees the drive
   unplug and plug back in, and shows what is on it. (If it does not: Art Mode →
   **My Collection** or **My Photos** → the USB drive.)
2. On the TV, open the folder **New photos**, set **Filter By** to **Photos**,
   choose **Options** → **Send to Art Mode**, then **Select All** and **Send**.
   (The names are from one Frame; other model years word their menus differently.)

So the Pi replaces carrying a memory stick back and forth. It can also do step
2 for you: see [Saving the new photos automatically](#saving-the-new-photos-automatically).

The TV cannot tell which photos it has already saved: save one twice and it
keeps two copies. So the drive sorts the photos into folders by when they were
first pushed:

| Folder on the drive | Holds |
|---|---|
| `New photos` | Only the photos added by the latest push. Missing if that push added none |
| `Pushed 2026-11-28 10.15` | One folder for each of the four pushes before that |
| `Pushed earlier` | Everything older |

Save only from `New photos` and nothing is saved twice. A photo you crop again
counts as new, and the TV keeps its old version until you remove it there.
Photos deleted in the web page leave the drive, but stay in the TV's memory
until removed there. The TV's memory is limited (people report a few hundred
photos).

**Before setting up the Pi, try this with an ordinary USB stick** holding two
or three JPEGs. If the TV's menus do what you want with a stick, the Pi will
behave the same way.

### Saving the new photos automatically

Off by default. With `FRAMEDRIVE_AUTO_IMPORT=on` (see [Settings](#settings)),
the Pi does step 2 itself. After a push it presses the TV's buttons to send
everything in **New photos** to Art Mode, then leaves the TV's USB screen,
which puts the TV back where it was: on the FrameDrive page, if that is where
you pressed Push to TV. Allow about a minute, and leave the remote alone
meanwhile. A push that adds no photos only leaves the USB screen.

It does this over the same USB cable: the Pi presents a keyboard to the TV
alongside the drive, and types arrow keys, Enter and Escape.

Know what you are turning on:

- **It works blind.** The Pi cannot see the TV's screen. It replays the
  presses that do the job on one Samsung Frame, with fixed pauses. On another
  model, or after a TV software update that moves a menu item, the same
  presses can land on other buttons. Watch the first few pushes. The presses
  are `IMPORT_STEPS` in `system/framedrive-usb`.
- **It cannot tell whether it worked**, unless you also
  [let it ask the TV](#letting-the-pi-ask-the-tv). Without that, the page says
  the buttons were pressed, never that the photos were saved. Check
  **My Photos** on the TV.
- **The TV has to be on** (showing a picture or Art Mode). If it does not
  start reading the drive within 20 seconds, the Pi presses nothing and the
  page says so. The photos stay in **New photos**, and the next push tries
  again; or save them by hand.
- **Mats are the TV's business.** The TV gives saved photos its default mat.
  The Pi can only turn that off if it can ask the TV (below).

| What the Pi presses | What it does on the TV |
|---|---|
| OK | Opens the first folder, **New photos** |
| Down, Down, OK, Down, Down, OK | **Filter By** → **Photos** (sending is greyed out without it) |
| Down, Down, Right, Right, OK, Down, OK | **Options** → **Send to Art Mode** |
| Down, Down, OK, Right, OK | **Select All**, **Send** |
| OK | **Close**, after a pause for the copy: until then that button is **Cancel** |
| Return | Back to the list of folders |
| Return, Left, OK | **Exit** the USB screen |

### Letting the Pi ask the TV

Optional, and only used together with automatic saving. If the TV is on your
network, put its address in `FRAMEDRIVE_TV_ADDRESS`. The Pi then asks the TV's
own Art Mode service what is in **My Photos** before and after, and:

- does not press anything if the TV says it is in standby;
- waits until the new photos are in the TV's list before pressing **Close**,
  rather than waiting a fixed time;
- reports what happened as the TV sees it: how many photos it saved;
- turns the mat off on the photos it saved;
- says so if photos the TV held before are gone afterwards. One TV kept
  **My Photos** at the same size however much was added, and gave new photos
  the place of ones it already held. FrameDrive cannot prevent that; it can
  only tell you.

If the TV does not answer, the push carries on as it would without the address.

This uses Samsung's unencrypted, undocumented "art-app" service on port 8001,
which on the TV it was written against (a 2024 Frame) asks for no pairing. It
may differ or be missing on other models and after TV updates. Give the TV a
fixed address in your router, or the setting will go stale.

## The bus picture

Off by default. A picture for Art Mode that shows where your buses are: a map
of the routes that call at the stops you name, every bus on those routes with
the place it is heading for, and the next arrivals at each of your stops. It
is drawn dark, because large light areas glare on a TV in Art Mode.

Using it is choosing a picture:

1. The Pi keeps one picture called **Buses** in **My Photos** on the TV.
2. Choose it in Art Mode. Within about ten seconds the live picture takes its
   place, and the Pi redraws it every minute.
3. Choose any other picture and the Pi removes its live picture and goes
   quiet. Left alone, it stops after 30 minutes and puts back the picture that
   was showing before.

To turn it on, set these in `/etc/framedrive.conf` (see [Settings](#settings))
and run `sudo systemctl restart framedrive-live`:

- `FRAMEDRIVE_TV_ADDRESS`, the TV's address on your network.
- `FRAMEDRIVE_BUS_GTFS`, `FRAMEDRIVE_BUS_VEHICLES` and `FRAMEDRIVE_BUS_ARRIVALS`:
  your transit agency's timetable (a GTFS zip) and its live vehicle-position
  and trip-update feeds (GTFS-realtime). Agencies list these on an "open data"
  or "developers" page. Feeds that need a key in a header are not supported.
- `FRAMEDRIVE_BUS_STOPS`, the numbers of the stops you use, for example
  `1234,1240,2051`. The routes that call there are the ones followed.
- Optionally `FRAMEDRIVE_BUS_HOME`, as `latitude,longitude`, to centre the map
  there and mark it.

Know what you are turning on:

- **Every update is saved on the TV.** Art Mode shows only pictures the TV has
  stored, so each new picture (under 1 MB) is written to the TV's own storage
  and the one before is deleted. That storage is soldered in and wears with
  writing. This is why there is a time limit, at least 30 seconds between
  updates, and a ceiling of 300 pictures a day.
- **It uses up picture numbers.** The TV numbers the pictures in My Photos and
  does not hand a number out twice. Nobody here has seen what it does when the
  four digits run out, so the Pi stops loading pictures at number 9900.
- **It stops if the TV's numbering surprises it.** A new picture should get a
  number above every one before it. If it does not, the TV may have replaced
  one of your pictures, and the Pi loads nothing more until you run
  `sudo systemctl restart framedrive-live`.
- **It shows what the agency reports.** Positions and arrival times are the
  agency's own. The picture carries the time of its data, and if the feed goes
  quiet it says so instead of leaving old buses on the map.
- **Your choice can lose once.** A picture chosen on the TV in the instant a
  new live picture appears can be replaced by it. Choose again.

`journalctl -u framedrive-live -e` shows what it is doing. It uses the same
unofficial Art Mode service as [above](#letting-the-pi-ask-the-tv), and was
written against one 2024 Frame.

## On the TV screen

Connect the Pi's HDMI port to the TV as well, and the Pi shows the same page
full-screen from the moment it starts. Choose the Pi in the TV's list of
sources (it calls itself **FrameDrive**) and use the TV's remote:

| Remote | Does |
|---|---|
| Arrows | Move the highlight |
| OK | Press what is highlighted. On a picture: open it; on the picture inside the crop screen: start and stop moving it with the arrows |
| Return / Exit | Step back: close what is open, then up to the tabs, then to My photos |

This works through HDMI-CEC, which Samsung calls **Anynet+**; it must be on in
the TV's settings (it usually is). A USB keyboard plugged into the Pi works the
same way.

On the TV you can browse Explore, search with an on-screen keyboard, add and
crop pictures, delete them, and press Push to TV. Your own photos still come
from a phone or computer; Settings on the TV shows the address to open.

What it does not change:

- The HDMI picture is ordinary TV, not Art Mode. Photos still reach Art Mode
  over the USB cable, so the Pi needs both cables.
- The import step is still done in the TV's own menu (see above), unless you
  turn on [saving the new photos automatically](#saving-the-new-photos-automatically).

It needs a Pi with about 1 GB of memory (a Pi 4 or 5; not a Pi Zero), about
1 GB more space on the SD card (use a 16 GB card or larger), and on a Pi 4 or 5
a micro-HDMI cable. The installer switches it on where there is enough memory.
To switch it off or on, set `FRAMEDRIVE_SCREEN` in `/etc/framedrive.conf` and
run the installer again.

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
password once. The first push to a Pi that does not have the TV screen yet
downloads a browser onto it and takes several minutes. The page on the TV
reloads itself after a push.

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
- **No mat needed**: every photo on the drive is cropped and resampled to
  exactly the TV's resolution (3840×2160 unless you change it), so it fills the
  screen. *New pictures* chooses the starting point: **Fill the screen** crops
  the edges; **Show the whole picture** keeps everything and bakes bars of a
  colour you choose into the image. A TV may still put its default mat on
  photos it saves; that is the TV's setting for each photo, which the Pi can
  turn off only if it can [ask the TV](#letting-the-pi-ask-the-tv).
- **Adjust the crop**: click any photo. The box in the editor has the TV's
  proportions and shows exactly what the TV will show. Drag to move, scroll or
  pinch (or use the slider or + and −) to zoom, then **Save**. You can change
  it again at any time without losing quality, because the Pi keeps the
  original and re-renders from it. The editor warns when a crop is zoomed in so
  far that it will look soft.
- **Delete**: tick photos, then Delete; or open a photo and press Delete there.
- **Push to TV**: nothing reaches the drive until you press this, so the TV is
  not interrupted while you are still adding photos. Tiles marked *not pushed*
  are not on the drive yet.
- **Settings**: how new pictures are fitted to the screen, and **Shut down /
  Restart**. Use Shut down before unplugging the Pi; cutting power while it is
  running can damage the SD card. After a shut down, unplug and replug the
  power to turn it on again.
- **Keyboard**: once you are moving with Tab, the arrow keys move the highlight
  to the nearest control in that direction, as the TV remote does.

## Explore: finding pictures online

The **Explore** tab searches open collections and adds pictures to *My photos*.
Click a result to see it in the same crop editor, choose what the TV will show,
and press **Add to my photos**; or press **Add** on a tile to take it with the
*New pictures* setting. Nothing reaches the TV until you press **Push to TV**.

| Collection | What is in it | Feeds to browse | Largest size it gives |
|---|---|---|---|
| Wikimedia Commons | The pictures behind Wikipedia: paintings, photographs, maps. Only results at least 2000 px wide. | Featured pictures, Widescreen backgrounds, Picture of the day, Landscapes | Full original (3840 px wide for enormous files) |
| NASA | Space, Earth and spaceflight photographs. Only results at least 1600 px on the long side. | Image of the Day, Most popular, Newest | Full original |
| Hubble | The Hubble Space Telescope's pictures, from ESA's archive. Only results at least 1600 px on the long side. | Top 100, Nebulae, Galaxies | Full original up to 60 megapixels, 4000 px wide beyond that |
| Webb | The James Webb Space Telescope's pictures, from ESA's archive. Same size rule. | Top 100, Nebulae, Galaxies | As Hubble |
| ESO | The European Southern Observatory: deep sky, and its telescopes under Chilean skies. Same size rule. | Top 100, Nebulae, Galaxies | As Hubble |
| Rijksmuseum | Dutch masters and much else. A search looks for your words as an artist's name, then in titles (many are in Dutch). | Paintings | About 20 megapixels (around 5000 px wide) |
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
| `FRAMEDRIVE_PASSWORD` | Optional password for the web page; any username. Sent unencrypted over your LAN. Not asked for on the TV screen. |
| `FRAMEDRIVE_SCREEN` | `on` or `off`: show the page on the TV screen over HDMI. Run `sudo ./install.sh` again after changing it. |
| `FRAMEDRIVE_AUTO_IMPORT` | `on` or `off` (default): after a push, press the TV's buttons to save the new photos into Art Mode. Read [what it does](#saving-the-new-photos-automatically) first. Takes effect on the next push. |
| `FRAMEDRIVE_TV_ADDRESS` | Optional: the TV's address on your network, for [confirming what it saved and turning mats off](#letting-the-pi-ask-the-tv). Empty (default): the Pi never contacts the TV. Takes effect on the next push. |
| `FRAMEDRIVE_BUS_STOPS` | Stop numbers for [the bus picture](#the-bus-picture), separated by commas. Empty (default): off. |
| `FRAMEDRIVE_BUS_GTFS`, `FRAMEDRIVE_BUS_VEHICLES`, `FRAMEDRIVE_BUS_ARRIVALS` | Addresses of your transit agency's timetable (GTFS zip) and live feeds (GTFS-realtime vehicle positions and trip updates). |
| `FRAMEDRIVE_BUS_HOME` | Optional `latitude,longitude` to centre the bus map on and mark as home. Empty: the middle of your stops. |
| `FRAMEDRIVE_BUS_EVERY`, `FRAMEDRIVE_BUS_MINUTES` | Seconds between updates of the bus picture (default 60, at least 30) and minutes until it stops by itself (default 30). |
| `FRAMEDRIVE_BUS_THEME` | `dark` (default) or `light`. |

## How it is put together

| Piece | Runs as | Job |
|---|---|---|
| `framedrive-web.service` → `/opt/framedrive/framedrive_web.py` (+ `sources.py` for Explore) | `framedrive` (unprivileged, sandboxed) | Web page and library in `/var/lib/framedrive`: `masters/` (originals), `photos/` (display-sized, what the TV gets), `meta/` (each photo's crop) |
| `framedrive-sync.path` | systemd | Watches for the web page's "push" request file |
| `framedrive-sync.service` → `framedrive-usb sync` | root | Unplugs from the TV, copies the library into `/var/lib/framedrive-usb/usb.img`, plugs back in. With `FRAMEDRIVE_AUTO_IMPORT=on`, then types on the USB keyboard it presents to the TV |
| `framedrive-usb.service` → `framedrive-usb attach` | root | Presents the drive at boot, as a USB gadget built in `/sys/kernel/config/usb_gadget/framedrive` |
| `framedrive-power.path` → `framedrive-usb power` | root | Shuts down or restarts the Pi when the web page asks |
| `framedrive-kiosk.service` → `cage` → `framedrive-kiosk` → Chromium | `framedrive-kiosk` (unprivileged) | Shows the page full-screen on HDMI, at 1080p, from boot. Takes the place of the text login on the first console |
| `framedrive-remote.service` → `framedrive-remote` → `cec-client` | root | Turns the TV remote's buttons (HDMI-CEC) into key presses on a virtual keyboard |
| `framedrive-live.service` → `framedrive-live` (+ `transit.py`, `frametv.py`) | `framedrive` (unprivileged, sandboxed) | [The bus picture](#the-bus-picture): watches which picture the TV shows, draws the live one and stores it on the TV. Keeps the timetable and its notes in `/var/lib/framedrive/live` |

The web process cannot touch the drive image or the USB gadget; it can only ask
for a sync. The drive image is a disposable copy and is rebuilt automatically
if it is missing or damaged. The page on the TV is the ordinary page opened
with `?tv`, which makes it larger, always dark, and steered by arrow keys.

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

Saving the new photos automatically:

```sh
journalctl -u framedrive-sync -e        # "TV: ..." for each step it pressed, then "TV reports: ..." if it could ask the TV
ls /sys/kernel/config/usb_gadget/framedrive/functions   # hid.0 = the Pi is also a keyboard to the TV
```

- **The TV ends up somewhere odd, or nothing is saved**: its menus differ from
  the ones the presses were recorded on. Push a photo and watch the TV: the
  step where it goes wrong is the one to change in `IMPORT_STEPS`
  (`system/framedrive-usb`). Turn the setting off meanwhile.
- **"the TV did not start reading the drive"**: the TV was off, or the cable is
  in a port that only charges. The photos stay in **New photos**; push again.
- **"The TV is not listening to the Pi's keyboard"**: the TV accepted the drive
  but not the keyboard that comes with it. This TV cannot be driven this way.
- **The page still says only that the buttons were pressed**, with
  `FRAMEDRIVE_TV_ADDRESS` set: the TV did not answer at that address. Look for
  "TV not asked" in the log, and check the address from the Pi with
  `curl http://ADDRESS:8001/api/v2/`.

The page on the TV screen:

```sh
journalctl -u framedrive-kiosk -u framedrive-remote -e
sudo systemctl stop framedrive-remote && sudo framedrive-remote watch   # print what the remote sends; Ctrl-C, then start it again
```

- **Nothing on the HDMI input**: check `journalctl -u framedrive-kiosk`. The
  screen is retried every ten seconds, so plugging the cable in later is fine.
- **The page shows but the remote does nothing**: turn on Anynet+ (HDMI-CEC) in
  the TV's settings, then look at what `framedrive-remote watch` prints while
  you press buttons. Lines starting `>>` are messages from the TV; none at all
  means the TV is not sending any.
- **To get the text login back on the screen**: `sudo systemctl stop framedrive-kiosk`.

## Licence

MIT. See [LICENSE](LICENSE).
