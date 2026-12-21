"""Small client for Yeelight's LAN control protocol (JSON lines over TCP 55443), plus discovery.

Command line:
  python3 yeelight.py discover                 list bulbs on your network
  python3 yeelight.py init                     write .env and config.json from the bulbs it finds
  python3 yeelight.py cert                     make a local certificate so the app also runs over HTTPS
  python3 yeelight.py send <ip|all> <method> [params...]
      e.g. python3 yeelight.py send all set_rgb 16711680 smooth 500

LAN Control must be switched on for each bulb in the Yeelight app.
"""
import json
import os
import socket
import sys

PORT = 55443
SSDP_ADDR = ("239.255.255.250", 1982)


def cmd(ip, method, *params, timeout=3):
    """Send one command to a bulb and return its reply, e.g. {"id": 1, "result": ["ok"]}."""
    with socket.create_connection((ip, PORT), timeout=timeout) as s:
        s.sendall((json.dumps({"id": 1, "method": method, "params": list(params)}) + "\r\n").encode())
        # bulbs may also push {"method": "props"} notifications; skip until our reply arrives
        for line in s.makefile():
            r = json.loads(line)
            if r.get("id") == 1:
                return r
    raise OSError(f"{ip} closed the connection without replying")


def parse_ssdp(text):
    """Turn one discovery reply into {"ip", "id", "model", "name", "support"}; None if it isn't a bulb."""
    h = {}
    for line in text.splitlines()[1:]:
        k, sep, v = line.partition(":")
        if sep:
            h[k.strip().lower()] = v.strip()
    loc = h.get("location", "")
    if not loc.startswith("yeelight://"):
        return None
    return {"ip": loc[len("yeelight://"):].split(":")[0], "id": h.get("id", ""), "model": h.get("model", ""),
            "name": h.get("name", ""), "support": h.get("support", "").split()}


def discover(timeout=3):
    """Ask every bulb on the local network to announce itself. Returns a list sorted by IP."""
    msg = 'M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1982\r\nMAN: "ssdp:discover"\r\nST: wifi_bulb\r\n'
    found = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP) as s:
        s.settimeout(timeout)
        for _ in range(2):  # UDP can drop; asking twice is cheap
            s.sendto(msg.encode(), SSDP_ADDR)
        try:
            while True:
                bulb = parse_ssdp(s.recvfrom(4096)[0].decode(errors="replace"))
                if bulb:
                    found[bulb["ip"]] = bulb
        except socket.timeout:
            pass
    return sorted(found.values(), key=lambda b: tuple(int(p) for p in b["ip"].split(".")))


def starter_config(bulbs):
    """A config with every bulb in one group, plus the .env lines holding their addresses.
    The config refers to ${LIGHT_1_IP} and so on, so addresses never end up in a versioned file."""
    cfg = {
        "title": "${ROOM_TITLE}",
        "port": 8770,
        "groups": [{
            "name": "Room",
            "art": None,
            "lights": [{"ip": f"${{LIGHT_{i + 1}_IP}}", "name": b["name"] or f"Light {i + 1}", "style": "table"}
                       for i, b in enumerate(bulbs)],
        }],
    }
    env = ["ROOM_TITLE=My room"] + [f"LIGHT_{i + 1}_IP={b['ip']}" for i, b in enumerate(bulbs)]
    return cfg, "\n".join(env) + "\n"


def local_hostname():
    """This computer's name on the local network, like "my-mac.local". On macOS socket.gethostname()
    can return an IP address when the router names the Mac, so ask macOS for its Bonjour name first."""
    import subprocess
    try:
        name = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True, timeout=3).stdout.strip()
    except OSError:
        name = ""
    name = name or socket.gethostname()
    return name if name.endswith(".local") or name.replace(".", "").isdigit() else name + ".local"


def make_cert(folder):
    """Create your own small certificate authority and a certificate for this computer, using the
    openssl tool that ships with macOS and Linux. Phones trust it once you install ca.crt. Valid for
    825 days, the longest iOS accepts. The private keys stay in `folder`, which git ignores."""
    import subprocess
    host = local_hostname()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("10.255.255.255", 1))  # no packet is sent; this just picks the LAN interface
        lan_ip = s.getsockname()[0]
    os.makedirs(folder, exist_ok=True)
    p = lambda n: os.path.join(folder, n)
    run = lambda *a: subprocess.run(["openssl", *a], check=True, capture_output=True)
    if not os.path.exists(p("ca.crt")):
        run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "825", "-keyout", p("ca.key"), "-out", p("ca.crt"),
            "-subj", "/CN=Yeelight Room local authority")
    with open(p("ext.cnf"), "w") as f:
        f.write(f"subjectAltName=DNS:localhost,DNS:{host},IP:127.0.0.1,IP:{lan_ip}\n"
                "extendedKeyUsage=serverAuth\nbasicConstraints=CA:FALSE\n")
    run("req", "-newkey", "rsa:2048", "-nodes", "-keyout", p("server.key"), "-out", p("server.csr"), "-subj", f"/CN={host}")
    run("x509", "-req", "-in", p("server.csr"), "-CA", p("ca.crt"), "-CAkey", p("ca.key"), "-CAcreateserial",
        "-days", "825", "-sha256", "-extfile", p("ext.cnf"), "-out", p("server.crt"))
    return host, lan_ip


def _config_ips():
    import server  # the server owns config loading (.env, ${NAME} values, checks)
    return [l["ip"] for g in server.load_config(server.config_path())["groups"] for l in g["lights"]]


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0
    if argv[0] == "discover":
        bulbs = discover()
        for b in bulbs:
            print(f"{b['ip']:<16} {b['model']:<12} {b['name'] or '(no name)'}")
        if not bulbs:
            print("No bulbs answered. Check they're on the same Wi-Fi and LAN Control is on in the Yeelight app.")
        return 0 if bulbs else 1
    if argv[0] == "init":
        here = os.path.dirname(os.path.abspath(__file__))
        path, env_path = os.path.join(here, "config.json"), os.path.join(here, ".env")
        for p in (path, env_path):
            if os.path.exists(p):
                print(f"{p} already exists; not overwriting it.")
                return 1
        bulbs = discover()
        if not bulbs:
            print("No bulbs answered. Check they're on the same Wi-Fi and LAN Control is on in the Yeelight app.")
            return 1
        cfg, env = starter_config(bulbs)
        with open(path, "w") as f:
            json.dump(cfg, f, indent=2)
            f.write("\n")
        with open(env_path, "w") as f:
            f.write(env)
        print(f"Found {len(bulbs)} light(s). Addresses are in .env, the layout in config.json (neither is committed).")
        print("Edit config.json to name and group them, then run: python3 server.py")
        return 0
    if argv[0] == "cert":
        here = os.path.dirname(os.path.abspath(__file__))
        host, ip = make_cert(os.path.join(here, "certs"))
        print(f"Made a certificate for {host} and {ip}. Restart the server, then on your phone:")
        print(f"  1. Open http://{host}:8770/ca.crt in Safari and allow the profile download.")
        print("  2. Settings > General > VPN & Device Management: install the profile.")
        print("  3. Settings > General > About > Certificate Trust Settings: turn it on.")
        print(f"  4. Use https://{host}:8771 from then on.")
        return 0
    if argv[0] == "send" and len(argv) >= 3:
        target, method, *raw = argv[1:]

        def parse(p):
            try:
                return json.loads(p)
            except ValueError:
                return p  # plain words like "smooth" or "on"
        for ip in (_config_ips() if target == "all" else [target]):
            print(ip, cmd(ip, method, *map(parse, raw)))
        return 0
    print(__doc__.strip())
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
