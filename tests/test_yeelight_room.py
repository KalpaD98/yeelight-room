"""Run with: python3 -m unittest discover tests

No real bulbs needed: a fake bulb on 127.0.0.1 answers the LAN protocol.
"""
import json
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


if __name__ == "__main__":
    unittest.main()
