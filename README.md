# Yeelight Room

Control Yeelight Wi-Fi bulbs from a web app you can install on your phone and computer. You arrange the lights in a drawing of your room, and the app runs from one small Python server on your own network, with no cloud account.

- **The room as you see it.** Tap a lamp to choose it, double-tap it to turn it on or off, or tap an area to choose a whole group. Each lamp glows in its real colour. Press and hold (or right-click) a lamp for its own brightness, colour and white controls. The swap button on the bed trades left and right, for when you look at the room from the other side.
- **Colour, white and brightness** for whichever lamps you've chosen.
- **Scenes:** reading, relax, movie, night light, and animated ones (fireplace, ocean, aurora, party) that the bulbs keep running on their own. **Save current look** stores how every lamp looks right now as your own scene.
- **Wind down:** a slow sleep fade, or a 4-7-8 breathing guide that ends with the lights off.
- **Focus timer:** cool white while you work, then a green blink for breaks, on a loop.
- **Sunrise alarm:** the lights fade up before your wake-up time.
- **Music mode:** the lights follow the music your computer's microphone hears.
- **Weather colour:** gold for sun, blue for rain, violet for storms.
- **Adaptive Lighting:** white light follows the sun, warm at night and cooler around midday, like the Home app's feature of the same name.
- **Schedules:** a scene, warm white, on or off at a time of day, or at sunrise or sunset with an offset.
- **Follow my Mac:** a group of lights turns off when your Mac is idle or its lid closes, and back on when you return.
- **Screen sync:** the lights take on the colour of your Mac's screen, always or only while a video plays.
- **Start at login,** switched on and off from the app's Settings.
- **Siri and Shortcuts:** ready-to-copy requests for the Shortcuts app.
- **A small JSON API** for scripts, Shortcuts or a notification at the end of a long build.

The app follows Apple's Human Interface Guidelines, with light and dark mode, and works from phone width up to a wide desktop layout.

> This is an independent project. It isn't affiliated with or endorsed by Yeelight or Xiaomi.

## What you need

- Yeelight Wi-Fi bulbs with **LAN Control** switched on. In the Yeelight app, open each bulb, go to its settings, and turn on **LAN Control** (sometimes called "Third-party control").
- Python 3.10 or newer on a computer that stays on the same network: a Mac, Linux box or Raspberry Pi. Nothing else needs installing; it uses only the standard library.

## Quick start

```bash
git clone https://github.com/<you>/yeelight-room.git
cd yeelight-room
python3 yeelight.py discover      # lists the bulbs on your network
python3 yeelight.py init          # writes .env (addresses) and config.json (layout)
python3 server.py
```

Open http://localhost:8770. On a phone on the same Wi-Fi, open `http://<your-computer-name>.local:8770`. The server prints that address when it starts.

Discovery uses multicast, which some routers block. If `discover` finds nothing, copy `.env.example` to `.env` and type the bulbs' IP addresses yourself. Your router's device list shows them. The server then uses `config.example.json`, a desk light and two bedside lamps, until you make your own `config.json`. It also helps to give the bulbs fixed addresses (DHCP reservations) so they don't change.

## Configuration

Two files describe your room. Git ignores both, so nothing about your home ends up in a commit:

- **`.env`** holds private values such as bulb addresses. Copy `.env.example` to start.
- **`config.json`** holds the layout. Any string in it can use `${NAME}` to pull in a value from `.env`. Without a `config.json`, the server uses `config.example.json`.

```json
{
  "title": "${ROOM_TITLE}",
  "port": 8770,
  "groups": [
    { "name": "Desk", "art": "desk",
      "lights": [{ "ip": "${DESK_IP}", "name": "Desk", "style": "wall" }] },
    { "name": "Bedsides", "art": "bed",
      "lights": [{ "ip": "${LEFT_BEDSIDE_IP}", "name": "Left bedside", "style": "table" },
                 { "ip": "${RIGHT_BEDSIDE_IP}", "name": "Right bedside", "style": "table" }] }
  ]
}
```

```ini
# .env
ROOM_TITLE=Bedroom
DESK_IP=192.168.1.20
LEFT_BEDSIDE_IP=192.168.1.21
RIGHT_BEDSIDE_IP=192.168.1.22
```

Real environment variables take priority over `.env`, which is handy for Docker or systemd.

| Key | Default | Meaning |
| --- | --- | --- |
| `title` | `"My room"` | The heading in the app and the installed app's name. |
| `port` | `8770` | The port the server listens on. |
| `bind` | `""` (every network interface) | Set it to `"127.0.0.1"` to allow this computer only. |
| `groups[].name` | required | The label under the group in the room drawing. Tap the group to choose all its lights. |
| `groups[].art` | `null` | Furniture drawn in the group: `"desk"`, `"bed"` (its lamps are placed on either side of the bed) or `null`. |
| `lights[].ip` | required | The bulb's IPv4 address. |
| `lights[].name` | the IP | Shown in messages and to screen readers. |
| `lights[].style` | `"table"` | How the lamp is drawn: `"table"`, `"wall"` or `"ceiling"`. |

Lights are drawn left to right in the order you list them. To use a different config file, pass it as an argument (`python3 server.py other.json`) or set `YEELIGHT_ROOM_CONFIG`. The sunrise alarm is saved in `alarm.json`, which git also ignores.

## Install it as an app

- **iPhone or iPad:** open the address in Safari, tap **Share**, then **Add to Home Screen**.
- **Mac:** in Safari, choose **File → Add to Dock**. In Chrome, use the install icon in the address bar.
- **Android:** in Chrome, open the menu and choose **Install app**.

Over plain HTTP, phones can't use the microphone (music mode) or location. Both work at `localhost` on the computer running the server, or anywhere once you set up the secure connection below.

### Secure connection (HTTPS)

```bash
python3 yeelight.py cert
```

This makes your own small certificate authority and a certificate for this computer, in `certs/` (never committed). Restart the server and it also listens with HTTPS on the next port up (8771). On each phone, once:

1. Open `http://<your-computer>.local:8770/ca.crt` in Safari and allow the download. **Settings → Install certificate on this device** in the app links there too.
2. In Settings, go to **General → VPN & Device Management** and install the profile.
3. In **General → About → Certificate Trust Settings**, turn on full trust for "Yeelight Room local authority".
4. Use `https://<your-computer>.local:8771` from then on, and add it to your Home Screen again.

Over HTTPS the app also keeps working offline: it opens from its last copy and says it can't reach the lights.

## Keep it running

**On a Mac, turn on Settings → Start at login in the app.** It installs a LaunchAgent that starts the server when you log in and restarts it if it stops. Turning it off removes it again. Logs go to `~/Library/Logs/yeelight-room.log`. To set it up by hand instead, or on Linux, use the examples below.

The server needs to be running for the app to work, and it must be running at wake-up time for the sunrise alarm to fire.

<details>
<summary>macOS: start at login with launchd</summary>

Save this as `~/Library/LaunchAgents/com.github.yeelight-room.plist`. Change both paths to where you cloned the project, and run `which python3` to check the first one.

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.github.yeelight-room</string>
  <key>ProgramArguments</key><array>
    <string>/usr/bin/python3</string><string>/Users/you/yeelight-room/server.py</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
</dict></plist>
```

Then run `launchctl load ~/Library/LaunchAgents/com.github.yeelight-room.plist`. To stop it, run `launchctl unload` with the same path.
</details>

<details>
<summary>Linux: systemd user service</summary>

Save this as `~/.config/systemd/user/yeelight-room.service`, changing the path:

```ini
[Unit]
Description=Yeelight Room
After=network-online.target

[Service]
ExecStart=/usr/bin/python3 %h/yeelight-room/server.py
Restart=on-failure

[Install]
WantedBy=default.target
```

Then run `systemctl --user enable --now yeelight-room`.
</details>

## API

`POST /api` with `Content-Type: application/json`. Every request takes an optional `bulbs` list of IP addresses. It defaults to every bulb in the config, and addresses that aren't in the config are ignored. Replies are keyed by bulb IP, and a bulb that didn't answer gets `{"error": ...}`.

| `action` | Other fields | Effect |
| --- | --- | --- |
| `config` | | Returns the title and groups. |
| `status` | | Returns `[power, bright, color_mode, rgb, ct, flowing]` per bulb. `flowing` is "1" while an effect runs. |
| `power` | `on` (true/false) | Turns the lights on or off. |
| `bright` | `value` 1–100 | Sets the brightness. |
| `color` | `rgb` (integer), `bright` | Sets a colour. |
| `ct` | `value` 1700–6500, `bright` | Sets white temperature in kelvin. |
| `scene` | `name`: reading, relax, movie, night, fireplace, ocean, aurora, party | Starts a scene. |
| `notify` | `rgb` | Blinks three times, then goes back to the previous state. |
| `sunrise` / `sleep` | `minutes` | Fades up, or fades down and turns off. |
| `breathe` | `cycles` | Runs a 4-7-8 breathing guide, then turns off. |
| `pomodoro` | `work`, `rest` (minutes) | Starts a focus timer that loops until `stop`. |
| `stop` | | Stops any running effect. |
| `music_start` / `music` / `music_stop` | `rgb`, `bright` for `music` | Fast updates over the bulbs' music connection, which avoids their limit of about 60 commands a minute. |
| `alarm_get` / `alarm_set` | `on`, `time` "HH:MM", `minutes`, `days` (0 = Monday) | Reads or saves the sunrise alarm. |
| `swap_sides` | `group` (0 is the first) | Swaps left and right in a group and returns the same as `config`. |
| `scene_save` | `name` | Saves how every light looks now as a scene of your own. |
| `scene_apply` / `scene_delete` | `name` | Turns on, or deletes, a scene you saved. |
| `settings_get` | | Returns the settings and what this computer supports. |
| `settings_set` | `settings`: any of `adaptive`, `follow` {`on`, `group`, `idle`}, `sync` (off, videos, always), `lat`, `lon`, `schedules`; `login` (true/false) | Saves settings. A schedule is {`when`: "HH:MM", "sunrise" or "sunset"; `offset` in minutes; `days`; `group` (-1 for all); `do`: on, off, warm or "scene:<name>"}. |

### Siri and Shortcuts

In the Shortcuts app, add **Get Contents of URL** with `http://<your-computer>.local:8770/api`, set **Method** to POST and **Request Body** to JSON, and add the fields of a request, for example `action` = `scene_apply` and `name` = `Bedtime`. Name the shortcut what you'll say: "Hey Siri, bedtime". The app's **Siri and Shortcuts** section lists the address and ready-made requests, including one for each of your saved scenes.

There's also `GET /version`, a short hash of the app page. The app checks it when it opens and whenever you return to it. If the page has changed since you loaded it, an **Update available** button appears. There's also a manual **Update** link at the bottom of the page.

For example, to blink the lights blue when a long command finishes:

```bash
make build; curl -s -X POST localhost:8770/api -H 'Content-Type: application/json' -d '{"action":"notify","rgb":3174655}'
```

For one-off commands sent straight to a bulb, use `python3 yeelight.py send all set_rgb 16711680 smooth 500`. Yeelight's [LAN protocol spec](https://www.yeelight.com/download/Yeelight_Inter-Operation_Spec.pdf) lists every method.

## Security

There's no login. Anyone on your network who can reach the port can control the lights, as they could already through the bulbs' own LAN Control. Don't forward the port to the internet. Set `"bind": "127.0.0.1"` to allow only the computer running the server.

The API only accepts `application/json` requests. That makes browsers check with the server before sending one, so other websites you visit can't control your lights. The server also only ever connects to addresses listed in your config.

## Troubleshooting

- **"didn't respond"**: the bulb is switched off at the wall, or its IP address changed. Run `python3 yeelight.py discover` again.
- **Commands stop working for a minute**: the bulbs accept about 60 commands a minute. The sliders send once, when you let go, to stay under the limit.
- **The phone can't load the page**: check the phone is on the same Wi-Fi, not a guest network, and that the computer's firewall allows Python.
- **All the lights stopped answering at once**: they were probably switched off at the wall, or your router gave them new addresses. Run `python3 yeelight.py discover` and update `.env`. A DHCP reservation for each bulb on your router keeps their addresses fixed.
- **Screen sync shows your desktop picture, not the video**: give Python Screen Recording permission in **System Settings → Privacy & Security**, then restart the server.
- **Follow my Mac didn't turn the lights off when you closed the lid**: macOS sometimes sleeps before the server notices. The lights still turn off once the Mac has been idle for the time you chose, and come back on when you wake it.

## Development

```bash
python3 -m unittest discover tests
```

The tests use a fake bulb, so they don't need any hardware. The project is a handful of files: `yeelight.py` (the bulb protocol, discovery and the `cert` command), `server.py` (the HTTP server, the effects and the API), `automations.py` (start at login, Adaptive Lighting, schedules, following the Mac and screen sync), and `web/` (the app, with no build step). Your own data lives in files git ignores: `.env`, `config.json`, `settings.json`, `scenes.json`, `alarm.json` and `certs/`.

Pull requests are welcome. Please keep it to the standard library only, and add a test for any new server behaviour.

## Licence

MIT. See [LICENSE](LICENSE).
