# NOTORYX Ops user guide

## Install

### Raspberry Pi (or any Debian-based Linux)

1. Download `notoryx-ops-<version>-pi.tar.gz` and unpack it on the Pi.
2. In that folder run `sudo ./install.sh`. It installs the station as a service called `notoryx-ops`.
3. Edit `/etc/notoryx-ops/config.toml` to set your radio, then `sudo systemctl restart notoryx-ops`.
4. Open `http://127.0.0.1:8484` on the Pi. To open it from another computer, set `host = "0.0.0.0"` and an `admin_token` first.

Logs: `journalctl -u notoryx-ops -f`

#### Desk or wall screen (kiosk)

With a touchscreen on the Pi, the station can run its own screen with no computer:

1. After `install.sh`, run `./kiosk.sh` as the user who signs in to the desktop (not with sudo).
2. Restart the Pi. Chromium opens `http://127.0.0.1:8484/kiosk` full screen: the live map with a big status bar (radio, battery, packets a minute, nodes today, alerts, clock).
3. Turn off **Screen Blanking** in Raspberry Pi Configuration › Display. The kiosk dims itself at night instead; tap to wake it. **Menu** sets dimming to at night, always or never, and goes back to the full dashboard.
4. Left alone for 2 minutes, the screen goes back to the live map.

`./kiosk.sh --remove` takes it out again. Any browser can open `/kiosk` too.

### Mac

1. Install Python 3.10 or newer from python.org if you don't have it.
2. Download `notoryx-ops-<version>-mac.zip`, unzip it and move **NOTORYX Ops** to Applications.
3. The app isn't signed yet: the first time, right-click it and choose **Open**.
4. It sets itself up on first launch (about a minute), starts the station and shows the dashboard in its own window. Closing the window keeps the station running; click the Dock icon to bring it back. **Quit** (Cmd-Q) stops the station. **Stop station** on the Station page stops it too and offers to start it again.
5. The NOTORYX Ops menu has Edit Settings, Show Station Log and Start or Restart Station. The Go menu jumps to each page (Cmd-1 to Cmd-9), and View has zoom, reload and Open in Browser.

Settings: `~/Library/Application Support/NOTORYX Ops/config.toml`. Log: `station.log` in the same folder.

### Docker

1. Download `notoryx-ops-<version>-docker.zip` and unzip it.
2. Run `docker compose up -d` in that folder.
3. Settings are in `data/config.toml`. Because requests come from the Docker network, set an `admin_token` to make changes from the dashboard.

## Settings

Open **Settings** in the sidebar (Cmd-, in the Mac app). It has the look and distance units, the radio (with **Find ports** for USB and **Scan** for Bluetooth), channels, fleet checks, alerts (with **Send a test alert**), MQTT brokers, station and access. **Save** applies changes right away; only the listen address and port wait for a restart. Passwords, tokens and webhook links are never shown again after saving.

Everything is stored in a settings file you can also edit by hand. The main parts:

| Section | What to set |
|---|---|
| `[station]` | Name, web port, `host`, `admin_token`, how long to keep packets, `stale_after_hours` (0 = off, 1, 6, 24, 72 or 168) |
| `[radio]` | `transport` = `serial`, `ble`, `tcp` or `none`, plus the port, Bluetooth address or TCP host |
| `[channels]` | Channel keys to decrypt: `"public"`, `"#hashtag"` or `"Name=32 hex digits"` |
| `[fleet]` | Poll interval (minimum 5 minutes), spacing between repeaters, quiet hours, low battery volts, expected firmware |
| `[alerts]` | Discord webhook URL, generic webhook URL and its signing secret |
| `[[mqtt]]` | One block per broker that carries observer packets |
| `[integrations]` | Public map, metrics token, and the two sharing switches `stats_push` and `network_share` (both `false` until you turn them on) |

Restart the station after editing the file by hand.

### Distance units

**Look and units → Distances** switches every page between **Kilometres and metres** and **Miles and feet**: range rings, Coverage hex sizes, radii, heights and areas, link lengths, survey accuracy and the public map's position detail. Heights you type are converted to metres for the station. The choice is saved in this browser; until you pick one, browsers set to the United States start in miles.

### Stale and ignored nodes

**Mark nodes stale after** (Off, 1 h, 6 h, 24 h, 3 days or 7 days; default 24 h) labels any node or observer not heard for that long as **stale · age** with a clock icon, and fades it on the Live map. A node never heard yet is never stale, and neither is one whose time can't be trusted (0, before 2020, or more than a day ahead, as from a radio whose clock was never set): it shows "unknown" instead of an age. The fleet's own **Quiet after** alert is separate and unchanged.

**Ignore** a node from the Nodes page, its Live map popup, a packet's detail or the Analytics advert table. Ignored nodes are hidden from the map, node and packet lists and analytics, and never raise alerts; any open alerts about one are cleared. Their packets are still stored. The **Ignored nodes** card in Settings lists them with **Show again**. Ignoring needs the admin token like any other change. Only packets that carry a node's full key (adverts) can be tied to it; other packets name their sender by one byte, which several nodes can share, so those stay visible.

## Pages

- **Live map:** every node with a known position, links between them (colour = signal), and routes drawn as packets arrive. Your repeaters have a ring, red when quiet. Stale nodes are faded and labelled. **Show range rings** draws four distance rings, with spokes every 45° and N/E/S/W tags, around the station radio's position, sized to the part of the map the panels and controls leave clear, with every label kept in that part; the choice is saved in this browser. **Replay last 24 h** plays back the day at up to 300× speed.
- **Packets:** live feed with filters. Click a packet for its decoded fields, every observer that heard it, and the raw bytes. **Decode a packet** decodes pasted hex.
- **Nodes:** every node the station has heard, with type, prefix, last heard and a stale label, plus **Ignore**.
- **Channels:** messages on channels you have keys for, and hashes of other channels heard.
- **My fleet:** repeaters you own. Add one by picking it from repeaters the station has heard, with its admin password. Click a row for battery, noise and airtime history and its neighbours. If a login gets no answer, the station forgets the stored path to that repeater and tries once more before it counts the check as failed. The panel shows how many checks were answered, and the last neighbour list the repeater actually sent. **Bulk settings** reads each repeater's current value, shows what would change, and sends only after you confirm.
- **Observers:** each radio feeding the station, how much it hears and its average signal, with a stale label when it has gone silent for longer than the stale setting.
- **Coverage:** hexes where a node was heard directly, coloured by best SNR, and nodes far from every known repeater.
- **Analytics:** totals, a weekday-by-hour activity map, packet types, busiest relays and senders, and the 256 one-byte prefixes with clashes and free ones.
- **Link map:** who hears whom, coloured by signal, and the single points of failure. **Plan a repeater** lets you click a spot for a new repeater, pick how far it would hear, and see which nodes would gain a backup route and which single points of failure would go away. It assumes the new repeater hears every ticked repeater both ways, so untick any it could not really hear and check the spot with Coverage. Nothing is saved or sent.
- **Alerts:** open and cleared alerts. Alerts clear on their own once the problem is gone. A prefix clash raises an alert only when one of your own repeaters shares its prefix; clashes between other people's repeaters are listed under Analytics.
- **Station:** radio and broker state, decoding counts, fleet check timing, and Stop station.
- **Settings:** everything you can change. See above.

## Airtime

Every fleet request goes over the air. By default each repeater is polled every 30 minutes with 20 seconds between repeaters. A poll is a login plus a status request (asked once more if the first reply never comes); firmware is read once a day and neighbours every 6 hours. Raise `poll_minutes` on a busy mesh.

## Security

- Admin passwords and channel keys stay in the station's database and settings file, both readable only by the station user.
- Without an `admin_token`, changes are only accepted from the station computer itself. With one, every change needs it.
- The dashboard has no login for reading. Keep it on your own network.

## What the station sends out

Nothing your radio hears leaves the station unless you turn a feature on. The **Station** page lists every outgoing connection under **What leaves this station**, with whether it is on and where to switch it. Every build checks that no other code can reach the network.

Two optional switches send numbers for public pages. Both are off until you turn them on in **Settings → Sharing → Share with meshmayhem.org**. A switch you have ticked but not saved says so, and each one shows when it last sent:

- **7-day totals** sends 7-day counts (repeaters, nodes, countries, links) to a stats relay every 15 minutes, with a short key prefix and a country code per node. It needs the relay's address and a token from the relay owner. No names, positions, messages or fleet data are sent, and ignored nodes are left out.
- **Live activity** adds what your station radio hears to the "NOTORYX network" numbers on meshmayhem.org. While it is on, the station sends sentinel.meshmayhem.org one summary every 5 minutes with radio traffic: how many packets it heard, the best signal, the most hops and a short scrambled ID for each node whose advert it heard, so a node heard by several stations is counted once. No message text, names, keys or positions are sent, and nothing names your station or its radio, but the server sees your internet address. It keeps a scrambled form of that address for a day to limit how often one address can send, and the summaries for 30 days. Packets from MQTT feeds and the station radio's own packets are not counted. A summary that can't be sent is dropped; only its node IDs wait for the next one. Turning the feature off stops sending and drops anything not yet sent. In the settings file it is `network_share` under `[integrations]`.

## Batteries and clocks

**My fleet** shows an outlook for every repeater's battery, worked out from its voltage history:

- **About N h left** or **N days left**: the battery is draining, and this is when it runs out at the current rate.
- **Recharges daily**: a solar repeater that climbs back every day and holds through the night.
- **Nights getting lower**: it still recharges, but each night ends lower than the last. The time shown is when it stops making it through the night.
- **Not recharging**: it used to climb every day and has not for two days. Check the panel, its cable and the charge controller.
- **Learning**: a forecast needs about a day of readings.

Under each outlook the panel says how many readings it is based on and over how long, so you can tell a forecast built on two days of data from one built on two weeks.

An alert goes out when a forecast drops under **Warn before a battery runs out** (48 hours unless you change it in **Settings → Fleet**), and when a solar repeater stops recharging. Pick the battery type for each repeater in its panel on My fleet: Li-ion or LiPo, LiFePO4, or something else (no forecast).

Forecasts come from voltage alone, so treat them as early warnings and not as a fuel gauge. Cold weather and heavy traffic drain a battery faster, and a LiFePO4 cell holds nearly the same voltage for most of its charge, so its forecast is rougher.

**Clocks.** Every advert carries the sender's own time. The station compares it with its own clock when it hears the advert, which costs no airtime, and shows repeaters whose clock is off. Other nodes can ignore adverts and messages from a repeater with a wrong clock. For a repeater you own, **Sync clock** is always in its panel once its admin password is saved. It logs in and sends `clock sync`. Repeaters refuse to move a clock backwards, so one that runs ahead has to be set from its own admin screen. If nearly every repeater looks wrong, check the date and time on the station computer.

## Linked stations

Stations run by different people can pool what they know about repeaters. A repeater your station can't reach shows up with the reading from a station that can, and everyone gets one list of every repeater with its battery, outlook and clock.

1. On one station, open **Linked stations** and choose **Create a group**. It shows a group code.
2. Give the code to the people who run the other stations. They open **Linked stations**, paste it under **Join a group** and choose **Join**.
3. Each station sends a summary of its fleet every 15 minutes and reads the others' every 5.

What is shared: repeater names and keys, battery, forecast, clock, firmware and check times. Never shared: admin passwords, channel keys, positions, notes or messages. The summary is encrypted on your computer with a key made from the group code, so the relay that passes it along (stats.meshmayhem.org unless you change `relay_url`) can't read it and can't tell who is in a group. Anyone who has the code can read the group's summaries and add their own, so share it only with people you trust. Each station also makes its own private key, kept on your computer, and the relay only lets the station holding that key change or remove its summary, so one member can't overwrite another's. A group holds up to 12 stations. A station that stops sending drops out after 2 days. **Leave group** removes your summary and forgets the code.

## Observer messages over MQTT

The station reads JSON messages with the raw packet in `raw` (or `hex`, `payload`, `data`, `packet`), and optional `SNR`, `RSSI`, `origin` and `origin_id`. Plain hex message bodies work too. Messages marked `"direction": "tx"` are skipped. The default topic filter is `meshcore/+/+/packets`.
