"""Wi-Fi networks for Sam's SDR Scanner: reads what each network announces about its security. It never joins or disturbs one.
Copyright (C) 2026 Sam Brothers. Licensed under the GNU GPL, version 3 or later. It comes with no warranty.

NetworkManager asks the adapter for an ordinary scan, like any laptop does. iw then reads the details without needing root.
"""
import os, re, subprocess


def run(*cmd, timeout=40):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace", env={**os.environ, "LC_ALL": "C.UTF-8"})
        return r.returncode, r.stdout, r.stderr
    except (OSError, subprocess.SubprocessError) as e:
        return 1, "", str(e)


def adapters():
    """[(name, in use for the Pi's own connection?, on USB?)]"""
    out, name = [], ""
    for line in run("iw", "dev")[1].splitlines():
        m = re.match(r"\s+Interface (\S+)", line)
        if m:
            name = m[1]
            out.append([name, False, "/usb" in os.path.realpath(f"/sys/class/net/{name}/device")])
        elif re.match(r"\s+Unnamed", line):
            name = ""
        elif name and re.match(r"\s+ssid ", line):
            out[-1][1] = True
    return [tuple(x) for x in out]


def pick(wanted=""):
    """The adapter to scan with: the one asked for, or a spare one, so the Pi's own connection is left alone."""
    a = adapters()
    if wanted:
        return wanted if any(x[0] == wanted for x in a) else ""
    a.sort(key=lambda x: (x[1], not x[2]))
    return a[0][0] if a else ""


def text(s):
    """iw writes unusual letters as \\\\xNN."""
    b = re.sub(rb"\\x([0-9a-f]{2})", lambda m: bytes([int(m[1], 16)]), s.encode("utf-8", "surrogateescape"))
    return b.replace(b"\0", b"").decode("utf-8", "replace").strip()


def parse(dump):
    out, a, part = [], None, ""
    for line in dump.splitlines():
        m = re.match(r"BSS ([0-9a-f:]{17})", line)
        if m:
            a, part = {"bssid": m[1], "ssid": "", "freq": 0, "dbm": None, "ago": 0, "privacy": False, "wps": False, "locked": False, "rsn": None, "wpa": None}, ""
            out.append(a)
            continue
        if a is None:
            continue
        m = re.match(r"\t([A-Za-z][^:]*):\s?(.*)", line)
        if m:
            part, v = m[1], m[2]
            if part == "freq":
                a["freq"] = int(float(v))
            elif part == "signal":
                a["dbm"] = round(float(v.split()[0]))
            elif part == "last seen" and v.endswith("ms ago"):
                a["ago"] = int(v.split()[0]) / 1000
            elif part == "SSID":
                a["ssid"] = text(v)
            elif part == "capability":
                a["privacy"] = "Privacy" in v
            elif part in ("RSN", "WPA"):
                a[part.lower()] = {"group": "", "pair": "", "auth": "", "caps": ""}
            elif part == "WPS":
                a["wps"] = True
        m = re.search(r"\* ([^:]+):\s*(.*)", line)
        if m and part in ("RSN", "WPA") and a[part.lower()] is not None:
            k = {"Group cipher": "group", "Pairwise ciphers": "pair", "Authentication suites": "auth", "Capabilities": "caps"}.get(m[1].strip())
            if k:
                a[part.lower()][k] = m[2].strip()
        elif m and part == "WPS" and "locked" in m[1].lower():
            a["locked"] = "01" in m[2]
    return out


def channel(f):
    if f == 2484:
        return 14
    return (f - 2407) // 5 if f < 2500 else (f - 5950) // 5 if f >= 5945 else (f - 5000) // 5


def band(f):
    return "2.4" if f < 2500 else "6" if f >= 5945 else "5"


def security(a):
    """(short name, level: 0 bad, 1 weak, 2 fine, 3 best)"""
    r, w = a["rsn"], a["wpa"]
    if not r and not w:
        return ("WEP", 0) if a["privacy"] else ("Open", 0)
    if not r:
        return "WPA, outdated", 0
    s = r["auth"]
    if "OWE" in s:
        return "Open, but encrypted", 2
    if "802.1X" in s or "SUITE-B" in s.upper():
        return "WPA2/WPA3 Enterprise", 2
    sae, psk = "SAE" in s, "PSK" in s
    old = bool(w) or "TKIP" in r["pair"]
    if old:
        return "WPA2, also allows old WPA", 1
    return ("WPA2/WPA3", 2) if sae and psk else ("WPA3", 3) if sae else ("WPA2", 2)


def findings(aps):
    """What to fix on one of your own networks: [level, problem, evidence, fix]. Only things its broadcasts really show."""
    out, aps = {}, list(aps)

    def add(level, what, why, fix, a):
        out.setdefault(what, [level, what, why, fix, set()])[4].add(band(a["freq"]))
    for a in aps:
        name, level = security(a)
        r = a["rsn"] or {"caps": "", "auth": "", "pair": ""}
        if name == "Open":
            add("High", "No password and no encryption", "It announces no security at all", "Turn on WPA2 or WPA3. If it's a guest network, use Enhanced Open (OWE) if your router has it", a)
        elif name == "WEP":
            add("High", "Uses WEP, which was broken years ago", "It announces privacy without WPA", "Switch to WPA2 or WPA3, or replace the router", a)
        elif name == "WPA, outdated":
            add("High", "Uses the original WPA only", "It announces WPA without WPA2", "Switch to WPA2 or WPA3", a)
        elif level == 1:
            add("Medium", "Still allows old WPA or TKIP", "It announces both", "Choose WPA2 (AES) or WPA2/WPA3 only", a)
        if a["wps"] and not a["locked"] and level:
            add("Medium", "WPS is on", "It announces Wi-Fi Protected Setup", "Turn WPS off, unless you need it to add a device", a)
        if a["rsn"] and "MFP-capable" not in r["caps"] and "MFP-required" not in r["caps"]:
            add("Low", "No protection against forced disconnects", "It doesn't announce management frame protection", "Turn on protected management frames (802.11w), or WPA3", a)
        if name == "WPA2":
            add("Low", "WPA3 is off", "It announces WPA2 only", "Turn on WPA2/WPA3 if your devices still connect with it", a)
        if 2400 < a["freq"] < 2473 and channel(a["freq"]) not in (1, 6, 11):
            add("Speed", "Uses an in-between 2.4 GHz channel", f"It was heard on channel {', '.join(str(c) for c in sorted({channel(x['freq']) for x in aps if 2400 < x['freq'] < 2473} - {1, 6, 11}))}, which overlaps its neighbors", "Choose channel 1, 6 or 11 if your router lets you. This is about interference, not security", a)
    rank = {"High": 0, "Medium": 1, "Low": 2, "Speed": 3}
    return [[*x[:4], sorted(x[4], key=float)] for x in sorted(out.values(), key=lambda x: rank[x[0]])]


def scan(name):
    """(access points, error)"""
    code, _, err = run("nmcli", "device", "wifi", "rescan", "ifname", name)
    late = "not allowed immediately" in err or "previous scan" in err      # NetworkManager just scanned by itself, which is just as good
    code2, out, err2 = run("iw", "dev", name, "scan", "dump")
    aps = [a for a in parse(out) if a["ago"] < 120]
    if code2:
        return [], f"Can't read Wi-Fi: {(err2 or err).strip()[:120]}"
    if code and not late and not aps:
        return [], f"Can't scan for Wi-Fi: {err.strip()[:120]}"
    return aps, ""
