"""Run with: python3 -m unittest discover tests

No real bulbs needed: a fake bulb on 127.0.0.1 answers the LAN protocol.
"""
import json
import struct
import os
import socket
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402
import yeelight  # noqa: E402


class FakeBulb:
    """Accepts connections like a bulb on port 55443, records commands, replies ok."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.port = self.sock.getsockname()[1]
        self.received = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                req = json.loads(conn.makefile().readline())
                self.received.append(req)
                result = ["on", "50", "2", "0", "2700", "0"] if req["method"] == "get_prop" else ["ok"]
                # a bulb may push a notification before the reply; the client must skip it
                conn.sendall(b'{"method":"props","params":{"power":"on"}}\r\n')
                conn.sendall((json.dumps({"id": req["id"], "result": result}) + "\r\n").encode())

    def close(self):
        self.sock.close()


CONFIG = {"title": "Test room", "groups": [
    {"name": "Desk", "art": "desk", "lights": [{"ip": "127.0.0.1", "name": "Desk", "style": "wall"}]}]}


class ClientTest(unittest.TestCase):
    def setUp(self):
        self.bulb = FakeBulb()
        self.patch = mock.patch.object(yeelight, "PORT", self.bulb.port)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.bulb.close()

    def test_cmd_skips_notifications(self):
        self.assertEqual(yeelight.cmd("127.0.0.1", "set_power", "on")["result"], ["ok"])
        self.assertEqual(self.bulb.received[0], {"id": 1, "method": "set_power", "params": ["on"]})

    def test_api_actions_reach_the_bulb(self):
        server.configure(server.validate(json.loads(json.dumps(CONFIG))))
        self.assertEqual(server.act({"action": "status"})["127.0.0.1"], ["on", "50", "2", "0", "2700", "0"])
        server.act({"action": "scene", "name": "relax"})
        self.assertEqual(self.bulb.received[-1]["params"], ["ct", 2700, 45])
        server.act({"action": "color", "rgb": 0x1FF0000, "bright": 30})  # out-of-range colour is masked
        self.assertEqual(self.bulb.received[-1]["params"], ["color", 0xFF0000, 30])

    def test_api_ignores_hosts_not_in_config(self):
        server.configure(server.validate(json.loads(json.dumps(CONFIG))))
        out = server.act({"action": "power", "on": True, "bulbs": ["10.9.9.9"]})
        self.assertEqual(list(out), ["127.0.0.1"])

    def test_unknown_action_and_scene(self):
        server.configure(server.validate(json.loads(json.dumps(CONFIG))))
        with self.assertRaises(KeyError):
            server.act({"action": "nope"})
        with self.assertRaises(KeyError):
            server.act({"action": "scene", "name": "nope"})


class ConfigTest(unittest.TestCase):
    def test_example_config_with_example_env(self):
        root = os.path.join(os.path.dirname(__file__), "..")
        env = {}
        with open(os.path.join(root, ".env.example")) as f:
            for line in f:
                if "=" in line and not line.startswith("#"):
                    k, v = line.strip().split("=", 1)
                    env[k] = v
        with mock.patch.dict(os.environ, env):
            cfg = server.load_config(os.path.join(root, "config.example.json"))
        self.assertEqual((cfg["title"], cfg["groups"][0]["lights"][0]["ip"]), ("Bedroom", "192.168.1.20"))

    def test_missing_env_value_is_explained(self):
        with mock.patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(ValueError, r"\.env"):
            server.validate(server.expand({"groups": [{"name": "A", "lights": [{"ip": "${NOT_SET_IP}"}]}]}))

    def test_load_env(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"KEEP": "real"}, clear=True):
            path = os.path.join(d, ".env")
            with open(path, "w") as f:
                f.write("# comment\nexport A_IP=10.0.0.9\nB='quoted value'\nKEEP=from-file\n\nbroken line\n")
            server.load_env(path)
            self.assertEqual((os.environ["A_IP"], os.environ["B"], os.environ["KEEP"]), ("10.0.0.9", "quoted value", "real"))
            server.load_env(os.path.join(d, "missing"))  # no .env is fine

    def test_defaults(self):
        cfg = server.validate({"groups": [{"name": "Room", "lights": [{"ip": "10.0.0.2"}]}]})
        self.assertEqual((cfg["title"], cfg["groups"][0]["art"]), ("My room", None))
        self.assertEqual(cfg["groups"][0]["lights"][0], {"ip": "10.0.0.2", "name": "10.0.0.2", "style": "table"})

    def test_rejects_bad_configs(self):
        bad = [
            {},
            {"groups": []},
            {"groups": [{"name": "A", "lights": []}]},
            {"groups": [{"name": "A", "lights": [{"ip": "bulb.local"}]}]},
            {"groups": [{"name": "A", "lights": [{"ip": "10.0.0.2"}, {"ip": "10.0.0.2"}]}]},
            {"groups": [{"name": "A", "lights": [{"ip": "10.0.0.2", "style": "neon"}]}]},
            {"groups": [{"name": "A", "art": "sofa", "lights": [{"ip": "10.0.0.2"}]}]},
        ]
        for cfg in bad:
            with self.subTest(cfg=cfg), self.assertRaises(ValueError):
                server.validate(cfg)

    def test_starter_config_keeps_addresses_in_env(self):
        bulbs = [{"ip": "10.0.0.2", "name": ""}, {"ip": "10.0.0.3", "name": "Lamp"}]
        cfg, env = yeelight.starter_config(bulbs)
        self.assertNotIn("10.0.0.2", json.dumps(cfg))
        self.assertEqual(env, "ROOM_TITLE=My room\nLIGHT_1_IP=10.0.0.2\nLIGHT_2_IP=10.0.0.3\n")
        with mock.patch.dict(os.environ, {"ROOM_TITLE": "My room", "LIGHT_1_IP": "10.0.0.2", "LIGHT_2_IP": "10.0.0.3"}):
            cfg = server.validate(server.expand(cfg))
        self.assertEqual([l["name"] for l in cfg["groups"][0]["lights"]], ["Light 1", "Lamp"])


class DiscoveryTest(unittest.TestCase):
    def test_parse_ssdp(self):
        reply = ("HTTP/1.1 200 OK\r\nCache-Control: max-age=3600\r\nLocation: yeelight://192.168.1.20:55443\r\n"
                 "id: 0x0000000000000001\r\nmodel: color4\r\nname: \r\nsupport: get_prop set_power set_scene\r\n")
        self.assertEqual(yeelight.parse_ssdp(reply), {
            "ip": "192.168.1.20", "id": "0x0000000000000001", "model": "color4", "name": "",
            "support": ["get_prop", "set_power", "set_scene"]})
        self.assertIsNone(yeelight.parse_ssdp("HTTP/1.1 200 OK\r\nLocation: http://router/\r\n"))


class VersionTest(unittest.TestCase):
    def test_version_follows_page(self):
        self.assertEqual(server.version(b"a"), server.version(b"a"))
        self.assertNotEqual(server.version(b"a"), server.version(b"b"))
        self.assertIn(b"__APP_VERSION__", server.read_page())  # the server fills this in


class FlowTest(unittest.TestCase):
    def test_flow_format(self):
        self.assertEqual(server.flow([(1000, server.RGB, 255, 50)], 1, 2), ["cf", 1, 2, "1000,1,255,50"])

    def test_alarm_due(self):
        a = {"on": True, "time": "00:10", "minutes": 20, "days": [5]}  # Saturday 00:10 starts Friday 23:50
        self.assertEqual(server.due(a, datetime(2026, 12, 18, 23, 50, 30)), datetime(2026, 12, 18, 23, 50))
        self.assertIsNone(server.due(a, datetime(2026, 12, 18, 23, 52)))
        self.assertIsNone(server.due({**a, "days": [4]}, datetime(2026, 12, 18, 23, 50, 30)))
        self.assertIsNone(server.due({**a, "on": False}, datetime(2026, 12, 18, 23, 50, 30)))

    def test_alarm_set_saves(self):
        server.configure(server.validate(json.loads(json.dumps(CONFIG))))
        with tempfile.TemporaryDirectory() as d, mock.patch.object(server, "ALARM_FILE", os.path.join(d, "a.json")):
            saved = server.act({"action": "alarm_set", "on": True, "time": "07:00", "minutes": 99, "days": [0, 9, 0]})
            self.assertEqual(saved, {"on": True, "time": "07:00", "minutes": 60, "days": [0]})
            self.assertEqual(server.load_alarm(), saved)


# ---------------------------------------------------------------- automations
import automations  # noqa: E402
from datetime import date, timezone, timedelta  # noqa: E402


class SunTest(unittest.TestCase):
    def test_london_midsummer(self):  # published times: sunrise 03:43, sunset 20:21 UTC
        rise, noon, set_ = automations.sun_times(date(2026, 6, 21), 51.51, -0.13, timezone.utc)
        self.assertLess(abs((rise - datetime(2026, 6, 21, 3, 43)).total_seconds()), 180)
        self.assertLess(abs((set_ - datetime(2026, 6, 21, 20, 21)).total_seconds()), 180)

    def test_polar_night(self):
        self.assertIsNone(automations.sun_times(date(2026, 12, 21), 80, 0, timezone.utc))

    def test_adaptive_curve(self):
        s = {**automations.DEFAULTS}  # no location: a 07:00 to 19:00 day
        at = lambda h, m=0: automations.adaptive_ct(datetime(2026, 3, 1, h, m), s)
        self.assertEqual(at(3), 2200)        # night
        self.assertEqual(at(7), 2700)        # sunrise
        self.assertEqual(at(13), 5000)       # midday
        self.assertEqual(at(19, 45), 2450)   # halfway through the evening fade
        self.assertLess(at(10), at(13))


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.p = mock.patch.object(automations, "SETTINGS_FILE", os.path.join(self.d.name, "s.json"))
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.d.cleanup()

    def test_save_and_validate(self):
        s = automations.save_settings({"lat": "51.5074", "lon": -0.1278, "adaptive": 1, "sync": "videos",
                                       "follow": {"on": True, "group": 5, "idle": 999}}, 2)
        self.assertEqual((s["lat"], s["lon"], s["adaptive"], s["sync"]), (51.51, -0.13, True, "videos"))
        self.assertEqual(s["follow"], {"on": True, "group": 1, "idle": 120})
        self.assertEqual(automations.load_settings()["sync"], "videos")
        for bad in ({"lat": 95, "lon": 0}, {"sync": "sometimes"}, {"schedules": [{"when": "25:00", "do": "on"}]},
                    {"schedules": [{"when": "sunset", "do": "dance"}]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                automations.save_settings(bad, 2)

    def test_schedule_cleaned(self):
        r = automations.clean_schedule({"when": "sunset", "offset": -500, "days": [6, 1, 9], "group": 7, "do": "warm"}, 2)
        self.assertEqual(r, {"when": "sunset", "offset": -180, "days": [1, 6], "group": -1, "do": "warm"})


class FakeServer:
    """Stands in for the server module so the automation loop can be tested without bulbs."""
    def __init__(self):
        self.BULBS = ["10.0.0.2", "10.0.0.3"]
        self.CONFIG = {"groups": [{"name": "A", "lights": [{"ip": "10.0.0.2"}]}, {"name": "B", "lights": [{"ip": "10.0.0.3"}]}]}
        self.SCENES = {"relax": None}
        self.calls = []

    def act(self, req):
        self.calls.append(req)


class ScheduleTest(unittest.TestCase):
    def test_fires_once_in_its_minute(self):
        srv, s = FakeServer(), {**automations.DEFAULTS, "schedules": [
            {"when": "22:30", "offset": 0, "days": list(range(7)), "group": 1, "do": "off"},
            {"when": "sunset", "offset": 30, "days": list(range(7)), "group": -1, "do": "scene:relax"}]}
        r = automations.Runner(srv)
        r.check_schedules(s, datetime(2026, 3, 1, 22, 29))
        self.assertEqual(srv.calls, [])
        r.check_schedules(s, datetime(2026, 3, 1, 22, 30, 10))
        r.check_schedules(s, datetime(2026, 3, 1, 22, 31))  # same minute window: not again
        self.assertEqual(srv.calls, [{"action": "power", "on": False, "bulbs": ["10.0.0.3"]}])
        r.check_schedules(s, datetime(2026, 3, 1, 19, 30, 5))  # no location: sunset is 19:00, plus 30 min
        self.assertEqual(srv.calls[-1], {"action": "scene", "name": "relax", "bulbs": ["10.0.0.2", "10.0.0.3"]})


class MacSignalsTest(unittest.TestCase):
    def test_video_playing(self):
        playing = '   pid 412(Google Chrome): [0x0001] 00:00:12 PreventUserIdleDisplaySleep named: "Video Wake Lock"\n'
        caffeinate = '   pid 99(caffeinate): [0x0002] 00:10:00 PreventUserIdleDisplaySleep named: "caffeinate command-line tool"\n'
        self.assertTrue(automations.video_playing(playing))
        chrome = '   pid 15044(Google Chrome): [0x0003] 00:00:04 NoDisplaySleepAssertion named: "Video Wake Lock"\n'
        self.assertTrue(automations.video_playing(chrome))
        audio = '   pid 15044(Google Chrome): [0x0004] 00:00:04 NoIdleSleepAssertion named: "Playing audio"\n'
        self.assertFalse(automations.video_playing(audio))
        self.assertFalse(automations.video_playing(caffeinate))

    def test_average_bmp_and_vivid(self):
        # a 2x1 24-bit BMP: one red pixel, one dark red pixel
        px = bytes([0, 0, 255, 0, 0, 128]) + b"\0\0"  # BGR BGR + row padding to 4 bytes
        header = b"BM" + struct.pack("<IHHI", 54 + len(px), 0, 0, 54)
        info = struct.pack("<IiiHHIIiiII", 40, 2, 1, 1, 24, 0, len(px), 0, 0, 0, 0)
        self.assertEqual(automations.average_bmp(header + info + px), (191, 0, 0))
        rgb, bright = automations.vivid((191, 0, 0))
        self.assertEqual((rgb >> 16, bright), (255, 75))
        self.assertEqual(automations.vivid((40, 40, 40)), (0xFFB46B, 16))  # grey becomes warm white


class SwapSidesTest(unittest.TestCase):
    def test_lamps_trade_places_and_names_stay(self):
        server.configure(server.validate({"groups": [
            {"name": "Desk", "lights": [{"ip": "10.0.0.1"}]},
            {"name": "Bed", "art": "bed", "lights": [{"ip": "10.0.0.2", "name": "Left"}, {"ip": "10.0.0.3", "name": "Right"}]}]}))
        bed = lambda view: [(l["ip"], l["name"]) for l in view["groups"][1]["lights"]]
        with tempfile.TemporaryDirectory() as d, mock.patch.object(automations, "SETTINGS_FILE", os.path.join(d, "s.json")):
            before = bed(server.act({"action": "config"}))
            self.assertEqual(before, [("10.0.0.2", "Left"), ("10.0.0.3", "Right")])
            self.assertEqual(bed(server.act({"action": "swap_sides", "group": 1})), [("10.0.0.3", "Left"), ("10.0.0.2", "Right")])
            self.assertEqual(bed(server.act({"action": "swap_sides", "group": 1})), before)
            with self.assertRaises(ValueError):
                server.act({"action": "swap_sides", "group": 2})


class CustomSceneTest(unittest.TestCase):
    def test_save_rejects_built_in_names(self):
        with self.assertRaises(ValueError):
            server.save_scene("Relax", {})
        with self.assertRaises(ValueError):
            server.save_scene("   ", {})


if __name__ == "__main__":
    unittest.main()


class LoginItemTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "launchd is macOS only")
    def test_plist_written_and_removed(self):
        import plistlib
        with tempfile.TemporaryDirectory() as d, mock.patch.object(automations, "PLIST", os.path.join(d, "a.plist")), \
                mock.patch.object(automations.subprocess, "run") as run, mock.patch.object(automations.threading, "Timer"):
            self.assertTrue(automations.set_login(True))
            with open(automations.PLIST, "rb") as f:
                p = plistlib.load(f)
            self.assertEqual((p["Label"], p["ProgramArguments"][1].endswith("server.py"), p["KeepAlive"]),
                             (automations.LABEL, True, True))
            self.assertEqual(run.call_args[0][0][:2], ["launchctl", "bootstrap"])
            self.assertFalse(automations.set_login(False))
