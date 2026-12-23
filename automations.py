"""Things that happen without anyone tapping: start at login, Adaptive Lighting, schedules,
following the Mac's sleep and wake, and screen sync.

Each feature is switched on and off in the app's Settings and stored in settings.json (never
committed). The server calls start(server_module) once; one background thread then checks
every few seconds what needs doing. Everything here uses the standard library and, for the
Mac-only features, built-in macOS command-line tools (ioreg, pmset, screencapture, sips, launchctl).
"""
import json
import math
import os
import plistlib
import re
import struct
import subprocess
import sys
import tempfile
import threading
import time
from datetime import date, datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.environ.get("YEELIGHT_ROOM_SETTINGS", os.path.join(HERE, "settings.json"))
IS_MAC = sys.platform == "darwin"

DEFAULTS = {
    "lat": None, "lon": None,        # for sunrise/sunset; set in the app, kept on this computer only
    "adaptive": False,               # Adaptive Lighting
    "follow": {"on": False, "group": 0, "idle": 10},  # follow the Mac: which group, minutes idle before off
    "sync": "off",                   # screen sync: "off", "videos" (only while a video plays) or "always"
    "swapped": [],                   # groups drawn mirrored, because you look at them from the other side
    "schedules": [],                 # see check_schedule()
}
_lock = threading.Lock()


# ---------------------------------------------------------------- settings

def load_settings():
    try:
        with open(SETTINGS_FILE) as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = {}
    out = json.loads(json.dumps(DEFAULTS))  # deep copy
    out.update({k: v for k, v in saved.items() if k in DEFAULTS})
    return out


def save_settings(patch, group_count):
    """Merge a partial update from the app, check every value, write it and return the result."""
    with _lock:
        s = load_settings()
        if "lat" in patch or "lon" in patch:
            lat, lon = patch.get("lat", s["lat"]), patch.get("lon", s["lon"])
            if lat in (None, "") or lon in (None, ""):
                s["lat"] = s["lon"] = None
            else:
                lat, lon = float(lat), float(lon)
                if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                    raise ValueError("latitude must be -90 to 90 and longitude -180 to 180")
                s["lat"], s["lon"] = round(lat, 2), round(lon, 2)  # about 1 km: enough for sun times
        if "adaptive" in patch:
            s["adaptive"] = bool(patch["adaptive"])
        if "follow" in patch:
            f = {**s["follow"], **patch["follow"]}
            s["follow"] = {"on": bool(f["on"]), "group": int(f["group"]) % max(group_count, 1),
                           "idle": max(1, min(120, int(f["idle"])))}
        if "swapped" in patch:
            s["swapped"] = sorted({int(g) for g in patch["swapped"] if 0 <= int(g) < group_count})
        if "sync" in patch:
            if patch["sync"] not in ("off", "videos", "always"):
                raise ValueError("sync must be off, videos or always")
            s["sync"] = patch["sync"]
        if "schedules" in patch:
            s["schedules"] = [clean_schedule(r, group_count) for r in patch["schedules"]][:20]
        with open(SETTINGS_FILE, "w") as f:
            json.dump(s, f, indent=2)
        return s


def clean_schedule(r, group_count):
    """A schedule rule: at a time (or sunrise/sunset plus an offset), on some days, do something to some lights."""
    when = r.get("when", "")
    if when not in ("sunrise", "sunset"):
        datetime.strptime(when, "%H:%M")  # raises ValueError if it isn't HH:MM
    do = r.get("do", "")
    if not (do in ("on", "off", "warm") or do.startswith("scene:")):
        raise ValueError("do must be on, off, warm or scene:<name>")
    group = int(r.get("group", -1))  # -1 means every light
    return {"when": when, "offset": max(-180, min(180, int(r.get("offset", 0)))),
            "days": sorted({int(d) for d in r.get("days", range(7)) if 0 <= int(d) <= 6}),
            "group": group if -1 <= group < group_count else -1, "do": do}


# ---------------------------------------------------------------- sun

def sun_times(day, lat, lon, tz=None):
    """(sunrise, solar noon, sunset) as local naive datetimes, using NOAA's approximation (within a
    minute or two). Returns None during polar day or night, when the sun doesn't rise or set."""
    g = 2 * math.pi / 365 * (day.timetuple().tm_yday - 1)
    eqtime = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                       - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    la = math.radians(lat)
    x = math.cos(math.radians(90.833)) / (math.cos(la) * math.cos(decl)) - math.tan(la) * math.tan(decl)
    if not -1 <= x <= 1:
        return None
    ha = math.degrees(math.acos(x))
    noon = 720 - 4 * lon - eqtime  # minutes after UTC midnight
    midnight = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    local = lambda m: (midnight + timedelta(minutes=m)).astimezone(tz).replace(tzinfo=None)  # tz=None: this computer's
    return local(noon - 4 * ha), local(noon), local(noon + 4 * ha)


def day_times(settings, day):
    """Sun times for the saved location, or a plain 07:00 / 13:00 / 19:00 day when none is set."""
    if settings["lat"] is not None:
        t = sun_times(day, settings["lat"], settings["lon"])
        if t:
            return t
    base = datetime(day.year, day.month, day.day)
    return base + timedelta(hours=7), base + timedelta(hours=13), base + timedelta(hours=19)


def adaptive_ct(now, settings):
    """Apple-style Adaptive Lighting: warm at night, cooler towards midday, warming again through
    the evening. Returns a colour temperature in kelvin."""
    rise, _, set_ = day_times(settings, now.date())
    night, day_low, day_high = 2200, 2700, 5000
    if rise <= now <= set_:  # daytime: a smooth arc from 2700 K up to 5000 K at midday and back
        f = (now - rise) / (set_ - rise)
        return round(day_low + (day_high - day_low) * math.sin(math.pi * f))
    if set_ < now <= set_ + timedelta(minutes=90):  # evening: ease from 2700 K to 2200 K over 90 minutes
        f = (now - set_) / timedelta(minutes=90)
        return round(day_low - (day_low - night) * f)
    return night


# ---------------------------------------------------------------- start at login (macOS launchd)

LABEL = "com.github.yeelight-room"
PLIST = os.path.expanduser(f"~/Library/LaunchAgents/{LABEL}.plist")


def login_enabled():
    return os.path.exists(PLIST)


def set_login(on):
    """Install or remove a LaunchAgent that runs server.py at login and restarts it if it stops."""
    if not IS_MAC:
        raise ValueError("Start at login is built in for macOS only. The README has a systemd unit for Linux.")
    domain = f"gui/{os.getuid()}"
    if on:
        os.makedirs(os.path.dirname(PLIST), exist_ok=True)
        log = os.path.expanduser("~/Library/Logs/yeelight-room.log")
        with open(PLIST, "wb") as f:
            plistlib.dump({
                "Label": LABEL,
                "ProgramArguments": [sys.executable, os.path.join(HERE, "server.py")],
                "WorkingDirectory": HERE,
                "RunAtLoad": True,
                "KeepAlive": True,       # restart it if it stops; if the port is busy it retries every 10 s
                "ThrottleInterval": 10,
                "StandardOutPath": log, "StandardErrorPath": log,
            }, f)
        subprocess.run(["launchctl", "bootstrap", domain, PLIST], capture_output=True)
    else:
        try:
            os.remove(PLIST)
        except FileNotFoundError:
            pass
        # bootout stops the agent, which may be the very server answering this request,
        # so do it a moment later, after the reply has gone out
        threading.Timer(0.5, subprocess.run, (["launchctl", "bootout", f"{domain}/{LABEL}"],),
                        {"capture_output": True}).start()
    return login_enabled()


# ---------------------------------------------------------------- Mac signals

def _run(*args):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def idle_seconds():
    """Seconds since the last keyboard, mouse or trackpad input (macOS), or None if unknown."""
    m = re.search(r'"HIDIdleTime" = (\d+)', _run("ioreg", "-c", "IOHIDSystem", "-d", "4"))
    return int(m.group(1)) / 1e9 if m else None


def lid_closed():
    return '"AppleClamshellState" = Yes' in _run("ioreg", "-r", "-k", "AppleClamshellState", "-d", "4")


# Browsers and players hold a "keep the display awake" assertion while a video plays.
VIDEO_HINT = re.compile(r"video|media playback|playing|movie|quicktime|iina|vlc|netflix|youtube", re.I)


def video_playing(assertions=None):
    """True while some app is playing a video, judged from macOS power assertions."""
    text = _run("pmset", "-g", "assertions") if assertions is None else assertions
    # Chrome uses the older NoDisplaySleepAssertion name; Safari and players use PreventUserIdleDisplaySleep
    return any(("PreventUserIdleDisplaySleep" in line or "NoDisplaySleepAssertion" in line) and VIDEO_HINT.search(line)
               for line in text.splitlines())


def screen_colour():
    """The screen's average colour, made more vivid, as (rgb int, brightness 1-100); None if it can't
    be captured. macOS asks for Screen Recording permission the first time; without it you get the
    desktop picture instead of the window contents."""
    with tempfile.TemporaryDirectory() as d:
        png, bmp = os.path.join(d, "s.png"), os.path.join(d, "s.bmp")
        if subprocess.run(["screencapture", "-x", "-t", "png", png], capture_output=True).returncode:
            return None
        # sips shrinks it to 16x9 and converts to BMP, which the standard library can read directly
        if subprocess.run(["sips", "-z", "9", "16", "-s", "format", "bmp", png, "--out", bmp], capture_output=True).returncode:
            return None
        with open(bmp, "rb") as f:
            return vivid(average_bmp(f.read()))


def average_bmp(data):
    """Average (r, g, b) of an uncompressed 24- or 32-bit BMP."""
    offset, = struct.unpack_from("<I", data, 10)
    w, h = struct.unpack_from("<ii", data, 18)
    bpp, = struct.unpack_from("<H", data, 28)
    step, row = bpp // 8, (w * bpp // 8 + 3) & ~3
    total, n = [0, 0, 0], 0
    for y in range(abs(h)):
        for x in range(w):
            i = offset + y * row + x * step
            b, g, r = data[i:i + 3]
            total[0] += r; total[1] += g; total[2] += b
            n += 1
    return tuple(c // max(n, 1) for c in total)


def vivid(rgb):
    """Screens average out to grey, so push the saturation up and turn the lightness into brightness."""
    r, g, b = rgb
    hi, lo = max(rgb), min(rgb)
    bright = max(1, round(hi / 255 * 100))
    if hi == lo:  # grey: warm white rather than a dull grey
        return 0xFFB46B, bright
    scale = 255 / hi
    boost = lambda c: int(max(0, min(255, (c - lo) / (hi - lo) * 255 * 0.85 + c * scale * 0.15)))
    return (boost(r) << 16) | (boost(g) << 8) | boost(b), bright


# ---------------------------------------------------------------- the loop

class Runner:
    """Owns the background state: which rules have fired, which lights we turned off, and so on."""

    def __init__(self, srv):
        self.srv = srv               # the server module: BULBS, CONFIG, cmd, each, scene, music_*
        self.fired = set()           # schedule keys already run today
        self.follow_off = []         # lights we turned off because the Mac went idle
        self.last_tick = time.time()
        self.paused = set()          # lights Adaptive Lighting leaves alone after a manual colour change
        self.next_adaptive = 0
        self.sync_saved = None       # light states to put back when screen sync ends

    def group_ips(self, g):
        groups = self.srv.CONFIG["groups"]
        return list(self.srv.BULBS) if g == -1 else [l["ip"] for l in groups[g]["lights"]]

    def status(self, ips):
        return self.srv.each(ips, lambda ip, i: self.srv.cmd(ip, "get_prop", "power", "bright", "color_mode", "rgb", "ct", "flowing")["result"])

    def manual_change(self, ips, power_on=False):
        """Called by the server on every command from the app: a colour or scene pauses Adaptive
        Lighting for those lights; turning a light on hands it back."""
        (self.paused.difference_update if power_on else self.paused.update)(ips)

    # -- schedules
    def check_schedules(self, s, now):
        for i, r in enumerate(s["schedules"]):
            if now.weekday() not in r["days"]:
                continue
            if r["when"] in ("sunrise", "sunset"):
                rise, _, set_ = day_times(s, now.date())
                at = (rise if r["when"] == "sunrise" else set_) + timedelta(minutes=r["offset"])
            else:
                h, m = map(int, r["when"].split(":"))
                at = now.replace(hour=h, minute=m, second=0, microsecond=0) + timedelta(minutes=r["offset"])
            key = (i, json.dumps(r, sort_keys=True), at.date())
            if at <= now < at + timedelta(minutes=2) and key not in self.fired:
                self.fired.add(key)
                self.run_action(r["do"], self.group_ips(r["group"]))

    def run_action(self, do, ips):
        srv = self.srv
        if do in ("on", "off"):
            srv.act({"action": "power", "on": do == "on", "bulbs": ips})
        elif do == "warm":
            srv.act({"action": "ct", "value": 2700, "bright": 60, "bulbs": ips})
        elif do.startswith("scene:"):
            name = do[6:]
            req = {"action": "scene", "name": name} if name in srv.SCENES else {"action": "scene_apply", "name": name}
            srv.act({**req, "bulbs": ips})

    # -- Adaptive Lighting: every 5 minutes, nudge white lights that are on towards the right temperature
    def check_adaptive(self, s, now):
        if not s["adaptive"] or time.time() < self.next_adaptive:
            return
        self.next_adaptive = time.time() + 300
        ct = adaptive_ct(now, s)
        for ip, st in self.status(self.srv.BULBS).items():
            # only lights that are on, in white mode, not running an effect and not set by hand
            if isinstance(st, list) and st[0] == "on" and st[2] == "2" and st[5] == "0" and ip not in self.paused \
                    and abs(int(st[4]) - ct) >= 100:
                self.srv.cmd(ip, "set_ct_abx", ct, "smooth", 5000)

    # -- follow the Mac: lights off when it goes idle or the lid closes, back on when you return
    def check_follow(self, s, woke):
        f = s["follow"]
        if not f["on"] or not IS_MAC:
            return
        idle = idle_seconds()
        away = lid_closed() or (idle is not None and idle > f["idle"] * 60)
        if away and not self.follow_off:
            on = [ip for ip, st in self.status(self.group_ips(f["group"])).items() if isinstance(st, list) and st[0] == "on"]
            if on:
                self.srv.act({"action": "power", "on": False, "bulbs": on})
                self.follow_off = on
        elif self.follow_off and (woke or (idle is not None and idle < 5)):
            self.srv.act({"action": "power", "on": True, "bulbs": self.follow_off})
            self.follow_off = []

    # -- screen sync: copy the screen's colour to the lights, a few times a second, over music mode
    def check_sync(self, s):
        want = IS_MAC and (s["sync"] == "always" or (s["sync"] == "videos" and video_playing()))
        if want and self.sync_saved is None:
            self.sync_saved = self.status(self.srv.BULBS)
            self.srv.music_start(self.srv.BULBS)
        elif not want and self.sync_saved is not None:
            self.srv.music_stop()
            self.restore(self.sync_saved)
            self.sync_saved = None
        if want:
            c = screen_colour()
            if c:
                self.srv.music_send(self.srv.BULBS, c[0], c[1])

    def restore(self, saved):
        """Put lights back how they were: off, a colour or a white."""
        for ip, st in saved.items():
            if not isinstance(st, list):
                continue
            try:
                if st[0] == "off":
                    self.srv.cmd(ip, "set_power", "off", "smooth", 500)
                elif st[2] == "1":
                    self.srv.cmd(ip, "set_scene", "color", int(st[3]), int(st[1]))
                else:
                    self.srv.cmd(ip, "set_scene", "ct", int(st[4]), int(st[1]))
            except OSError:
                pass

    def loop(self):
        while True:
            now_t = time.time()
            woke = now_t - self.last_tick > 30  # the loop sleeps 2-5 s, so a long gap means the Mac slept
            self.last_tick = now_t
            s, now = load_settings(), datetime.now()
            if now.hour == 0 and now.minute == 0:
                self.fired = {k for k in self.fired if k[2] >= now.date()}  # forget yesterday's rules
            for step in (lambda: self.check_schedules(s, now), lambda: self.check_adaptive(s, now),
                         lambda: self.check_follow(s, woke), lambda: self.check_sync(s)):
                try:
                    step()
                except Exception as e:  # one failing feature (a bulb offline, say) mustn't stop the others
                    print("automation:", repr(e), file=sys.stderr)
            time.sleep(0.4 if self.sync_saved is not None else 3)


runner = None


def start(srv):
    global runner
    runner = Runner(srv)
    threading.Thread(target=runner.loop, daemon=True).start()
    return runner
