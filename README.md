# FrameDrive

Puts a Raspberry Pi behind a Samsung Frame TV as a small appliance you steer
with the TV's own remote: an art store for the TV's Art Mode, a live map of
your buses, and the weather. The Pi shows its page on one of the TV's HDMI
inputs, and puts pictures into Art Mode over your home network.

```
            TV remote ──HDMI-CEC──▶┐
   TV ◀──HDMI cable── the page, full-screen, drawn by the Pi
   TV ◀──home network── pictures for Art Mode: added, shown, removed
phone / laptop ──Wi-Fi──▶ the same page in a browser
```

| Screen | What it is |
|---|---|
| **Art** | Two halves. **My art** is your library on the Pi, sorted into collections: the one you put on the TV is what Art Mode has, and you can swap it for another. Pictures that reached the TV some other way are listed under it, to show or remove. **Explore** finds pictures to add in open collections: museums, Wikimedia, NASA and more |
| **Videos** | Your own video library's channels, like YouTube without the rest of YouTube: a channel's videos in the order you chose, its playlists, carry on where you stopped, and the next one plays by itself |
| **Weather** | Now, the next day, the week, a radar loop, any official alert in force, and inside from the thermostat |
| **Transit** | A map of the buses on your routes, and when the next ones reach your stops |
| **Traffic** | The roads coloured by how fast they are moving, at three scales, with your city's road closures marked |
| **Flights** | The aircraft in the sky around home on a map, the ones coming this way listed nearest first, with airline, aircraft, route and altitude |
| **Places** | Your favourite shops and cafés: open or closed now, and a jump to a web search that shows how busy each is |
| **Pi** | The Pi's own temperature, load, memory and Wi-Fi signal, now and as graphs |

## Status

A personal project, shared as is. It runs on a Raspberry Pi 4 and has been
used with one Samsung Frame (a 2024 model). Checked there: the page on the TV
screen following the remote, and adding, listing, showing and removing Art
Mode pictures over the network. Other TVs and model years are untested.

Earlier versions made the Pi a USB memory stick for the TV. That is gone:
the TV now gets its pictures over the network, and the Pi needs no USB cable
to it. The last version that worked that way is commit `0168035`.

Not affiliated with or endorsed by Samsung or Raspberry Pi; pictures you add
from the collections in Explore keep their own licences.

## Security

FrameDrive is meant for a home network you trust, and nothing else.

- The web page has **no login by default**. Anyone on your network can add or
  delete photos, change what the TV shows, and shut down the Pi.
  `FRAMEDRIVE_PASSWORD` adds a password, but the page is plain HTTP, so the
  password crosses your network unencrypted.
- The page on the TV screen never asks for the password: whoever holds the
  remote can do everything the page can.
- **Never expose it to the internet** (no port forwarding).
- The Pi talks to the TV through Samsung's unencrypted, undocumented Art Mode
  service, which on the TV this was written against asks for no pairing.
- `card/prepare-card.sh` creates a `pi` user with password SSH login and full
  admin rights. Choose a real password.
- The code has had no independent security review.

## On the TV screen

Connect the Pi's HDMI port to the TV and the Pi shows its page full-screen
from the moment it starts. Choose the Pi in the TV's list of sources (it calls
itself **FrameDrive**) and use the TV's remote:

| Remote | Does |
|---|---|
| Arrows | Move the highlight |
| OK | Press what is highlighted. On a picture: open it; on the picture inside the crop screen: start and stop moving it with the arrows |
| Return / Exit | Step back: close what is open, then up to the tabs, then to My art |

Down with nothing further below scrolls the page, and Up scrolls back. The
header on the TV carries a clock.

This works through HDMI-CEC, which Samsung calls **Anynet+**; it must be on in
the TV's settings (it usually is). A USB keyboard plugged into the Pi works the
same way. The same page opens in any browser on your network, which is how
photos of your own get onto the Pi; Settings on the TV shows the address.

The HDMI picture is ordinary TV, not Art Mode: Buses and Weather are screens
to switch to and look at. Art Mode pictures are what the **Art** tab is
for.

Leave the page on screen for 5 minutes without pressing the remote and the
Pi puts the TV back into Art Mode (over the network, so it needs
`FRAMEDRIVE_TV_ADDRESS`; `FRAMEDRIVE_IDLE_MINUTES` changes the wait, `0` turns
it off). The Pi knows its page is on screen from the remote's presses and
from the TV's input changes over HDMI-CEC. If it can't tell, it leaves the TV
alone.

It needs a Pi with about 1 GB of memory (a Pi 4 or 5; not a Pi Zero), about
1 GB of space on the SD card for the browser (use a 16 GB card or larger), and
on a Pi 4 or 5 a micro-HDMI cable. Without it (`FRAMEDRIVE_SCREEN=off`, or on
a small Pi) everything still works from a browser on your network.

## Pictures for Art Mode

Set `FRAMEDRIVE_TV_ADDRESS` to the TV's address on your network (give the TV a
fixed address in your router). From then on the Pi keeps the TV holding the
pictures of one **collection** in **My art**, the one marked *on the TV*:

- Your pictures are sorted into collections, named groups you make with
  **New collection** and can **Rename**. On the TV the name is typed with the
  on-screen keyboard, which suggests names (rooms, seasons, kinds of picture,
  your past searches, and completions as in Explore's search). A picture can be
  in any number of them. **All** shows every
  picture, and marks the ones not on the TV.
- **Put on the TV**, on a collection, swaps it in: the pictures not in it are
  taken off the TV and the ones in it are sent. Sending takes about 3 seconds a
  picture, and the TV gives each picture sent a new number: FrameDrive stops
  sending at 9,900 (what the TV does past 9,999 is unknown), and the question
  before a swap says how many are left.
- In a picture's own screen, **In collections** puts it in or takes it out of
  each one. Taking a picture out of the collection on the TV takes it off the
  TV but keeps it on the Pi. With a mouse, tick several and use **Add** or
  **Take out of**.
- A picture you add goes into the collection you are looking at, or, from
  **All**, into the one on the TV, and is sent to the TV if that is where it is,
  a few seconds each. It appears in **My Photos** in Art Mode with no mat.
- A picture you delete is removed from the TV. One you crop again is replaced.
- The first time, every picture there is goes into one collection, on the TV.
  They are kept in `collections.json` in the data folder; if that file cannot
  be read, the TV is left as it is and the page says why.
- If the TV is off, the changes wait until it is on.
- **Show on the TV** makes Art Mode choose a picture.
- `FRAMEDRIVE_TV_WHITE` tones pictures down for the TV, for example
  `217,192,160`: pure white is sent as that colour and every other colour is
  scaled with it, so the TV's copy is dimmer and warmer than your original
  (which stays as it is). A TV's white is far bluer than paper under warm
  lamps, which is much of why white areas seem to glow. Changing it sends
  every picture again. On one 2024 Frame, `217,192,160` with the TV's Art
  Mode brightness at 2 and colour tone at its warmest (+5) looked most like
  a print in the evening; tune it by eye, as it depends on your room's light.
- Under your own pictures, **Only on the TV** lists what the TV holds from
  elsewhere, such as a phone or a USB stick, with previews, and can show or
  remove any of them. The picture Art Mode has chosen is marked.

### Colour tone that follows the room's light (optional)

A print takes on the colour of the light in the room; a TV's white does not.
With a Canon camera running [CHDK](https://chdk.fandom.com/) plugged into the
Pi by USB, `framedrive-roomlight` sets the TV's Art Mode colour tone from the
room's light: cooler in daylight, warmer under lamps.

- Plug the camera in and turn it on (CHDK starting with it, from a locked
  card). Within seconds the Pi switches it to shooting mode, zooms it fully in,
  focuses at infinity so the wall is a blur, fixes its white balance at
  Daylight and turns its screen off. Point it at a wall lit like the TV's.
- Every ten seconds it averages the live view's blue/red ratio (in linear
  light): near 1 in daylight, much lower under warm lamps. No picture is kept.
  The TV follows the middle of the last three readings, so it changes about
  half a minute after the light does.
- `FRAMEDRIVE_ROOM_TONE` maps readings to tones, as `reading:tone` pairs, for
  example `0.25:0,0.70:-3`. To find yours, set the TV by eye in two different
  lights and read the camera's numbers with
  `journalctl -u framedrive-roomlight`. Empty: readings are only logged.
- Unplug the camera, or turn it off, and the TV keeps its last tone.
- It needs `chdkptp` built into `/opt/chdkptp` (the `chdkptp` program and its
  `lua` folder); the service does not start without it. Tested with a
  PowerShot SX240 HS.

Know what this rests on:

- **An unofficial service.** It is the one Samsung's own phone app uses, on
  port 8001. It may differ or be missing on other models, and Samsung has
  changed it between model years.
- **Every picture added is a write to the TV's storage**, which is soldered in
  and wears with writing. Adding art is occasional, so this is small; it is the
  reason the Buses and Weather screens are drawn on the Pi's own HDMI picture
  and never stored on the TV.
- **Picture numbers.** The TV numbers its pictures and never hands a number out
  twice. One TV was seen to give a new picture the number of an existing one,
  which was then gone. So the Pi checks that every picture it sends gets a
  number above all the others, and stops sending if one does not (restart
  `framedrive-web` to try again). It also stops at number 9900: nobody here
  has seen what the TV does when four digits run out.
- **Pictures an earlier version put on the TV by USB** are not sent again.
  The Pi finds which TV picture each one is by comparing the TV's small
  previews with your photos (once, while the TV is on), and from then on
  treats it like any other. It goes by a clear match only: a photo nearly the
  same as two TV pictures is left as it is, and one clearly not on the TV any
  more is sent again.

## Buses

A map around your stops: the streets, the routes that call at the stops you
name in colour (side by side where they share a street), every bus on those
routes with the place it is heading for, and the next arrivals at each stop.
It redraws every 20 seconds while you are looking at it.

Set in `/etc/framedrive.conf`:

- `FRAMEDRIVE_BUS_GTFS`, `FRAMEDRIVE_BUS_VEHICLES` and `FRAMEDRIVE_BUS_ARRIVALS`:
  your transit agency's timetable (a GTFS zip) and its live vehicle-position
  and trip-update feeds (GTFS-realtime). Agencies list these on an "open data"
  or "developers" page. Feeds that need a key in a header are not supported.
- `FRAMEDRIVE_BUS_STOPS`, the numbers of the stops you use, for example
  `1234,1240,2051`.
- Optionally `FRAMEDRIVE_BUS_HOME`, as `latitude,longitude`, to centre the map
  there and mark it. Home can also be chosen on the **Settings** screen, by moving
  a map until its cross is on the house (it is kept in `home.json` in the data
  folder, wins over this setting, and is also home on the flights map and each
  place's map). Saving it restarts FrameDrive.

Positions and arrival times are the agency's own. The map carries the time of
its data, and if the feed goes quiet it says so instead of leaving old buses
on the map. Streets come from OpenStreetMap, asked for once, for an area
rounded out to about five kilometres so the request does not say where on the
map you live; `FRAMEDRIVE_BUS_STREETS=off` leaves them out.

## Weather

Set `FRAMEDRIVE_WEATHER_PLACE` to the latitude and longitude of your town and
`FRAMEDRIVE_WEATHER_NAME` to what to call it. The forecast comes from
[Open-Meteo](https://open-meteo.com), which needs no account. Only a rounded
position is sent, one decimal of latitude and longitude: about ten kilometres.

In Canada the screen also shows, from Environment and Climate Change Canada's
public servers:

- **Radar**: the last hour or so of the national composite, a frame every six
  minutes, played over a map of your region. The rain layer above freezing,
  the snow layer below.
- **Alerts**: any warning, watch or advisory in force for the place, at the
  top of the screen (press OK on one to read it) and as a dot on the Weather
  tab from every other screen.

Both are asked for a box several hundred kilometres across, centred on the
nearest whole degree; which alerts cover your town is worked out on the Pi.
The map under the radar is drawn from Natural Earth's public-domain outlines,
fetched once. `FRAMEDRIVE_RADAR_URL=off` and `FRAMEDRIVE_ALERTS_URL=off` turn
them off.

### Inside, from the thermostat

A card at the end of the week shows what the house's thermostat reports: the
temperature it reads, what it is set to, whether it is heating or cooling right
now, humidity, each remote sensor's temperature and whether someone is in that
room, and how long the heat (or cooling) has been on today. The minutes on are
counted from the thermostat's own "heating now" state; after a restart the card
says from when it has been counting.

The Pi does not talk to the thermostat. Another computer in the house that
does (a Home Assistant server, say) sends the readings here: put its address in
`FRAMEDRIVE_THERMOSTAT_FROM`, and have it POST JSON (`Content-Type:
application/json`) to `/api/thermostat` about once a minute and whenever
something changes. Nothing is accepted from any other address. The fields, any
of them null or left out as long as there is a `temp` or a `state`: `temp`,
`target`, `heat_at`, `cool_at`, `humidity`, `state` (`idle`, `heating`,
`cooling`), `mode` (`off`, `heat`, `cool`, `auto`), `units` (`C`, `F`),
`comfort`, `message`, `occupied`, and `rooms`, a list of `name`, `temp`,
`occupied`, `battery_low`. The time is stamped on arrival; after 10 minutes
without one, a reading is no longer shown. If FrameDrive has a password, the
sender has to give it. `GET /api/thermostat` gives the latest reading back, with
today's minutes.

## What the TV is doing, for other computers

`GET /api/tv` says what the TV is doing, as of the Pi's last look (every 20
seconds): `mode` is `off`, `art` (Art Mode), `pi` (this page on screen),
`watching` (anything else: an app, another input) or `unknown`; `on` and
`art_mode` say the same as yes/no; `picture` and `title` name the FrameDrive
picture on screen in Art Mode (null for the TV's own art); `looked` is when (Unix
time). Nothing on the TV has to be paired or switched on for this: the Pi
already watches the TV to keep its pictures in step. Home Assistant reads it.

## Traffic

How fast the roads are moving, on FrameDrive's own map at three scales:
**Region**, **City** and **Closer**. The roads are OpenStreetMap's, drawn like
the bus map; the traffic is TomTom's, laid on top: green is moving freely,
yellow, orange and red are slower. It redraws every two minutes while you are
looking at it.

It needs a TomTom key in `FRAMEDRIVE_TOMTOM_KEY`: free from
developer.tomtom.com with no card, with the Traffic API on the key. Without
one the roads are drawn with no traffic. The map is centred on
`FRAMEDRIVE_TRAFFIC_PLACE` (`latitude,longitude`; the weather place if unset),
rounded to a tenth of a degree. The traffic asked of TomTom is always the same
two blocks around that point, one for the region and one for the city; the
closest view is cut out of the city block on the Pi, around the middle of your
bus stops if you have set any. So TomTom learns the city, and nothing closer.

### Road closures

If your city or region publishes its road closures as an ArcGIS layer, the
maps can show them. Put the layers' addresses in `FRAMEDRIVE_CLOSURES`, in
quotes and separated by spaces, and who to credit in
`FRAMEDRIVE_CLOSURES_CREDIT`. In `/etc/framedrive.conf`, with your own city's
addresses in place of these made-up ones:

```
FRAMEDRIVE_CLOSURES="https://services.arcgis.com/EXAMPLE/arcgis/rest/services/Road_Closures/FeatureServer/0 https://maps.example.org/arcgis/rest/services/OpenData/MapServer/24"
FRAMEDRIVE_CLOSURES_CREDIT="Closures: City of Example"
```

A layer's address ends in `FeatureServer/` or `MapServer/` and a number; your
city's open data site lists it on the dataset's page. Add as many as you like:
a city's and its region's, current closures and coming ones.

A road closed now gets a pale line and a filled mark; one with lanes reduced,
a thin line and a ring; one yet to begin, a grey mark. On the City and Closer
maps a panel names the five nearest closed roads, with the day each ends or
begins. The Region map shows only the roads closed now. Closed sidewalks and
boulevards are left out. The lists are read every ten minutes, each one whole,
so the publisher learns nothing about where you are.

The layers are read by these field names: `STREET_NAME`, `STREET_FROM`,
`STREET_TO`, `DATE_FROM`, `DATE_TO`, `STATUS`, `CLOSURE_TYPE` and `REASON`. A
layer that names its fields differently will show nothing.

## Flights

Every aircraft in the sky around home, on the same map look as the others: main
roads, runways, airport codes, and a plane drawn pointing the way it is flying,
with its callsign, height and a trail of where it has been since you started
looking. A list names the nearest few: first the ones coming this way (flying
within 45° of straight at home), then the ones moving away, each with its
distance, height, whether it is climbing or descending, and, when known, the
airline, the aircraft and where it is flying from and to. It redraws every 12
seconds while you are looking at it.

Positions are the planes' own ADS-B broadcasts, picked up by volunteers'
receivers and served free, with no account, by [adsb.lol](https://adsb.lol)
(and [adsb.fi](https://adsb.fi) if that does not answer). Only the weather
place, rounded to a tenth of a degree (about ten kilometres), is sent. The
airline, aircraft and route come from [adsbdb](https://www.adsbdb.com), asked
by the plane's own code and callsign, and kept. A route is on file for a
callsign, not measured, so it is left off when the plane is nowhere near
the line between the two airports. A plane that does not broadcast ADS-B (some
military and older light aircraft) is missing.

`FRAMEDRIVE_PLANES` can point at a receiver of your own instead: a USB radio
dongle and an antenna on the Pi running `readsb`, which serves the same data at
an address like `http://localhost/tar1090/data/aircraft.json`. Then nothing
about the planes comes from outside the house. `off` removes the screen.

## Sky

What can be seen from home, judged for a city sky where only the brightest
stars get through: the Moon and its phase, the planets, the bright stars, a
few star patterns that are easy to find (the Big Dipper, Orion, Cassiopeia,
the Summer Triangle and others, drawn as lines) and a handful of clusters
that show in binoculars. Each is listed with where to look ("in the SSE, 47°
up"), and all of them are drawn on a chart of the whole sky as seen looking
straight up. **Earlier**, **Later** and **Tonight** step the chart to another
hour.

Beside it are the International Space Station's passes over the next five
days that can be seen: only those where the station is lit by the Sun, at
least 10° up, while the sky here is dark. Pressing OK on one shows the sky at
that moment with the station's path across it. The screen also shows when it
gets dark, and, for the next 24 hours, the forecast's cloud cover.

It uses the weather's place and needs no setting of its own. Positions are
worked out on the Pi with [Skyfield](https://rhodesmill.org/skyfield/), so the
place is not sent anywhere for it. The Pi fetches NASA JPL's DE421 table of the
planets once (17 MB, into `sky/` in the data folder) and the station's orbit
from [CelesTrak](https://celestrak.org) twice a day; if the orbit cannot be
fetched for a week, the passes are no longer shown because they would be
minutes out. `FRAMEDRIVE_ISS_URL` changes where the orbit comes from.

## Places

A board of the places you care about, each marked open or closed by the Pi's
own clock, with today's hours and when it next opens or closes. You enter the
hours yourself, from a browser, one place to a line:

```
Corner Bakery | Mon-Fri 7am-5pm; Sat 8am-2pm; Sun closed
Late Bar | Tue-Sun 5pm-2am
```

Nothing is looked up, so hours that change have to be corrected there; each
tile shows when its hours were last entered.

With a Google key in `FRAMEDRIVE_GOOGLE_KEY` (a Google Maps Platform key with
*Places API (New)* enabled; Google requires a billing account to issue one),
the hours come from Google instead: each place is found once, then its hours
and address are fetched once a day, including holiday hours for the coming
week. The hours you typed remain the fallback. Looking up hours is a billed
request with 1,000 free a month, so FrameDrive counts them and stops at 900.
Google's service has nothing on how busy a place is. Pressing OK on a place opens a web
search for it (its name plus `FRAMEDRIVE_PLACES_NEAR`, or the weather name),
because the search engine shows what this cannot: how busy the place is right
now. On the TV the remote's Return comes back. A third part on a line, after
another `|`, replaces the search words, or is opened as is if it is a web
address. `FRAMEDRIVE_PLACES_SEARCH` changes the search engine.

## Videos

The channels of a video library on your own network, played full-screen on the
TV with the remote: OK pauses, left and right skip ten seconds, Return stops.
A channel's videos are in the order chosen in the library, with its playlists as
chips above them. Where each video was stopped is kept on the Pi, and the home
screen starts with those to carry on watching. At the end of a video the next one
starts after ten seconds, and the library is told it was watched. While a video
plays, the TV does not go back to Art Mode.

The library is tv-downloader, a separate app on a home server that downloads the videos a parent picks and lists
only those a parent has checked and put on the TV. Set `FRAMEDRIVE_VIDEOS` to its
player address (its `/player/` path); the Pi passes the pictures and videos on to
the page, so a phone or computer can watch them too. If the library's https
address is signed by your own certificate authority, put its certificate on the
Pi and name the file in `FRAMEDRIVE_VIDEOS_CA`. With no address the Videos tab
is not shown.

Sound goes to the TV over HDMI (`FRAMEDRIVE_SOUND`, in the kiosk's environment,
names another ALSA device).

## Pi

The Pi's temperature, how busy its processor is, its memory, its Wi-Fi
signal (in dBm, with bars) and whether its power supply is sagging, with
graphs over an hour, six hours, a day or a week. A reading is taken every ten seconds; a week of one-a-minute readings
is kept on the SD card. Everything shown is measured by the Pi itself.

## Staying on the network

A Pi on Wi-Fi behind a TV is hard to reach when it drops off, so
`framedrive-netwatch` checks once a minute that the router answers. While it
does not, it reconnects the Wi-Fi (after 2 minutes), reloads the Wi-Fi driver
(after 6) and restarts the Pi (after 15, and at most once every six hours, so
a router that is simply off never becomes a Pi that restarts forever). If
the Pi starts with no saved Wi-Fi connection at all, as a power cut while the
system was saving them once caused, it rebuilds the connection from the
card's `network-config`.

The installer also turns off Wi-Fi power saving, keeps the system journal
across restarts (up to 50 MB), and arms the Pi's hardware watchdog, which
restarts a Pi that freezes completely. What happened and when is in
`journalctl -u framedrive-netwatch`, with the signal level at each change.

## Install

Any Raspberry Pi with Wi-Fi or Ethernet works for the web page; the page on
the TV screen wants a Pi 4 or 5. On the Pi, with Raspberry Pi OS Lite
(Bookworm or newer) on your network:

```sh
# from your Mac, in this folder
scp -r . pi@raspberrypi.local:framedrive

# on the Pi
cd framedrive
sudo ./install.sh
```

Then open `http://raspberrypi.local` (or the address the installer prints),
connect the HDMI cable, and put the TV's address in `/etc/framedrive.conf`.

Re-running `install.sh` upgrades the code and keeps photos and settings. Coming
from a version that was a USB drive, it removes the drive parts, and the USB
cable to the TV can be unplugged.

### Pushing code changes to a running Pi

```sh
./deploy.sh                    # sends this folder to pi@framedrive.local
./deploy.sh pi@192.168.1.50    # or name the Pi yourself
```

It copies the code over SSH, re-runs the installer, and checks that what the
Pi is running matches this folder. It takes about ten seconds and keeps photos
and settings. It asks for the Pi's password once. The page on the TV reloads
itself after a push.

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

- **Add photos**: from a browser, with the button or drag and drop. Each photo
  is rotated upright, converted to sRGB, and saved as a baseline JPEG.
- **No mat needed**: every photo is cropped and resampled to exactly the TV's
  resolution (3840×2160 unless you change it), so it fills the screen. *New
  pictures* chooses the starting point: **Fill the screen** crops the edges;
  **Show the whole picture** keeps everything and bakes bars of a colour you
  choose into the image. The eyedropper next to the colour picks it from the
  picture itself (with a mouse or touch, not on the TV).
- **Adjust the crop**: open any photo. The box in the editor has the TV's
  proportions and shows exactly what the TV will show. Move and zoom, then
  **Save**. You can change it again at any time without losing quality,
  because the Pi keeps the original and re-renders from it. The editor warns
  when a crop is zoomed in so far that it will look soft.
- **Delete**: tick photos, then Delete; or open a photo and press Delete there.
  It is removed from the Pi, from every collection, and from the TV.
- **Settings**: how new pictures are fitted to the screen, and **Shut down /
  Restart**. Use Shut down before unplugging the Pi; cutting power while it is
  running can damage the SD card.

## Explore: finding pictures online

**Explore**, in the Art tab, searches open collections and adds pictures to *My art*.
Open a result to see it in the crop editor, choose what the TV will show, and
press **Add to my art**; or press **Add** on a tile to take it with the
*New pictures* setting. It goes into the collection open in My art (or the
one on the TV) like any other photo.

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
| Getty Museum | Open-content (CC0) works from the J. Paul Getty Museum | | Full original up to 90 megapixels, scaled down to that beyond it |
| National Gallery of Art | Open-access works from the National Gallery in Washington. The first search downloads the gallery's published catalogue (about 175 MB) and keeps an index of it, refreshed monthly. | Paintings | 4096 px on the long side (their server's limit) |
| Smithsonian | CC0 works from the Smithsonian's art museums: American Art, Cooper Hewitt, the Freer and Sackler, the Hirshhorn, the Portrait Gallery, African Art. Needs a free key in `FRAMEDRIVE_SMITHSONIAN_KEY` from [api.data.gov](https://api.data.gov/signup/); without one a shared demo key allows only a few searches an hour. | | Full original |


A collection with feeds shows one as soon as you select it, with no search
needed; type in the search box to search instead, and clear it to go back.
*Landscape only* hides portrait pictures where the size is known.

On the TV the search box opens an on-screen keyboard. Beside it are your
recent searches (kept in that browser) or starter ideas, and, as you type,
ways to finish the words. Those come from DuckDuckGo's suggestions, or
Wikipedia's titles if DuckDuckGo does not answer, so what you type in the
search box is sent to them as you type.

The Pi only downloads from these collections' own servers. To add a
collection, add `search` and `resolve` functions (and optionally feeds) to
`app/sources.py` and list its image host in `DOWNLOAD_HOSTS`.

## Settings

In `/etc/framedrive.conf`. After editing: `sudo systemctl restart framedrive-web`.

| Setting | Meaning |
|---|---|
| `FRAMEDRIVE_DISPLAY` | The TV panel's resolution, `3840x2160` by default. Every photo is rendered to exactly this size. |
| `FRAMEDRIVE_PORT` | Port for the web page, 80 by default. |
| `FRAMEDRIVE_PASSWORD` | Optional password for the web page; any username. Sent unencrypted over your network. Not asked for on the TV screen. |
| `FRAMEDRIVE_SCREEN` | `on` or `off`: show the page on the TV screen over HDMI. Run `sudo ./install.sh` again after changing it. |
| `FRAMEDRIVE_TV_ADDRESS` | The TV's address on your network, for [Art Mode pictures](#pictures-for-art-mode). Empty: the Pi never contacts the TV. |
| `FRAMEDRIVE_IDLE_MINUTES` | Minutes the Pi's page may sit on screen untouched before the TV goes back to Art Mode, 5 by default (a playing video counts as a touch). `0`: never. |
| `FRAMEDRIVE_VIDEOS`, `FRAMEDRIVE_VIDEOS_CA` | A video library's player address for [Videos](#videos), and the certificate authority its https address is signed by, if the Pi does not trust it already. Empty: no Videos tab. |
| `FRAMEDRIVE_BUS_STOPS`, `FRAMEDRIVE_BUS_GTFS`, `FRAMEDRIVE_BUS_VEHICLES`, `FRAMEDRIVE_BUS_ARRIVALS` | Your stops and your transit agency's data, for [Buses](#buses). Empty stops: off. |
| `FRAMEDRIVE_BUS_HOME`, `FRAMEDRIVE_BUS_WIDTH_KM`, `FRAMEDRIVE_BUS_THEME`, `FRAMEDRIVE_BUS_STREETS` | Optional: where the bus map is centred, how many kilometres wide it is (8), `dark` or `light`, and `off` for no streets. |
| `FRAMEDRIVE_WEATHER_PLACE`, `FRAMEDRIVE_WEATHER_NAME` | Your town's `latitude,longitude` and its name, for [Weather](#weather). Empty: off. |
| `FRAMEDRIVE_WEATHER_URL` | Optional: another Open-Meteo-compatible forecast server. |
| `FRAMEDRIVE_RADAR_URL`, `FRAMEDRIVE_ALERTS_URL` | `off` to leave the radar or the alerts out of the Weather screen. |
| `FRAMEDRIVE_GOOGLE_KEY` | Optional Google key for the [Places](#places) screen's hours. Empty: only the hours you type in. |
| `FRAMEDRIVE_PLACES_NEAR` | Optional words added to a place's name when searching for it, such as your town. The weather name if unset. |
| `FRAMEDRIVE_PLACES_SEARCH` | Optional: the search address a place's name is added to, `https://www.google.com/search?q=` by default. |
| `FRAMEDRIVE_SMITHSONIAN_KEY` | Optional free api.data.gov key for the Smithsonian in [Explore](#explore-finding-pictures-online). Empty: a shared demo key, a few searches an hour. |
| `FRAMEDRIVE_TOMTOM_KEY`, `FRAMEDRIVE_TRAFFIC_PLACE` | A TomTom key for the [Traffic](#traffic) colours, and optionally the `latitude,longitude` its maps are centred on (the weather place if unset). |
| `FRAMEDRIVE_PLANES`, `FRAMEDRIVE_PLANES_WIDTH_KM` | Where [Flights](#flights) come from: empty for the free public feeds, `off`, or another feed's address (with `{lat}`, `{lon}` and `{nm}` in it, or your own receiver's `aircraft.json`); and how many kilometres wide the map is (90). |
| `FRAMEDRIVE_THERMOSTAT_FROM` | The one address that may send thermostat readings ([Inside](#inside-from-the-thermostat)); empty for none. |
| `FRAMEDRIVE_CLOSURES`, `FRAMEDRIVE_CLOSURES_CREDIT` | The addresses of your city's [road closure](#road-closures) layers, separated by spaces, and the credit to print for them. Empty: no closures on the maps. |

## How it is put together

| Piece | Runs as | Job |
|---|---|---|
| `framedrive-web.service` → `/opt/framedrive/framedrive_web.py` | `framedrive` (unprivileged, sandboxed) | The page and the library in `/var/lib/framedrive`: `masters/` (originals), `photos/` (display-sized, what the TV gets), `meta/` (each photo's crop) |
| `tvart.py`, `frametv.py` (in the web process) | | Keep the TV's My Photos holding the collection on the TV, list and remove what the TV holds |
| `albums.py` | | The collections, in `collections.json` in the data folder |
| `sources.py` | | The collections in Explore |
| `buses.py`, `transit.py` | | Fetch the timetable and live feeds, draw the bus map |
| `weather.py`, `radar.py` | | Fetch the forecast and the alerts; draw the radar's map and fetch its frames |
| `traffic.py`, `closures.py` | | Draw the traffic maps, fetch TomTom's traffic tiles and the city's road closures for them |
| `ecobee.py` | | Take the thermostat readings sent to the Pi, count today's heating and cooling |
| `health.py` | | Read the Pi's own sensors and Wi-Fi signal and keep their history in `health.csv` |
| `places.py` | | Your places and their hours, in `places.json` in the data folder |
| `planes.py` | | Fetch the planes around home and who they are, draw their map |
| `sky.py` | | Work out what is up and the space station's passes, from the weather's place |
| `framedrive-power.path` → `framedrive-power` | root | Shuts down or restarts the Pi when the page asks |
| `framedrive-netwatch.service` → `framedrive-netwatch` | root | Brings the Pi back onto the network when it drops off (see [Staying on the network](#staying-on-the-network)) |
| `framedrive-kiosk.service` → `cage` → `framedrive-kiosk` → Chromium | `framedrive-kiosk` (unprivileged) | Shows the page full-screen on HDMI, at 1080p, from boot. Takes the place of the text login on the first console |
| `framedrive-remote.service` → `framedrive-remote` → `cec-client` | root | Turns the TV remote's buttons (HDMI-CEC) into key presses on a virtual keyboard |

The page on the TV is the ordinary page opened with `?tv`, which makes it
larger, always dark, and steered by arrow keys.

## Troubleshooting

```sh
journalctl -u framedrive-web -e         # lines starting "tv:", "buses:" and "weather:" say what went wrong
curl http://TV-ADDRESS:8001/api/v2/     # from the Pi: does the TV answer, and is its PowerState "on"?
```

- **"Can't reach the TV" / "TV is off"**: the TV only answers while it is on
  (showing a picture or Art Mode). Check the address; give the TV a fixed one.
- **"Stopped sending"**: see *Picture numbers* under
  [Pictures for Art Mode](#pictures-for-art-mode).
- **The bus map has no streets**: the street server did not answer; it is
  asked again within the hour.
- **The Pi dropped off the network**: once it is back,
  `journalctl -u framedrive-netwatch` says when, what was tried, and the
  signal level at the time.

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
- **The TV leaves Art Mode and switches to the Pi by itself**: a Pi announces
  itself to the TV whenever it starts. The installer turns that off with
  `hdmi_ignore_cec_init=1` in `/boot/firmware/config.txt`; it takes effect from
  the Pi's next start.
- **To get the text login back on the screen**: `sudo systemctl stop framedrive-kiosk`.

## Licence

MIT. See [LICENSE](LICENSE).
