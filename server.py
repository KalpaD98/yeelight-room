"""Yeelight Room: serves the web app and bridges POST /api to Yeelight bulbs on your network.

Run:  python3 server.py [config.json]
Then open http://localhost:8770 on this computer, or http://<computer-name>.local:8770 on a phone.
Standard library only. See README.md for the config format and the API.
"""
import json
import os
import socket
import struct
import sys
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

import automations
from yeelight import cmd, local_hostname

HERE = os.path.dirname(os.path.abspath(__file__))
ALARM_FILE = os.environ.get("YEELIGHT_ROOM_ALARM", os.path.join(HERE, "alarm.json"))
SCENES_FILE = os.environ.get("YEELIGHT_ROOM_SCENES", os.path.join(HERE, "scenes.json"))  # your saved scenes
CERT_DIR = os.path.join(HERE, "certs")  # made by `python3 yeelight.py cert`; turns on HTTPS
HOSTNAME = local_hostname()  # e.g. my-mac.local, for the addresses shown in the app
STYLES, ARTS = {"table", "wall", "ceiling"}, {None, "desk", "bed"}
pool = ThreadPoolExecutor(8)
CONFIG, BULBS = {}, []  # set by configure()


def load_env(path):
    """Read KEY=value lines from an unversioned .env file into os.environ. Real environment variables win."""
    try:
        with open(path) as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return
    for line in lines:
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip().removeprefix("export ").strip(), v.strip().strip("'\""))


def expand(v):
    """Replace ${NAME} in every string of the config with the environment value, so private data stays in .env."""
    if isinstance(v, str):
        return os.path.expandvars(v)
    if isinstance(v, list):
        return [expand(x) for x in v]
    if isinstance(v, dict):
        return {k: expand(x) for k, x in v.items()}
    return v


def config_path():
    """config.json if you made one, else the versioned example filled in from .env."""
    load_env(os.path.join(HERE, ".env"))
    own = os.environ.get("YEELIGHT_ROOM_CONFIG", os.path.join(HERE, "config.json"))
    return own if os.path.exists(own) else os.path.join(HERE, "config.example.json")


def load_config(path):
    with open(path) as f:
        return validate(expand(json.load(f)))


def validate(cfg):
    """Check a config dict and fill in defaults. Raises ValueError with a message a person can act on."""
    groups = cfg.get("groups")
    if not isinstance(groups, list) or not groups:
        raise ValueError('config needs a non-empty "groups" list')
    seen = set()
    for g in groups:
        if not g.get("name") or not g.get("lights"):
            raise ValueError('every group needs a "name" and a non-empty "lights" list')
        g.setdefault("art", None)
        if g["art"] not in ARTS:
            raise ValueError(f'group "{g["name"]}": art must be one of desk, bed or null')
        for l in g["lights"]:
            ip = l.get("ip", "")
            try:
                socket.inet_aton(ip)
            except OSError:
                hint = " (is it set in .env?)" if "$" in ip else ""
                raise ValueError(f'"{ip}" is not an IPv4 address{hint}') from None
            if ip in seen:
                raise ValueError(f"{ip} is listed twice")
            seen.add(ip)
            l.setdefault("name", ip)
            l.setdefault("style", "table")
            if l["style"] not in STYLES:
                raise ValueError(f'{l["name"]}: style must be one of {", ".join(sorted(STYLES))}')
    cfg.setdefault("title", "My room")
    cfg["port"] = int(cfg.get("port", 8770))
    cfg.setdefault("bind", "")
    return cfg


def configure(cfg):
    global CONFIG, BULBS, MANIFEST
    CONFIG = cfg
    BULBS[:] = [l["ip"] for g in cfg["groups"] for l in g["lights"]]
    MANIFEST = manifest(cfg["title"])
RGB, CT, HOLD = 1, 2, 7  # Yeelight flow modes


def flow(steps, count=0, end=1):
    """set_scene params for a colour flow. steps: (ms, mode, value, bright). end: 0 restore, 1 stay, 2 off."""
    return ["cf", count, end, ",".join(f"{int(d)},{m},{int(v)},{int(b)}" for d, m, v, b in steps)]


def rot(lst, i):  # offset each bulb so they don't move in lockstep
    i %= len(lst)
    return lst[i:] + lst[:i]


SCENES = {
    "reading":   lambda i: ["ct", 4000, 100],
    "relax":     lambda i: ["ct", 2700, 45],
    "movie":     lambda i: ["color", 0x1A2AFF, 8],
    "night":     lambda i: ["color", 0xFF3000, 1],
    "fireplace": lambda i: flow(rot([(700, RGB, 0xFF4500, 60), (500, RGB, 0xFF6A00, 35), (900, RGB, 0xFF2A00, 70),
                                     (400, RGB, 0xFF7F00, 30), (600, RGB, 0xFF5000, 55)], i * 2)),
    "ocean":     lambda i: flow(rot([(4000, RGB, 0x0077BE, 60), (4000, RGB, 0x00A6A6, 40),
                                     (4000, RGB, 0x1D3BD1, 70), (4000, RGB, 0x00C9A7, 45)], i)),
    "aurora":    lambda i: flow(rot([(5000, RGB, 0x00FF9C, 50), (5000, RGB, 0x7A00FF, 40),
                                     (5000, RGB, 0x00B3FF, 55), (5000, RGB, 0xFF2BD6, 35)], i)),
    "party":     lambda i: flow(rot([(500, RGB, c, 100) for c in (0xFF0000, 0xFF8000, 0xFFFF00, 0x00FF00,
                                                                 0x00FFFF, 0x0000FF, 0x8000FF, 0xFF00FF)], i * 3)),
}


def sunrise(minutes):
    d = minutes * 60000 / 3
    return flow([(50, RGB, 0xFF1A00, 1), (d, RGB, 0xFF4A00, 25), (d, CT, 2700, 65), (d, CT, 4000, 100)], 4, 1)


def sleep_fade(minutes):
    d = minutes * 60000 / 2
    return flow([(2000, CT, 2700, 40), (d, CT, 2000, 15), (d, RGB, 0xFF3000, 1)], 3, 2)


def breathe(cycles):  # 4-7-8: in 4s, hold 7s, out 8s; off at the end
    return flow([(4000, CT, 2700, 80), (7000, HOLD, 0, 0), (8000, CT, 2700, 3)], 3 * cycles, 2)


POMO_G = 0x30D060
def pomodoro(work, rest):  # loops forever; cycle length = work + rest + 3.8s (page mirrors this)
    W, R = work * 60000, rest * 60000
    return flow([(800, CT, 5000, 100), (W, HOLD, 0, 0),
                 (300, RGB, POMO_G, 100), (300, CT, 5000, 100), (300, RGB, POMO_G, 100), (1500, RGB, POMO_G, 35),
                 (R, HOLD, 0, 0), (300, CT, 5000, 100), (300, RGB, POMO_G, 35)], 0, 1)


def notify(rgb):  # blink 3x then go back to whatever it was doing
    return flow([(200, RGB, rgb, 100), (200, CT, 6500, 100)] * 3, 6, 0)


def each(bulbs, fn):
    """Run fn(ip, index) on every target bulb at once."""
    futs = {ip: pool.submit(fn, ip, BULBS.index(ip)) for ip in bulbs}
    out = {}
    for ip, f in futs.items():
        try:
            out[ip] = f.result(5)
        except Exception as e:
            out[ip] = {"error": str(e)}
    return out


def scene(bulbs, params_for):
    return each(bulbs, lambda ip, i: cmd(ip, "set_scene", *params_for(i)))


# --- music mode: bulbs connect back to us so we can send fast updates without the 60/min limit
music, music_lock = {}, threading.Lock()

def local_ip():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((BULBS[0], 55443))
        return s.getsockname()[0]

def music_start(bulbs):
    with music_lock:
        need = [ip for ip in bulbs if ip not in music]
        if not need:
            return {"ok": list(music)}
        with socket.socket() as srv:
            srv.bind(("", 0)); srv.listen(); srv.settimeout(4)
            host, port = local_ip(), srv.getsockname()[1]
            each(need, lambda ip, i: (cmd(ip, "set_power", "on"), cmd(ip, "set_music", 1, host, port)))
            for _ in need:
                try:
                    c, addr = srv.accept()
                    music[addr[0]] = c
                except socket.timeout:
                    break
        return {"ok": list(music)}

def music_send(bulbs, rgb, bright):
    line = (json.dumps({"id": 1, "method": "set_scene", "params": ["color", rgb, bright]}) + "\r\n").encode()
    with music_lock:
        for ip in bulbs:
            try:
                music[ip].sendall(line)
            except (KeyError, OSError):
                music.pop(ip, None)
    return {"ok": True}

def music_stop():
    with music_lock:
        for ip, c in list(music.items()):
            try: cmd(ip, "set_music", 0)
            except OSError: pass
            c.close()
        music.clear()
    return {"ok": True}


# --- wake-up alarm: the server starts the sunrise flow `minutes` before the wake time
def load_alarm():
    try:
        with open(ALARM_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"on": False, "time": "07:00", "minutes": 20, "days": [0, 1, 2, 3, 4]}

def due(a, now):
    """The sunrise start time if it falls within the minute after `now`'s window start, else None."""
    if not a.get("on"):
        return None
    h, m = map(int, a["time"].split(":"))
    for add in (0, 1):  # a 00:10 wake-up starts the day before
        wake = (now + timedelta(days=add)).replace(hour=h, minute=m, second=0, microsecond=0)
        start = wake - timedelta(minutes=a["minutes"])
        if wake.weekday() in a["days"] and start <= now < start + timedelta(seconds=60):
            return start

def alarm_loop():
    fired = None
    while True:
        a = load_alarm()
        start = due(a, datetime.now())
        if start and start != fired:
            fired = start
            scene(BULBS, lambda i: sunrise(a["minutes"]))
        time.sleep(15)


# --- your own scenes: a snapshot of every light (on/off, brightness, colour or white), saved by name
def load_scenes():
    try:
        with open(SCENES_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_scene(name, snapshot):
    name = str(name).strip()
    if not 1 <= len(name) <= 30:
        raise ValueError("a scene name needs 1 to 30 characters")
    if name.lower() in SCENES:
        raise ValueError(f'"{name}" is a built-in scene; pick another name')
    scenes = load_scenes()
    scenes[name] = {ip: st for ip, st in snapshot.items() if isinstance(st, list)}
    with open(SCENES_FILE, "w") as f:
        json.dump(scenes, f, indent=2)
    return scenes


def apply_scene(name, bulbs):
    """Put each light back to how it was when the scene was saved."""
    saved = load_scenes()[name]  # KeyError -> 400 for an unknown name

    def one(ip, i):
        st = saved[ip]
        if st[0] == "off":
            return cmd(ip, "set_power", "off", "smooth", 500)
        if st[2] == "1":
            return cmd(ip, "set_scene", "color", int(st[3]), int(st[1]))
        return cmd(ip, "set_scene", "ct", int(st[4]), int(st[1]))
    return each([ip for ip in bulbs if ip in saved], one)


def room_view():
    """The room as you see it. In a swapped group the lamps trade places but the names stay put, so
    the lamp drawn on the left is always the one called "Left bedside"."""
    swapped = automations.load_settings()["swapped"]
    groups = [{**g, "lights": [{**l, "name": g["lights"][i]["name"]} for i, l in enumerate(reversed(g["lights"]))]}
              if gi in swapped else g for gi, g in enumerate(CONFIG["groups"])]
    return {"title": CONFIG["title"], "groups": groups}


def settings_view():
    """Everything the Settings screen shows: saved settings plus what this computer can do."""
    https = os.path.exists(os.path.join(CERT_DIR, "server.crt"))
    return {**automations.load_settings(), "login": automations.login_enabled(), "mac": automations.IS_MAC,
            "https_port": CONFIG.get("https_port", CONFIG["port"] + 1) if https else None,
            "host": HOSTNAME, "custom_scenes": sorted(load_scenes())}


def act(req):
    a = req["action"]
    if a == "config":  # what the web app needs to draw the room
        return room_view()
    if a == "swap_sides":  # flip left and right in one group, for when you look at it from the other side
        g, swapped = int(req["group"]), set(automations.load_settings()["swapped"])
        if not 0 <= g < len(CONFIG["groups"]):
            raise ValueError("no such group")
        automations.save_settings({"swapped": swapped ^ {g}}, len(CONFIG["groups"]))
        return room_view()
    bulbs = [b for b in req.get("bulbs") or BULBS if b in BULBS] or BULBS  # never talk to other hosts
    if automations.runner:  # a colour or scene from you pauses Adaptive Lighting for those lights
        if a in ("color", "ct", "scene", "scene_apply"):
            automations.runner.manual_change(bulbs)
        elif a == "power" and req.get("on"):
            automations.runner.manual_change(bulbs, power_on=True)
    if a == "settings_get":
        return settings_view()
    if a == "settings_set":
        automations.save_settings(req.get("settings", {}), len(CONFIG["groups"]))
        if "login" in req:
            automations.set_login(bool(req["login"]))
        return settings_view()
    if a == "scene_save":
        return {"custom_scenes": sorted(save_scene(req["name"], act({"action": "status"})))}
    if a == "scene_apply":
        return apply_scene(req["name"], bulbs)
    if a == "scene_delete":
        scenes = load_scenes()
        scenes.pop(req["name"], None)
        with open(SCENES_FILE, "w") as f:
            json.dump(scenes, f, indent=2)
        return {"custom_scenes": sorted(scenes)}
    if a == "status":
        return each(bulbs, lambda ip, i: cmd(ip, "get_prop", "power", "bright", "color_mode", "rgb", "ct", "flowing")["result"])
    if a == "power":
        return each(bulbs, lambda ip, i: cmd(ip, "set_power", "on" if req["on"] else "off", "smooth", 400))
    if a == "bright":
        return each(bulbs, lambda ip, i: cmd(ip, "set_bright", max(1, min(100, int(req["value"]))), "smooth", 300))
    if a == "color":
        return scene(bulbs, lambda i: ["color", int(req["rgb"]) & 0xFFFFFF, int(req.get("bright", 100))])
    if a == "ct":
        return scene(bulbs, lambda i: ["ct", max(1700, min(6500, int(req["value"]))), int(req.get("bright", 100))])
    if a == "scene":
        return scene(bulbs, SCENES[req["name"]])
    if a == "notify":
        return scene(bulbs, lambda i: notify(int(req.get("rgb", 0x3070FF)) & 0xFFFFFF))
    if a == "sunrise":
        return scene(bulbs, lambda i: sunrise(float(req.get("minutes", 20))))
    if a == "sleep":
        minutes = max(1, min(180, float(req.get("minutes", 30))))
        return scene(bulbs, lambda i: sleep_fade(minutes))
    if a == "breathe":
        return scene(bulbs, lambda i: breathe(int(req.get("cycles", 8))))
    if a == "pomodoro":
        return scene(bulbs, lambda i: pomodoro(float(req["work"]), float(req["rest"])))
    if a == "stop":
        return each(bulbs, lambda ip, i: cmd(ip, "stop_cf"))
    if a == "music_start":
        return music_start(bulbs)
    if a == "music":
        return music_send(bulbs, int(req["rgb"]) & 0xFFFFFF, max(1, min(100, int(req["bright"]))))
    if a == "music_stop":
        return music_stop()
    if a == "alarm_get":
        return load_alarm()
    if a == "alarm_set":
        al = {"on": bool(req["on"]), "time": req["time"], "minutes": max(1, min(60, int(req["minutes"]))),
              "days": sorted({int(d) for d in req["days"] if 0 <= int(d) <= 6})}
        due(al, datetime.now())  # validates the time format
        with open(ALARM_FILE, "w") as f:
            json.dump(al, f)
        return al
    raise KeyError(a)


def png(size):  # warm glow app icon, stdlib only
    raw, c = bytearray(), size / 2
    for y in range(size):
        raw.append(0)
        for x in range(size):
            t = max(0.0, 1 - ((x - c) ** 2 + (y - c * 1.12) ** 2) ** 0.5 / (size * 0.6))
            raw += bytes((int(28 + 227 * t), int(16 + 160 * t ** 1.6), int(36 + 70 * t ** 3)))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b""))

ICONS = {f"/icon-{s}.png": png(s) for s in (180, 192, 512)}
def manifest(title):
    return json.dumps({
        "name": f"{title} lights", "short_name": "Lights", "start_url": "/", "display": "standalone",
        "background_color": "#120c10", "theme_color": "#120c10",
        "icons": [{"src": f"/icon-{s}.png", "sizes": f"{s}x{s}", "type": "image/png"} for s in (192, 512)],
    }).encode()


MANIFEST = manifest("My room")


def read_page():
    with open(os.path.join(HERE, "web", "index.html"), "rb") as f:
        return f.read()


def version(page):
    """Short hash of the app page: changes whenever the app changes."""
    return zlib.crc32(page).to_bytes(4, "big").hex()


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/":
            page = read_page()
            self.reply(200, page.replace(b"__APP_VERSION__", version(page).encode()), "text/html; charset=utf-8")
        elif p == "/version":  # the app compares this with the version it loaded, to offer an update
            self.reply(200, json.dumps({"version": version(read_page())}).encode(), "application/json")
        elif p == "/manifest.json":
            self.reply(200, MANIFEST, "application/manifest+json")
        elif p == "/sw.js":  # offline fallback, only used over HTTPS
            with open(os.path.join(HERE, "web", "sw.js"), "rb") as f:
                self.reply(200, f.read(), "text/javascript")
        elif p == "/ca.crt" and os.path.exists(os.path.join(CERT_DIR, "ca.crt")):
            # the public certificate of your own local authority, for phones to install and trust
            with open(os.path.join(CERT_DIR, "ca.crt"), "rb") as f:
                self.reply(200, f.read(), "application/x-x509-ca-cert")
        elif p in ICONS:
            self.reply(200, ICONS[p], "image/png")
        else:
            self.reply(404, b"not found", "text/plain")

    def do_POST(self):
        # requiring a JSON content type forces a CORS preflight, so other websites can't drive the lights
        if self.path != "/api" or "application/json" not in self.headers.get("Content-Type", ""):
            return self.reply(400, b'{"error":"POST JSON to /api"}', "application/json")
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            self.reply(200, json.dumps(act(req)).encode(), "application/json")
        except (KeyError, ValueError, TypeError) as e:
            self.reply(400, json.dumps({"error": repr(e)}).encode(), "application/json")
        except OSError as e:
            self.reply(502, json.dumps({"error": repr(e)}).encode(), "application/json")

    def log_message(self, *a):
        pass


def main(argv):
    path = argv[0] if argv else config_path()
    try:
        configure(load_config(path))
    except FileNotFoundError:
        sys.exit(f"No config at {path}. Create one with: python3 yeelight.py init")
    except ValueError as e:
        sys.exit(f"{path}: {e}")
    port = CONFIG["port"]
    try:  # bind first: if another copy already runs (say, the login item), exit before starting any loops
        http = ThreadingHTTPServer((CONFIG["bind"], port), Handler)
    except OSError as e:
        sys.exit(f"Port {port} is busy ({e.strerror}). Is the server already running?")
    host = HOSTNAME
    print(f"{CONFIG['title']}: http://localhost:{port}  (phones on the same Wi-Fi: http://{host}:{port})")
    crt, key = os.path.join(CERT_DIR, "server.crt"), os.path.join(CERT_DIR, "server.key")
    if os.path.exists(crt) and os.path.exists(key):  # HTTPS on the next port up, so phones get the mic and location
        import ssl
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(crt, key)
        https_port = CONFIG.get("https_port", port + 1)
        https = ThreadingHTTPServer((CONFIG["bind"], https_port), Handler)
        https.socket = ctx.wrap_socket(https.socket, server_side=True)
        threading.Thread(target=https.serve_forever, daemon=True).start()
        print(f"Secure: https://{host}:{https_port}")
    threading.Thread(target=alarm_loop, daemon=True).start()
    automations.start(sys.modules[__name__])
    http.serve_forever()


if __name__ == "__main__":
    main(sys.argv[1:])
