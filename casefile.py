"""Cases for Sam's SDR Scanner: records in-scope devices, keeps an audit log and seals the result.
Copyright (C) 2026 Sam Brothers. Licensed under the GNU GPL, version 3 or later. It comes with no warranty.

Each case is a folder in cases/ with:
  evidence.db        SQLite: case details, scope, every observation, and totals for everything else
  audit.jsonl        one line per event. Each line includes the hash of the line before it
  observations.csv, report.html, manifest.json       written when the case is sealed

Only devices listed in the case's scope are recorded one by one. Everything else is only counted, by type.
"""
import csv, datetime, hashlib, html, io, json, os, platform, re, shutil, sqlite3, subprocess, sys, time, zipfile
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
CASES = os.path.join(HERE, "cases")
VERSION = "0.3 lab"
FILES = ("evidence.db", "audit.jsonl", "observations.csv", "report.html")
FIELDS = (("number", 40), ("title", 100), ("examiner", 80), ("location", 120), ("basis", 20), ("authority", 300), ("notes", 2000))
BASIS = {"own": "The examiner owns the devices in scope", "permission": "Written permission from the owner"}
GENESIS = "0" * 64
LIMITS = (
    "This is a research tool. It hasn't been validated for casework. Confirm important findings with a second, validated tool.",
    "The radio listens to one band at a time, so transmissions on the other bands are missed. No observation doesn't mean no transmission.",
    "Bluetooth and radio IDs can be copied or faked. An ID shows what was broadcast, not who sent it.",
    "Some devices change their Bluetooth ID every few minutes, so one device can stop being recorded under its ID.",
    "Signal strength depends on walls, antennas and position. It isn't a measurement of distance.",
    "Device types and makers are worked out from what each device broadcasts, and can be wrong.",
    "Times come from this computer's clock. See “Clock synchronized” under Equipment.",
    "The audit log and hashes show changes only if the fingerprint was also kept somewhere else, such as in the examiner's notes.",
)


def utc(t=None):
    return datetime.datetime.fromtimestamp(time.time() if t is None else t, datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(1 << 20):
            h.update(b)
    return h.hexdigest()


def line_hash(entry):
    return hashlib.sha256(json.dumps({k: v for k, v in entry.items() if k != "hash"}, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def say(*cmd):
    """The first line a program prints, for the equipment list."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=8, errors="replace")
        return next((x.strip() for x in (r.stdout + "\n" + r.stderr).splitlines() if x.strip()), "")[:200]
    except (OSError, subprocess.SubprocessError):
        return ""


def equipment(bands):
    model = ""
    try:
        model = Path("/proc/device-tree/model").read_text().strip("\0\n ")
    except OSError:
        pass
    synced = say("timedatectl", "show", "-p", "NTPSynchronized", "--value")
    out = {"Tool": f"Sam's SDR Scanner, case mode {VERSION}", "Computer": model or platform.machine(), "System": f"{platform.system()} {platform.release()}", "Python": platform.python_version(),
           "SQLite": sqlite3.sqlite_version, "rtl_433": say("rtl_433", "-V") if shutil.which("rtl_433") else "not installed", "BlueZ": say("bluetoothctl", "--version") if shutil.which("bluetoothctl") else "not installed",
           "Radio bands": ", ".join(b + " MHz" for b in bands) or "none", "Clock synchronized": {"yes": "yes", "no": "NO"}.get(synced, "unknown"), "Time zone": datetime.datetime.now().astimezone().strftime("%Z (UTC%z)")}
    for f in sorted(os.listdir(HERE)):
        if f.endswith((".py", ".html")) or f == "lookup.json":
            out[f"SHA-256 of {f}"] = sha(os.path.join(HERE, f))
    return out


def folder(i):
    """A case's folder, or an error. The name never leads outside cases/."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,80}", str(i)) or not os.path.isdir(os.path.join(CASES, i)):
        raise KeyError(i)
    return os.path.join(CASES, i)


class Case:
    def __init__(self, i):
        self.id, self.dir = i, folder(i)
        self.path = os.path.join(self.dir, "evidence.db")
        self.info = dict(self.q("SELECT key, value FROM case_info"))
        self.scope = {(k, d): n for k, d, n in self.q("SELECT kind, device_id, name FROM scope WHERE removed_utc IS NULL")}
        self.here, self.raw = set(), {}
        last = self.audit()[-1]
        self.seq, self.prev = last["seq"], last["hash"]
        self.counted = self.q("SELECT COUNT(*) FROM observations")[0][0]

    def q(self, sql, args=()):
        c = sqlite3.connect(Path(self.path).as_uri() + "?mode=ro", uri=True, timeout=10)
        try:
            return c.execute(sql, args).fetchall()
        finally:
            c.close()

    def w(self, sql, args=()):
        c = sqlite3.connect(Path(self.path).as_uri() + "?mode=rw", uri=True, timeout=10)
        try:
            with c:
                c.execute(sql, args)
        finally:
            c.close()

    def audit(self):
        with open(os.path.join(self.dir, "audit.jsonl"), encoding="utf-8") as f:
            return [json.loads(x) for x in f if x.strip()]

    def note(self, event, detail=""):
        e = {"seq": self.seq + 1, "utc": utc(), "event": event, "detail": str(detail)[:2000], "prev": self.prev}
        e["hash"] = line_hash(e)
        with open(os.path.join(self.dir, "audit.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        self.seq, self.prev = e["seq"], e["hash"]

    def see(self, kind, key, event, now, dbm=None, data=None):
        """Saves one observation, if the device is in scope."""
        if (kind, key) not in self.scope:
            return
        self.w("INSERT INTO observations(utc, kind, device_id, event, rssi, data) VALUES(?,?,?,?,?,?)", (utc(now), kind, key, event, dbm, json.dumps(data, sort_keys=True, ensure_ascii=False) if data is not None else None))
        self.counted += 1

    def minute(self, now, kinds, near, raw):
        """Once a minute: totals by type, and signal strength plus any changed broadcast for in-scope Bluetooth devices."""
        c = sqlite3.connect(Path(self.path).as_uri() + "?mode=rw", uri=True, timeout=10)
        try:
            with c:
                c.executemany("INSERT INTO totals VALUES(?,?,?)", [(utc(now), g, n) for g, n in sorted(kinds.items())] or [(utc(now), "none", 0)])
        finally:
            c.close()
        for kind, key in list(self.scope):
            if kind == "bt" and key in near:
                self.see(kind, key, "signal", now, near[key])
                self.broadcast(key, now, raw.get(key))

    def broadcast(self, key, now, raw):
        if raw and self.raw.get(key) != raw and ("bt", key) in self.scope:
            self.raw[key] = raw
            self.see("bt", key, "broadcast", now, data=raw)

    def network(self, key, now, dbm, data):
        """A Wi-Fi network: what it announces about its security when that changes, otherwise just its signal."""
        if ("wifi", key) in self.scope:
            sig = json.dumps(data, sort_keys=True)
            new = self.raw.get("wifi " + key) != sig
            self.raw["wifi " + key] = sig
            self.see("wifi", key, "broadcast" if new else "signal", now, dbm, data if new else None)

    def presence(self, key, here, now, dbm):
        if ("bt", key) in self.scope and (key in self.here) != here:
            (self.here.add if here else self.here.discard)(key)
            self.see("bt", key, "arrived" if here else "left", now, dbm)

    def start(self, key, dbm, raw):
        """A device that was already here when the case opened. Stamped now, so nothing predates the case."""
        if ("bt", key) in self.scope:
            now = time.time()
            self.here.add(key)
            self.see("bt", key, "present at start", now, dbm)
            self.broadcast(key, now, raw)

    def set_scope(self, kind, key, name, on):
        if on and (kind, key) not in self.scope:
            self.w("INSERT INTO scope(added_utc, kind, device_id, name) VALUES(?,?,?,?)", (utc(), kind, key, name))
            self.scope[kind, key] = name
            self.note("Device added to scope", f"{name} ({key})")
        elif not on and (kind, key) in self.scope:
            self.w("UPDATE scope SET removed_utc=? WHERE kind=? AND device_id=? AND removed_utc IS NULL", (utc(), kind, key))
            name = self.scope.pop((kind, key))
            self.here.discard(key)
            self.raw.pop(key, None)
            self.raw.pop("wifi " + key, None)
            self.note("Device removed from scope", f"{name} ({key})")

    def seal(self):
        """Closes the case, writes the report and hashes everything. Returns the fingerprint."""
        self.note("Case closed", f"{self.counted} observations")
        self.w("INSERT OR REPLACE INTO case_info VALUES('closed', ?)", (utc(),))
        self.info["closed"] = self.q("SELECT value FROM case_info WHERE key='closed'")[0][0]
        s = io.StringIO()
        o = csv.writer(s)
        o.writerow(["id", "utc", "kind", "device_id", "name", "event", "rssi", "data"])
        names = {(k, d): n for k, d, n in self.q("SELECT kind, device_id, name FROM scope")}
        safe = lambda v: "'" + v if isinstance(v, str) and v[:1] in "=+-@\t\r" else v      # stops spreadsheets running text as a formula
        o.writerows([safe(v) for v in (i, t, k, d, names.get((k, d), ""), e, r, x)] for i, t, k, d, e, r, x in self.q("SELECT id, utc, kind, device_id, event, rssi, data FROM observations ORDER BY id"))
        with open(os.path.join(self.dir, "observations.csv"), "w", encoding="utf-8", newline="") as f:
            f.write(s.getvalue())
        self.note("Evidence hashed", "; ".join(f"{f} SHA-256 {sha(os.path.join(self.dir, f))}" for f in ("evidence.db", "observations.csv")))
        with open(os.path.join(self.dir, "report.html"), "w", encoding="utf-8") as f:
            f.write(self.report())
        m = {"case": self.info["number"], "tool": f"Sam's SDR Scanner, case mode {VERSION}", "sealed_utc": utc(), "algorithm": "SHA-256", "audit_entries": self.seq, "last_audit_hash": self.prev,
             "files": {f: {"sha256": sha(os.path.join(self.dir, f)), "bytes": os.path.getsize(os.path.join(self.dir, f))} for f in FILES}}
        p = os.path.join(self.dir, "manifest.json")
        with open(p + ".tmp", "w", encoding="utf-8") as f:
            json.dump(m, f, indent=1, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(p + ".tmp", p)                # the case counts as sealed only once this exists
        for f in (*FILES, "manifest.json"):
            os.chmod(os.path.join(self.dir, f), 0o444)
        return sha(p)

    def report(self):
        E = lambda x: html.escape(str(x if x is not None else "–"))
        i = self.info
        table = lambda head, body: "<table><tr>" + "".join(f"<th>{E(h)}</th>" for h in head) + "</tr>" + "".join("<tr>" + "".join(f"<td>{E(c)}</td>" for c in r) + "</tr>" for r in body) + "</table>"
        pairs = lambda d: '<table class="p">' + "".join(f"<tr><th>{E(k)}</th><td>{E(v)}</td></tr>" for k, v in d) + "</table>"
        kind = {"bt": "Bluetooth", "tire": "Tire sensor", "radio": "Radio device", "wifi": "Wi-Fi network"}
        scope = self.q("SELECT name, kind, device_id, added_utc, removed_utc FROM scope ORDER BY id")
        seen = {(k, d): r for k, d, *r in self.q("SELECT kind, device_id, COUNT(*), MIN(utc), MAX(utc), MIN(rssi), MAX(rssi), SUM(event='arrived'), SUM(event='left') FROM observations GROUP BY kind, device_id")}
        found = []
        for n, k, d in dict.fromkeys((n, k, d) for n, k, d, *_ in scope):
            r = seen.get((k, d))
            found.append((n, d, *(r[:3] if r else (0, "never heard", "")), f"{r[3]} to {r[4]}" if r and r[3] is not None else "–", f"{r[5]} / {r[6]}" if r and k == "bt" else "–"))
        tot = self.q("SELECT category, MAX(n), ROUND(AVG(n), 1), COUNT(*) FROM totals WHERE category != 'none' GROUP BY category ORDER BY 2 DESC")
        nets = []
        for key, data in self.q("SELECT device_id, data FROM observations WHERE id IN (SELECT MAX(id) FROM observations WHERE kind='wifi' AND event='broadcast' GROUP BY device_id)"):
            d = json.loads(data)
            nets += [(key, *f[:4], ", ".join(b + " GHz" for b in f[4])) for f in d["findings"]] or [(key, "–", "Nothing found", "From its broadcasts only", "–", "–")]
        breaks = [a for a in self.audit() if a["event"] in ("Recording interrupted", "Recording resumed", "Equipment problem")]
        return f"""<!DOCTYPE html><html lang="en"><meta charset="utf-8"><title>Case {E(i['number'])}</title><style>
body{{font:15px/1.5 system-ui,sans-serif;max-width:960px;margin:40px auto;padding:0 20px;color:#1b1f23;background:#fff}}h1{{font-size:26px;margin:0}}h2{{font-size:18px;margin:32px 0 8px;border-bottom:2px solid #1b1f23;padding-bottom:4px}}
table{{border-collapse:collapse;width:100%;font-size:13px}}th,td{{text-align:left;vertical-align:top;padding:6px 8px;border-bottom:1px solid #d5d9dd;overflow-wrap:anywhere}}.p th{{width:220px;font-weight:600}}.w{{background:#fff4d6;border:1px solid #d9a400;padding:10px 14px;border-radius:6px}}li{{margin:4px 0}}@media print{{body{{margin:0;max-width:none}}h2{{break-after:avoid}}tr{{break-inside:avoid}}}}</style>
<h1>Radio and Bluetooth observation report</h1><p>Case {E(i['number'])}{': ' + E(i['title']) if i.get('title') else ''}</p><p class="w"><b>Research tool.</b> {E(LIMITS[0])}</p>
<h2>Case</h2>{pairs([('Case number', i['number']), ('Title', i.get('title') or '–'), ('Examiner', i['examiner']), ('Location', i.get('location') or '–'), ('Authority', BASIS[i['basis']]), ('Authority details', i.get('authority') or '–'), ('Opened (UTC)', i['opened']), ('Closed (UTC)', i.get('closed')), ('Notes', i.get('notes') or '–')])}
<h2>Scope</h2><p>Only these devices were recorded one by one.</p>{table(('Name', 'Type', 'ID', 'Added (UTC)', 'Removed (UTC)'), [(n, kind[k], d, a, r) for n, k, d, a, r in scope])}
<h2>Method</h2><p>The tool listened passively. It didn't connect to, unlock or send commands to any device. Bluetooth and Wi-Fi scanning can send ordinary scan requests, which ask nearby devices for their public details. Radio signals were decoded by rtl_433 and Bluetooth broadcasts came from BlueZ. For each device in scope it saved arrivals and departures, signal strength once a minute, each changed broadcast, every decoded radio message, and what each Wi-Fi network announced. A Bluetooth device counts as gone after 90 seconds of silence.</p>
<h2>Observations</h2>{table(('Name', 'ID', 'Observations', 'First (UTC)', 'Last (UTC)', 'Signal, dBm or dB', 'Arrived / left'), found)}<p>Every observation is in evidence.db and observations.csv.</p>
{'<h2>Wi-Fi security</h2><p>From what each network in scope announced. It shows how the network is set up, not how strong its password is.</p>' + table(('Network', 'Level', 'Finding', 'Evidence', 'Fix', 'Bands'), nets) if nets else ''}
<h2>Everything heard, by type</h2><p>Devices counted each minute, including those in scope. The others weren't identified or saved one by one.</p>{table(('Type', 'Most at once', 'Average when heard', 'Minutes heard'), tot)}
<h2>Interruptions and problems</h2>{table(('UTC', 'Event', 'Detail'), [(a['utc'], a['event'], a['detail']) for a in breaks]) if breaks else '<p>None logged.</p>'}
<h2>Equipment and software</h2>{pairs(json.loads(i['equipment']).items())}
<h2>Limitations</h2><ul>{''.join(f'<li>{E(x)}</li>' for x in LIMITS[1:])}</ul>
<h2>Audit log</h2>{table(('No.', 'UTC', 'Event', 'Detail', 'Hash'), [(a['seq'], a['utc'], a['event'], a['detail'], a['hash'][:16] + '…') for a in self.audit()])}
<p>Each entry's hash covers the entry before it. Full hashes are in audit.jsonl, and the hash of every file is in manifest.json.</p></html>"""


def create(fields, scope, bands):
    f = {k: str(fields.get(k) or "").strip()[:n] for k, n in FIELDS}
    if not f["number"] or not f["examiner"] or f["basis"] not in BASIS or f["basis"] == "permission" and len(f["authority"]) < 5 or not scope:
        raise ValueError
    base = re.sub(r"[^a-z0-9]+", "-", f["number"].lower()).strip("-") or "case"
    i, n = base, 2
    while os.path.exists(os.path.join(CASES, i)):
        i, n = f"{base}-{n}", n + 1
    d = os.path.join(CASES, i)
    os.makedirs(d, mode=0o700)
    try:
        f.update(opened=utc(), equipment=json.dumps(equipment(bands)))
        c = sqlite3.connect(os.path.join(d, "evidence.db"))
        with c:
            c.execute("CREATE TABLE case_info(key TEXT PRIMARY KEY, value TEXT)")
            c.execute("CREATE TABLE scope(id INTEGER PRIMARY KEY, added_utc TEXT, removed_utc TEXT, kind TEXT, device_id TEXT, name TEXT)")
            c.execute("CREATE TABLE observations(id INTEGER PRIMARY KEY, utc TEXT, kind TEXT, device_id TEXT, event TEXT, rssi REAL, data TEXT)")
            c.execute("CREATE TABLE totals(utc TEXT, category TEXT, n INTEGER)")
            c.executemany("INSERT INTO case_info VALUES(?,?)", list(f.items()))
        c.close()
        first = {"seq": 1, "utc": utc(), "event": "Case opened", "detail": f"{f['number']}, examiner {f['examiner']}", "prev": GENESIS}
        first["hash"] = line_hash(first)
        with open(os.path.join(d, "audit.jsonl"), "w", encoding="utf-8") as a:
            a.write(json.dumps(first, ensure_ascii=False) + "\n")
        case = Case(i)
        case.note("Authority", BASIS[f["basis"]] + (f". {f['authority']}" if f["authority"] else ""))
        for (k, key), name in scope.items():
            case.set_scope(k, key, name, True)
        return case
    except BaseException:
        shutil.rmtree(d, ignore_errors=True)
        raise


def resume():
    """The case that was still open when the scanner last stopped, if any."""
    for i in sorted(os.listdir(CASES)) if os.path.isdir(CASES) else ():
        if os.path.exists(os.path.join(CASES, i, "evidence.db")) and not os.path.exists(os.path.join(CASES, i, "manifest.json")):
            case = Case(i)
            if case.info.get("closed"):          # stopped halfway through sealing
                case.seal()
                continue
            last = max(x for x in (case.q("SELECT MAX(utc) FROM totals")[0][0], case.q("SELECT MAX(utc) FROM observations")[0][0], case.audit()[-1]["utc"]) if x)
            case.note("Recording resumed", f"Nothing was recorded between {last} and now")
            return case


def sealed():
    out = []
    for i in os.listdir(CASES) if os.path.isdir(CASES) else ():
        p = os.path.join(CASES, i, "manifest.json")
        try:
            with open(p, encoding="utf-8") as f:
                m = json.load(f)
            out.append({"id": i, "number": str(m["case"]), "sealed": str(m["sealed_utc"]), "print": sha(p)})
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return sorted(out, key=lambda x: x["sealed"], reverse=True)


def verify(i):
    """Checks a sealed case. Returns [what was checked, passed?, detail] rows and the fingerprint."""
    d, out = folder(i), []
    p = os.path.join(d, "manifest.json")
    try:
        with open(p, encoding="utf-8") as f:
            m = json.load(f)
        for f in FILES:
            try:
                ok = sha(os.path.join(d, f)) == m["files"][f]["sha256"]
                out.append([f, ok, "unchanged since sealing" if ok else "CHANGED since sealing"])
            except OSError:
                out.append([f, False, "MISSING"])
        prev, n, bad = GENESIS, 0, ""
        try:
            with open(os.path.join(d, "audit.jsonl"), encoding="utf-8") as f:
                for n, x in enumerate(f, 1):
                    e = json.loads(x)
                    if e["seq"] != n or e["prev"] != prev or line_hash(e) != e["hash"]:
                        bad = f"breaks at entry {n}"
                        break
                    prev = e["hash"]
            if not bad and (n != m["audit_entries"] or prev != m["last_audit_hash"]):
                bad = "entries are missing or were added"
        except (OSError, ValueError, KeyError, TypeError):
            bad = f"can't be read after entry {n}"
        out.append(["Audit log chain", not bad, bad or f"all {n} entries link up"])
        extra = sorted(set(os.listdir(d)) - {*FILES, "manifest.json"})
        if extra:
            out.append(["Extra files", False, ", ".join(extra)[:300]])
        return {"rows": out, "print": sha(p)}
    except (OSError, ValueError, KeyError, TypeError):
        return {"rows": out + [["manifest.json", False, "missing or can't be read"]], "print": ""}


def pack(i):
    d = folder(i)
    if not os.path.exists(os.path.join(d, "manifest.json")):
        raise KeyError(i)
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        for f in (*FILES, "manifest.json"):
            if os.path.exists(os.path.join(d, f)):
                z.write(os.path.join(d, f), f"{i}/{f}")
    return b.getvalue()


if __name__ == "__main__":                       # check a case without the scanner: python3 casefile.py CASE
    if len(sys.argv) != 2:
        sys.exit("Usage: python3 casefile.py CASE     Cases: " + (", ".join(x["id"] for x in sealed()) or "none sealed yet"))
    try:
        r = verify(sys.argv[1])
    except KeyError:
        sys.exit("No such case.")
    for what, ok, detail in r["rows"]:
        print(("PASS  " if ok else "FAIL  ") + f"{what}: {detail}")
    print("Fingerprint: " + r["print"])
    sys.exit(not all(x[1] for x in r["rows"]))
