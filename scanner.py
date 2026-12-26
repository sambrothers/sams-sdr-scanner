#!/usr/bin/env python3
"""Sam's SDR Scanner: a live view of the Bluetooth and radio devices around you.
Copyright (C) 2026 Sam Brothers. Licensed under the GNU GPL, version 3 or later. It comes with no warranty.

Start: python3 scanner.py   Stop: Ctrl+C

Opens http://localhost:8092 in your browser. Tire sensors come from rtl_433, Bluetooth from bluetoothctl.
You choose which ones are yours. Those get names and history (mine.json, scanner.db).
Everyone else's are only counted: their IDs and names are never saved to disk.
The page also shows everything heard in the last hour, grouped by type, then forgets it.
Press Start on the page to record for as long as you choose. Outside a recording, no history is saved.
Options: --bands 315,433,915   which bands to visit (315, 345, 433, 915). Fewer bands means fewer misses.
         --port 9000            use a different port (normally 8092)
         --no-radio    --no-bluetooth    --no-browser    --help
"""
import argparse, collections, csv, hashlib, html, io, json, logging, logging.handlers, os, pty, re, shutil, signal, sqlite3, subprocess, sys, threading, time, traceback, urllib.error, urllib.parse, urllib.request, webbrowser
import casefile, classify, wifi
try:
    from PIL import Image, ImageChops
except ImportError:                      # only needed to judge how clean a photo's background is
    Image = None
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 8092
LEARN = 15 * 60          # how long the "which ones are mine?" lists stay open
CLOSE = -50              # dBm: how strong a phone's signal has to be to count as held next to the antenna
CHANGED = 180            # seconds before a quiet device that swaps its ID is dropped: it's probably back under a new one
NEAR = 90                # seconds before a quiet Bluetooth gadget counts as gone
MINE = os.path.join(HERE, "mine.json")
lock = threading.RLock()
start = time.time()
radio = {"on": False, "error": "", "heard": 0}
blue = {"on": False, "error": ""}
air_wifi = {"on": False, "error": "", "adapter": "", "next": 0}
nets = {}                                # Wi-Fi networks: name -> {"seen", "dbm", "n", "aps": {access point: what it announces}}
tires, bt = {}, {}                       # live only, kept in memory
learn = {"tire": 0, "bt": 0}             # learning is open until this time
count = {"tires": 0, "meters": 0, "other": 0}
life = []                                # kinds of things ever heard
air = {}                                 # other radio signals, kept in memory for AIR seconds
AIR = 60 * 60                            # how long things stay on screen
HOP = 20                 # seconds on each radio band
BANDS = {"315": "315M", "345": "345M", "433": "433.92M", "915": "915M"}
minutes = collections.deque(maxlen=180)  # [minute, bluetooth count, tire signals, {kind: count}]
hits = collections.deque(maxlen=20000)   # (time, band) of each radio signal, for the last hour
rec = {}                                 # the recording in progress: id, name, start, end
MAX_HOURS = 30 * 24
TEMP = 999999999                         # the number of a temporary session, which has its own database
last_tire = collections.deque(maxlen=20)
procs, stopping, bands_on = [], False, []
try:
    with open(MINE) as f:
        mine = json.load(f)
except (OSError, ValueError):
    mine = {"tire": {}, "bt": {}}
OWN = ("tire", "bt", "radio", "wifi")            # kinds of device you can mark as yours
for k_ in OWN:
    mine.setdefault(k_, {})
mine.setdefault("nest", {})              # your own Nest devices: the fixed ID each one announces -> its Bluetooth ID right now


KEEPS = (5, 15, 30, 60, 1440, 10080)      # minutes. The last two are 1 day and 1 week
# personal names on screen? minutes on screen? automatic downloads (off until you agree)? already warned?
prefs = {"names": False, "keep": 60, "logos": False, "images": False, "pages": False, "warned_pages": False, "warned_logos": False, "warned_images": False, "warned_own": False, "log": "warnings"}
try:
    with open(os.path.join(HERE, "settings.json")) as f:
        p_ = json.load(f)
    prefs.update({k: p_.get(k) is True for k in prefs if k not in ("keep", "log")}, log=p_.get("log") if p_.get("log") in ("off", "errors", "warnings", "normal", "everything") else "warnings", keep=p_.get("keep") if p_.get("keep") in KEEPS else 60)
except (OSError, ValueError, AttributeError):
    pass
FRESH = {"names": False, "keep": 60, "log": "warnings"}

# The program's own log: what went wrong, or everything it does. Never names or IDs of devices.
LEVELS = {"off": 100, "errors": logging.ERROR, "warnings": logging.WARNING, "normal": logging.INFO, "everything": logging.DEBUG}
LOG_FILE = os.path.join(HERE, "app.log")
LOG, trouble_count = logging.getLogger("scanner"), collections.Counter()


class Scrubbed(logging.Formatter):
    """Blanks out anything that looks like a device ID, and keeps each entry on one line."""
    def format(self, r):
        t = re.sub(r"(?i)\b(?:[0-9a-f]{2}[:_-]){5}[0-9a-f]{2}\b", "[ID]", super().format(r))
        return t.replace("\n", " | ")[:1500]


def log_setup():
    LOG.handlers.clear()
    LOG.propagate = False
    h = logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=500_000, backupCount=1, encoding="utf-8", delay=True)
    h.setFormatter(Scrubbed("%(asctime)s\t%(levelname)s\t%(message)s", "%Y-%m-%d %H:%M:%S"))
    LOG.addHandler(h)
    LOG.setLevel(LEVELS[prefs["log"]])


def tell(level, text):
    trouble_count[level] += level in ("error", "warning")
    getattr(LOG, level)(text)


def log_lines():
    out = []
    try:
        with open(LOG_FILE, encoding="utf-8", errors="replace") as f:
            for ln in f.readlines()[-500:]:
                p = ln.rstrip("\n").split("\t", 2)
                if len(p) == 3:
                    out.append(p)
    except OSError:
        pass
    return out


def log_clear():
    trouble_count.clear()
    for h in list(LOG.handlers):
        h.close()
    for f in (LOG_FILE, LOG_FILE + ".1"):
        if os.path.exists(f):
            os.remove(f)
    log_setup()


def live_keep():
    """Seconds that other people's devices stay on screen one by one. Never more than an hour:
    a longer list would show when people come and go. For 1 day and 1 week, see earlier()."""
    return min(prefs["keep"], 60) * 60


def save_prefs():
    with open(os.path.join(HERE, "settings.json"), "w") as f:
        json.dump(prefs, f)


# Logos: first the simple-icons library, then Wikimedia Commons. Only the maker's name is sent.
LOGO_URL = "https://cdn.jsdelivr.net/npm/simple-icons@16.41.0/icons/{}.svg"
LOGOS, PHOTOS = os.path.join(HERE, "logos"), os.path.join(HERE, "photos")
logo_names = set()


def picture(b):
    return "image/png" if b[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg" if b[:3] == b"\xff\xd8\xff" else "image/webp" if b[:4] == b"RIFF" and b[8:12] == b"WEBP" else \
        "image/svg+xml" if b.lstrip()[:5] in (b"<svg ", b"<?xml") else None


def find_logos():
    logo_names.clear()
    if os.path.isdir(LOGOS):
        logo_names.update(os.path.splitext(f)[0].lower() for f in os.listdir(LOGOS) if f.lower().endswith((".svg", ".png", ".jpg", ".webp")))


# Product pictures: Icecat's open product catalog for exact models, then Wikimedia Commons.
# Only a maker and a model or product line are ever sent, such as "LG OLED77C3AUA". Never a device's own name, ID or serial number.
ICECAT = "https://live.icecat.biz/api?"
ICECAT_USER = "openicecat-live"          # Icecat's public account. A free one of your own is better: icecat.com
COMMONS = "https://commons.wikimedia.org/w/api.php?"
AGENT = "SamsSDRScanner/1.0 (https://github.com/sambrothers/sams-sdr-scanner) python-urllib"
PRODUCTS = os.path.join(HERE, "products")
# product lines that are certain from what the device announces, even without a model number
LINES = [(r"nest protect", "Nest Protect"), (r"nest thermostat", "Nest Thermostat"), (r"nest cam", "Nest Cam"), (r"nvidia shield", "NVIDIA Shield TV"), (r"apple watch", "Apple Watch"), (r"litter", "Litter-Robot"), (r"tile tracker", "Tile tracker"), (r"lametric", "LaMetric Time"), (r"soundlink flex", "Bose SoundLink Flex")]
products = {}                            # key -> {"file", "title", "by", "license", "page"} or {"none": time}
wake = threading.Event()
image_job = {"error": "", "left": 0, "epoch": 0}


def exact(group, label, maker, model):
    """The real product this is, such as 'LG OLED77C3AUA' or 'Nest Protect'. Empty when it isn't certain."""
    if group in ("health", "police", "personal"):
        return ""
    if model and maker:
        return model if model.lower().startswith(maker.lower()) else f"{maker} {model}"
    return next((line for pat, line in LINES if re.search(pat, label, re.I)), "")


def load_products():
    try:
        with open(os.path.join(PRODUCTS, "credits.json"), encoding="utf-8") as f:
            products.update(json.load(f))
    except (OSError, ValueError):
        pass
    for p in products.values():          # found before product links existed: look once more, to get the page's address
        if p.get("license") == "from the maker's store" and not p.get("like") and "url" not in p:
            p["retry"] = 0


def save_products():
    os.makedirs(PRODUCTS, exist_ok=True)
    p = os.path.join(PRODUCTS, "credits.json")
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(products, f, indent=1, ensure_ascii=False)
    os.replace(p + ".tmp", p)


def web(url, limit):
    LOG.debug("Fetching " + url[:200])
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": AGENT}), timeout=20) as r:
        return r.read(limit)


class Busy(Exception):
    """Wikimedia's search is overloaded. Leave it alone for a while: the makers' own sites still work."""


resting = {"until": 0, "wait": 300}


def commons(search, limit=10):
    """Search results in order, each as (title, file type, picture address, credit)."""
    if time.time() < resting["until"]:
        raise Busy("Wikimedia Commons is overloaded")
    for pause in (0, 5):                 # when it's busy it says so instead of answering: wait and ask once more
        time.sleep(pause)
        d = json.loads(web(COMMONS + urllib.parse.urlencode({
        "action": "query", "format": "json", "generator": "search", "gsrnamespace": 6, "gsrlimit": limit, "gsrsearch": search, "prop": "imageinfo",
        "iiprop": "url|mime|extmetadata", "iiextmetadatafilter": "LicenseShortName|Artist", "iiurlwidth": 330}), 2_000_000))
        if "query" in d or "batchcomplete" in d:
            resting["wait"] = 300
            break
    else:
        why = str((d.get("error") or {}).get("code") or list(d))[:80]
        resting["until"], mins = time.time() + resting["wait"], resting["wait"] // 60
        resting["wait"] = min(3600, resting["wait"] * 2)
        tell("warning", f"Wikimedia Commons said {why}. Leaving it alone for {mins} minutes.")
        raise Busy(why)
    out = []
    for p in sorted(d.get("query", {}).get("pages", {}).values(), key=lambda p: p.get("index", 99)):
        i, (title, _, ext) = (p.get("imageinfo") or [{}])[0], re.sub(r"^File:", "", p.get("title", "")).rpartition(".")
        meta, url = i.get("extmetadata") or {}, i.get("thumburl", "")
        lic = str((meta.get("LicenseShortName") or {}).get("value", ""))
        if lic and re.match(r"https://(thumb|upload)\.wikimedia\.org/", url):
            by = html.unescape(re.sub(r"<[^>]+>", "", str((meta.get("Artist") or {}).get("value", "")))).strip()
            out.append((title, ext.lower(), url, {"title": title[:120], "by": " ".join(by.split())[:80] or "Unknown author", "license": lic[:40], "page": i.get("descriptionurl", "")}))
    return out


SKIP = re.compile(r"logo|store|building|headquarters|office\b|factory|advert|portrait|people|conference|sign\b|screenshot|map\b|museum|booth|packag|unbox|selfie|mirror|back|bottom|inside|teardown|circuit|\bboard|dot matrix|batter|damaged|diagram|patent|drawing|crash|broken|\bIFA\b|\bCES\b", re.I)


def find_product(query):
    """Photos whose title names the product, best first."""
    words, found = [w for w in re.split(r"[^\w-]+", query.lower()) if len(w) > 1 or w.isdigit()], []
    for title, _, url, credit in commons("filetype:bitmap " + query, 20):
        score = sum(re.search(r"\b" + re.escape(w) + r"(s\b|\b)", title, re.I) is not None for w in words)
        if score == len(words) and not SKIP.search(title):
            found.append((len(title), url, credit))          # short titles are usually plain product shots
    return [f[1:] for f in sorted(found, key=lambda f: f[0])][:8]


def plain(im):
    """How much of the photo's edge is white or see-through, from 0 to 1. Maker photos score near 1, snapshots near 0."""
    im = im.convert("RGBA")
    im.thumbnail((160, 160))
    (w, h), px = im.size, im.load()
    m = max(2, min(w, h) // 25)
    edge = [px[x, y] for y in range(h) for x in range(w) if x < m or y < m or x >= w - m or y >= h - m]
    return sum(a < 16 or min(r, g, b) >= 236 and max(r, g, b) - min(r, g, b) <= 12 for r, g, b, a in edge) / len(edge)


def tidy_photo(b):
    """(clean background?, the photo trimmed so the product fills it)"""
    if not Image:
        return False, b
    im = Image.open(io.BytesIO(b))
    im.thumbnail((1200, 1200))
    if plain(im) < .8:
        return False, b
    im = im.convert("RGBA")
    flat = Image.new("RGBA", im.size, "white")
    flat.alpha_composite(im)
    flat = flat.convert("RGB")
    box = ImageChops.difference(flat, Image.new("RGB", flat.size, "white")).convert("L").point(lambda v: 255 if v > 24 else 0).getbbox()
    if box:
        flat = flat.crop(box)
    flat.thumbnail((300, 300))
    out = io.BytesIO()
    flat.save(out, "PNG")
    return True, out.getvalue()


def find_logo(name):
    """A maker's logo: the file title has to be the name, 'logo' and nothing else that matters. Newest wins."""
    words, best = set(re.findall(r"\w+", name.lower())), None
    for title, ext, url, credit in commons(" ".join("intitle:" + w for w in ["logo", *sorted(words)]), 20):
        t = set(re.findall(r"[^\W_]+", title.lower()))
        rest = {w for w in t - words if not re.fullmatch(r"logos?|\d+|black|white|blue|red|green|color|colour|notag|new|current|wordmark|brand|company|inc|corporation|corp|svg|the|of|full|vector", w)}
        if words <= t and not rest:
            year = max([int(y) for y in re.findall(r"(?:19|20)\d\d", title)] or [2015])
            if not best or (year, ext == "svg") > best[0]:
                best = ((year, ext == "svg"), url, credit)
    return best and best[1:]


# names that mean something else on their own
FULL = {"August": "August Home", "Ring": "Ring Inc", "Tile": "Tile Inc", "Whisker": "Litter Robot"}
KEEP_MISS = 7 * 86400                 # new products turn up, so look again after a week


def missing(key, now):
    """True if this hasn't been looked up yet, or came up empty a week ago. v 3: earlier misses don't count, there are more places to look now."""
    p = products.get(key)
    return not p or p.get("retry", now) < now or "title" in p and not key.startswith("logo:") and not p.get("neat") or "none" in p and (p.get("v") != 3 or now - p["none"] > KEEP_MISS)


def store(folder, name, b):
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, name), "wb") as f:
        f.write(b)


EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/svg+xml": ".svg"}


def get_logo(name, k):
    try:
        b = web(LOGO_URL.format(re.sub(r"[^a-z0-9]", "", name.lower())), 200_000)
        if picture(b) == "image/svg+xml":
            store(LOGOS, k + ".svg", b)
            return {"logo": 1}
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
    hit = find_logo(FULL.get(name, name))
    b = hit and web(hit[0], 3_000_000)
    if b and picture(b) in EXT:
        store(LOGOS, k + EXT[picture(b)], b)
        return hit[1]


def icecat(maker, model):
    """The maker's own photo of this exact model, if the open catalog has it."""
    codes = [model]
    if maker == "Sony" and model.startswith(("WH-", "WF-")):
        codes += [model.replace("-", "") + e for e in ("B.CE7", "S.CE7")]
    for c in codes:
        try:
            d = json.loads(web(ICECAT + urllib.parse.urlencode({"lang": "EN", "shopname": ICECAT_USER, "Brand": maker, "ProductCode": c, "content": "title,image"}), 1_000_000)).get("data") or {}
        except urllib.error.HTTPError as e:
            if e.code in (400, 403, 404):        # not in the catalog, or only for paying members
                continue
            raise
        url = str((d.get("Image") or {}).get("Pic500x500") or "")
        if url.startswith("https://images.icecat.biz/") and "/img/brand/" not in url:      # /brand/ is only a logo
            return url, {"title": str(d.get("Title") or f"{maker} {c}")[:120], "by": maker, "license": "Open Icecat catalog", "page": "https://icecat.biz/"}


# Makers whose own online store can be searched by product name
STORES = {"Levoit": "levoit.com", "LaMetric": "store.lametric.com", "Notta": "shop.notta.ai/en-us", "Whisker": "www.litter-robot.com", "Etekcity": "etekcity.com", "Anker": "www.anker.com", "Wyze": "www.wyze.com"}
# Exact models with a known product page
PAGES = {"Govee H70C5": "https://us.govee.com/products/christmas-string-lights-2", "NVIDIA Shield TV": "https://www.nvidia.com/en-us/shield/shield-tv-pro/"}
# Makers' own websites. Any other maker gets a web search instead of a guess.
SITES = {classify.slug(k): v for k, v in {
    "Amazon": "www.amazon.com", "Anker": "www.anker.com", "Apple": "www.apple.com", "Audi": "www.audiusa.com", "August": "august.com", "BMW": "www.bmwusa.com", "Beats": "www.beatsbydre.com", "Bose": "www.bose.com",
    "Brother": "www.brother-usa.com", "Canon": "www.usa.canon.com", "Chamberlain": "www.chamberlain.com", "DJI": "www.dji.com", "Dell": "www.dell.com", "Epson": "epson.com", "Espressif": "www.espressif.com", "Etekcity": "etekcity.com",
    "Fitbit": "www.fitbit.com", "Ford": "www.ford.com", "Garmin": "www.garmin.com", "GoPro": "gopro.com", "Google": "store.google.com", "Govee": "us.govee.com", "HP": "www.hp.com", "Haier": "www.haier.com", "Honda": "www.honda.com",
    "Hyundai": "www.hyundaiusa.com", "JBL": "www.jbl.com", "Kia": "www.kia.com", "Kwikset": "www.kwikset.com", "LG": "www.lg.com", "LIFX": "www.lifx.com", "LaMetric": "lametric.com", "Levoit": "levoit.com", "Logitech": "www.logitech.com",
    "Microsoft": "www.microsoft.com", "NVIDIA": "www.nvidia.com", "Nintendo": "www.nintendo.com", "Nissan": "www.nissanusa.com", "Notta": "www.notta.ai", "Philips Hue": "www.philips-hue.com", "PlayStation": "www.playstation.com",
    "Ring": "ring.com", "Roku": "www.roku.com", "Samsung": "www.samsung.com", "Schlage": "www.schlage.com", "Sonos": "www.sonos.com", "Sony": "www.sony.com", "Subaru": "www.subaru.com", "Tesla": "www.tesla.com", "Tile": "www.tile.com",
    "Toyota": "www.toyota.com", "Tuya": "www.tuya.com", "Volvo": "www.volvocars.com", "WHOOP": "www.whoop.com", "Whisker": "www.litter-robot.com", "Wyze": "www.wyze.com", "Yale": "shopyalehome.com", "ecobee": "www.ecobee.com", "iRobot": "www.irobot.com", "iHome": "www.ihome.com"}.items()}


# Product pages worth going straight to
DIRECT = [(re.compile(p, re.I), u) for p, u in (
    (r"tesla.*model ?3", "https://www.tesla.com/model3"), (r"tesla.*model ?y", "https://www.tesla.com/modely"), (r"tesla.*model ?s\b", "https://www.tesla.com/models"), (r"tesla.*model ?x", "https://www.tesla.com/modelx"),
    (r"cybertruck", "https://www.tesla.com/cybertruck"), (r"nest protect", "https://store.google.com/product/nest_protect_2nd_gen"), (r"apple watch", "https://www.apple.com/watch/"), (r"iphone", "https://www.apple.com/iphone/"),
    (r"ipad", "https://www.apple.com/ipad/"), (r"airpods", "https://www.apple.com/airpods/"), (r"apple tv", "https://www.apple.com/apple-tv-4k/"), (r"airtag", "https://www.apple.com/airtag/"),
    (r"bose soundlink flex$", "https://www.bose.com/p/speakers/bose-soundlink-flex-bluetooth-speaker/SLFLX-SPEAKERWIRELESS.html"))]
ALSO_CALLED = {"LUH-M101S": "OasisMist 1000S"}       # model numbers the maker's own site doesn't use


found = {}                               # ("page" or "site", key) -> {"url", "source": "you", "found" or "none", "at"}. Kept in the database
wanted = {}                              # what still has to be looked up: same keys -> (name, what to search for, the maker's domain, when last heard)


def bare(host):
    return host.lower().removeprefix("www.")


def product(maker, find, said):
    """The product, taken from the name you gave your own device when it doesn't say so itself."""
    said = re.sub(r"^.{1,40}?['’]s\b\s*", "", said)      # never a person's name
    if said and not find:
        b = classify.brand(said, "", "")[0]
        if b and (re.search(r"\d", said) or any(p.search(said) for p, _ in DIRECT)):
            return maker or b, said if b.lower() in said.lower() or b != maker else f"{b} {said}"
        if maker and any(p.search(f"{maker} {said}") for p, _ in DIRECT):
            return maker, f"{maker} {said}"
    return maker, find


def page_key(find, said):
    """Links are saved by product, so they work for every one of them. An unidentified device of yours goes by the name you gave it."""
    return classify.slug(find) if find else "my-" + classify.slug(said) if said else ""


def links(maker, find, k, said="", ask=True):
    """Where the maker's and the product's names lead: [address, True if it goes to the page and False if it's a search].
    What isn't known yet is noted in wanted, for page_loop. said is the name you gave a device of yours."""
    search = lambda q, go=False: ["https://duckduckgo.com/?" + urllib.parse.urlencode({"q": ("\\" if go else "") + q}), go]      # the backslash opens the first result
    maker, find = product(maker, find, said)
    m, to, now = classify.slug(maker) if maker else "", {}, time.time()
    site = found.get(("site", m), {})
    host = SITES.get(m) or urllib.parse.urlsplit(site.get("url", "")).netloc
    if maker:
        to["site"] = [f"https://{host}/", True] if host else search(maker + " official website")
        if not host and ask and stale(site):
            wanted["site", m] = (maker, maker + " official website", "", now)
    key = page_key(find, said)
    have = found.get(("page", key), {})
    if have.get("url"):
        to["page"] = [have["url"], True]
    elif find:
        p = products.get(k, {})
        page = PAGES.get(find) or next((u for pat, u in DIRECT if pat.search(find)), "") or ("" if p.get("like") else p.get("url"))
        name = find
        for a, b in ALSO_CALLED.items():
            name = name.replace(a, b)
        q = f"{name} site:{bare(host)}" if host else name
        to["page"] = [page, True] if page else search(q, bool(host) and have.get("source") != "none")
        if not page and host and ask and stale(have):
            wanted["page", key] = (find, q, bare(host), now)
    return to


def stale(have):
    """Look things up once. Only something that wasn't found gets another try, a week later."""
    return not have or have["source"] == "none" and time.time() - have["at"] > KEEP_MISS


def keep_link(kind, key, name, url, source):
    found[kind, key] = {"name": name, "url": url, "source": source, "at": time.time()}
    log("INSERT OR REPLACE INTO links VALUES(?,?,?,?,?,?)", (kind, key, name, url, source, time.time()))


def load_links():
    fixes.update(rows("SELECT key, title FROM names"))
    for kind, key, name, url, source, at in rows("SELECT * FROM links"):
        found[kind, key] = {"name": name, "url": url, "source": source, "at": at}
    old = mine.pop("web", None)                  # links from before they were kept in the database
    for k, u in (old or {}).items():
        if k in mine["bt"]:
            keep_link("page", page_key(product("", "", mine["bt"][k])[1], mine["bt"][k]), mine["bt"][k], u, "you")


def look_up(kind, name, q, host):
    """The first result from DuckDuckGo's lookup service, if it's on the maker's own site. Otherwise nothing."""
    d = json.loads(web("https://api.duckduckgo.com/?" + urllib.parse.urlencode({"q": "\\" + q, "format": "json", "no_redirect": 1, "no_html": 1, "t": "sams-sdr-scanner"}), 500_000))
    u = str(d.get("Redirect") or "")
    a = urllib.parse.urlsplit(u)
    at = bare(a.netloc)
    if not re.fullmatch(LINK, u, re.I) or len(u) > 500:
        return ""
    if kind == "site":                           # the maker's name has to be in the address, so not a shop or an encyclopedia
        word = re.sub(r"[^a-z0-9]", "", name.lower())
        return f"https://{a.netloc}/" if len(word) > 1 and at.split(".")[-2].replace("-", "") in (word, word + "home", word + "usa", word + "us", word + "tech", word + "smart", "get" + word, "shop" + word) else ""
    return u if (at == host or at.endswith("." + host)) and len(a.path) > 1 else ""


LINK = r"https?://[\w.-]+\.[a-z]{2,}(:\d+)?(/[^\s\"'<>]*)?"


def page_loop():
    """Finds each new product's page once, one at a time, and only while the switch is on."""
    wait = 0
    while not stopping:
        time.sleep(3)
        with lock:
            now = time.time()
            for w in [w for w, v in wanted.items() if now - v[3] > 600 or not stale(found.get(w, {}))]:
                del wanted[w]
            if not prefs["pages"] or not wanted or now < wait:
                continue
            (kind, key), (name, q, host, _) = min(wanted.items(), key=lambda t: t[0][0] != "site")      # makers first: products are searched on their sites
            epoch = image_job["epoch"]
        try:
            u = look_up(kind, name, q, host)
        except Exception as e:                   # one bad answer must never stop the rest
            wait = time.time() + 900
            tell("warning", f"Looking up the page for {name} failed, trying again in 15 minutes: {type(e).__name__} {e}")
            continue
        with lock:
            if image_job["epoch"] == epoch and prefs["pages"]:       # not if everything was erased meanwhile
                keep_link(kind, key, name, u, "found" if u else "none")
                LOG.info(f"Page for {name}: {u or 'not found'}")


# What to show when a device doesn't say which model it is: a similar one, always marked as similar
KINDS = {"lock": ("lock", "smart lock"), "garage": ("garage door opener", "garage door opener"), "camera": ("camera", "security camera"), "alarm": ("smoke detector", "smoke detector"), "light": ("lamp", "smart bulb"), "climate": ("thermostat", "thermostat"),
         "appliance": ("appliance", "home appliances"), "tv": ("TV", "television set"), "audio": ("speaker", "bluetooth speaker"), "watch": ("watch", "smartwatch"), "phone": ("phone", "smartphone"), "computer": ("laptop", "laptop"),
         "office": ("printer", "printer"), "vehicle": ("car", "electric car"), "tag": ("tracker", "key finder"), "weather": ("weather station", "weather station"), "tire": ("tire pressure sensor", "tire pressure sensor"), "remote": ("remote control", "remote control")}
SPECIAL = [(r"^tesla", "Tesla Model 3", ""), (r"airplay|apple tv", "Apple TV 4K", ""), (r"apple phone|iphone", "iPhone 16", "smartphone"), (r"find my", "AirTag", "key finder"), (r"apple earbuds", "AirPods", "earbuds"), (r"plug|outlet", "", "smart plug"), (r"humidifier", "+humidifier", "humidifier"),
           (r"recorder", "", "digital voice recorder"), (r"gas meter", "", "gas meter"), (r"water meter", "", "water meter"), (r"electric meter", "", "electricity meter"), (r"whoop|fitness", "", "fitness tracker"), (r"doorbell", "+doorbell", "video doorbell"), (r"led light strip", "", "LED strip"),
           (r"clock", "", "digital clock"), (r"nest protect", "Nest Protect", "smoke detector"), (r"tile", "Tile tracker", "key finder"), (r"earbuds$", "+earbuds", "earbuds")]


def similar(group, label, maker):
    """Searches for a similar product: the same maker's first, then any typical one."""
    if group in ("health", "police", "personal", "unknown", "nest") or label.endswith(" device") and "office" not in label:
        return []
    own, kind = KINDS.get(group, ("", ""))
    own = f"{maker} {own}" if maker and own else ""
    for pat, o, k in SPECIAL:
        if re.search(pat, f"{maker} {label}", re.I):
            own, kind = (f"{maker} {o[1:]}" if maker else "") if o.startswith("+") else o, k
            break
    return [q for q in dict.fromkeys((own, kind)) if q]


def store_photo(maker, want, exactly):
    """A product photo from the maker's own online store."""
    if maker not in STORES:
        return None
    try:
        d = json.loads(web(f"https://{STORES[maker]}/search/suggest.json?" + urllib.parse.urlencode({"q": want, "resources[type]": "product", "resources[limit]": 4}), 4_000_000))
        for p in d["resources"]["results"]["products"]:
            title, url = str(p.get("title") or ""), str(p.get("image") or "")
            if url.startswith("https://cdn.shopify.com/") and not re.search(r"filter|refurb|replacement|bundle|case|cable| \+ ", title, re.I) and (not exactly or all(w in title.lower() for w in want.lower().split())):
                path = str(p.get("url") or "").partition("?")[0]
                return url + ("&" if "?" in url else "?") + "width=250", {"title": title[:120], "by": maker, "license": "from the maker's store", "page": f"https://{STORES[maker].split('/')[0]}/",
                                                                         **({"url": f"https://{STORES[maker].split('/')[0]}{path}"} if re.fullmatch(r"(/[a-z-]{2,5})?/products/[\w%.-]+", path) else {})}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None                      # this store is closed to us today: the other sources still count


def page_photo(find):
    """The main photo on a product's own page."""
    if find not in PAGES:
        return None
    try:
        m = re.search(r'<meta[^>]+property="og:image"[^>]+content="([^"]+)"', web(PAGES[find], 3_000_000).decode("utf-8", "replace"))
        url = html.unescape(m[1]) if m else ""
        url = "https:" + url if url.startswith("//") else url.replace("http://", "https://", 1)
        if url.startswith("https://"):
            return url, {"title": find, "by": find.split()[0], "license": "from the maker's site", "page": PAGES[find]}
    except OSError:
        return None


FROM_MAKER = ("Open Icecat catalog", "from the maker's store", "from the maker's site")


def get_product(q, k):
    """The exact product if the device says what it is, otherwise a similar one, marked as similar."""
    find, maker, model, is_exact, alike = q
    tries = []
    if is_exact:
        tries += [lambda: icecat(maker, model) if model else None, lambda: page_photo(find), lambda: store_photo(maker, model or find, True), lambda: find_product(find)]
    n = len(tries)
    if maker in STORES and alike:
        tries.append(lambda: store_photo(maker, alike[0].replace(maker, "").strip(), False))
    tries += [lambda q=q: find_product(q) for q in alike if q != find]
    trouble = None
    for i, t in enumerate(tries):
        try:
            hits = t() or []
            for url, credit in hits if isinstance(hits, list) else [hits]:
                b = web(url, 8_000_000)
                if picture(b) not in ("image/png", "image/jpeg", "image/webp"):
                    continue
                neat, b = tidy_photo(b)
                if not neat and credit["license"] not in FROM_MAKER:
                    time.sleep(.5)
                    continue             # somebody's snapshot: keep looking
                store(PRODUCTS, k, b)
                credit = {**credit, "neat": True}
                if i < n:
                    return credit
                return {**credit, "like": True, **({"retry": time.time() + 3600} if trouble and is_exact else {})}      # look for the exact one again later
        except Exception as e:
            trouble = e                  # try the next place, but remember it wasn't a real miss
    if trouble:
        raise trouble


def pics_changed():
    """So the page notices when you swap a picture."""
    return int(max([v["mine"] for v in products.values() if "mine" in v], default=0))


def set_picture(what, k, b):
    """You chose a picture (or removed one). It replaces whatever was found and is never overwritten."""
    if what == "logo":
        for e in EXT.values():
            if os.path.exists(os.path.join(LOGOS, k + e)):
                os.remove(os.path.join(LOGOS, k + e))
        if b:
            store(LOGOS, k + EXT[picture(b)], b)
        find_logos()
        k = "logo:" + k
    elif b:
        store(PRODUCTS, k, b)
    products[k] = {"mine": time.time()} if b else {"none": time.time() * 2, "v": 3}      # removed stays removed
    save_products()


MAKERS_URL = "https://raw.githubusercontent.com/NordicSemiconductor/bluetooth-numbers-database/master/v1/company_ids.json"


def new_makers():
    """Once a week, fetch the public list of Bluetooth companies, so brand-new makers get their name (and then their logo)."""
    try:
        if time.time() - os.path.getmtime(classify.NEWER) < 7 * 86400:
            return
    except OSError:
        pass
    rows_ = [{"code": int(r["code"]), "name": str(r["name"])} for r in json.loads(web(MAKERS_URL, 5_000_000))]
    if len(rows_) < 3000:
        raise ValueError("maker list looks incomplete")
    with lock:
        classify.add_makers(rows_)
    with open(classify.NEWER, "w", encoding="utf-8") as f:
        json.dump(rows_, f, ensure_ascii=False)


def image_loop():
    """Looks up one maker or one kind of product at a time, slowly, and only while a switch is on."""
    later, failed = {}, 0                # what to retry, and when
    while not stopping:
        wake.wait(5)
        wake.clear()
        if prefs["logos"] and later.get("makers", 0) < time.time():
            later["makers"] = time.time() + 86400
            try:
                new_makers()
            except Exception as e:
                tell("warning", f"Couldn't update the list of makers: {type(e).__name__} {e}")
        with lock:
            now, todo = time.time(), {}
            for x in everything(now) if prefs["logos"] or prefs["images"] else ():
                if prefs["logos"] and x.get("brand") and x["lk"] not in logo_names and x["group"] not in ("health", "police", "personal") and missing("logo:" + x["lk"], now):
                    todo["logo:" + x["lk"]] = (get_logo, x["brand"], x["lk"])
                if prefs["images"] and x.get("pk") and missing(x["pk"], now):
                    alike = similar(x["group"], x["label"], x["brand"])
                    if x["exact"] or alike:
                        todo[x["pk"]] = (get_product, (x["find"], x["brand"], x["model"], x["exact"], alike), x["pk"])
            todo = {k: v for k, v in todo.items() if later.get(k, 0) < now}
        for i, (key, (fn, q, k)) in enumerate(sorted(todo.items(), key=lambda t: (t[0].startswith('logo:'), t[0]))):
            if stopping or not prefs["logos" if fn is get_logo else "images"]:
                continue
            image_job["left"], epoch = len(todo) - i, image_job["epoch"]
            try:
                found = fn(q, k)
                with lock:
                    if image_job["epoch"] != epoch:      # everything was erased while this was downloading
                        for folder, n in ((PRODUCTS, k), *((LOGOS, k + e) for e in EXT.values())):
                            if os.path.exists(os.path.join(folder, n)):
                                os.remove(os.path.join(folder, n))
                        find_logos()
                        break
                    if "mine" not in products.get(key, {}):
                        products[key] = found or {"none": time.time(), "v": 3}
                    find_logos()
                    save_products()
                LOG.info(f"Picture for {key}: " + (found.get("title") or "found") if found else f"Picture for {key}: nothing clean enough or no match")
                image_job["error"], failed = "", 0
            except Busy:
                later[key] = resting["until"] + 5
            except Exception as e:                       # one bad answer must never stop the rest
                failed += 1
                later[key] = time.time() + 900
                tell("warning", f"Picture for {key} failed: {type(e).__name__} {e} {getattr(e, 'url', '') or ''}")
                if getattr(e, "code", 0) == 429 or failed >= 3:
                    image_job.update(error="The picture sites are out of reach. Is this computer online? Trying again in 2 minutes.", left=0)
                    wake.wait(120)
                    break
            time.sleep(3)
        image_job["left"] = 0


def photo_path(kind, key):
    return os.path.join(PHOTOS, hashlib.sha256(f"{kind}:{key}".encode()).hexdigest()[:20])


def look(name, label, maker, group, said=""):
    b, l = classify.brand(name, label, maker)
    m = classify.model(name, b)
    e = exact(group, label, b, m)
    k = classify.slug(e or f"{b} {label}") if group not in ("health", "police", "personal") and label != "Unknown Bluetooth" else ""
    p = products.get(k, {})
    return {**(links(b, e, k, said, group != "health") if group not in ("police", "personal") else {}), "brand": b, "lk": l, "pk": k, "model": m, "exact": bool(e), "logo": l if l in logo_names else "", "like": bool(p.get("like")), "find": e or (label if not b or b.lower() in label.lower() else f"{b} {label}"), "img": k if "mine" in p or p.get("neat") and prefs["images"] else ""}


def meter(r):
    """Gas, water or electric. The reading itself is ignored: it can show if someone is home."""
    t = str(r.get("MeterType") or r.get("meter_type") or "").lower()
    e = r.get("ert_type", r.get("Type"))
    if not t and isinstance(e, int):
        e &= 15
        t = "gas" if e in (0, 1, 2, 6, 9, 10, 12) else "water" if e in (3, 11, 13) else "electric" if e in (4, 5, 7, 8) else ""
    m = str(r.get("model", ""))
    if not t and re.search(r"R900|Badger|Orion|Sensus|Water", m, re.I):
        t = "water"
    if t or m.startswith(("SCM", "IDM", "ERT", "NetIDM")):
        return next((k.capitalize() for k in ("gas", "water", "electric") if k in t), "Utility") + " meter"


def radio_kind(r):
    m = str(r.get("model", "Unknown"))
    if meter(r):
        return "meter", meter(r)
    if re.search(r"remote|keyfob|key-fob|doorbell|chime|button|fan", m, re.I):
        return "remote", "Remote control or doorbell"
    if re.search(r"security|honeywell|dsc|simplisafe|interlogix|contact|motion|door", m, re.I) or "contact_open" in r:
        return "alarm", "Alarm or door sensor"
    if any(k in r for k in ("temperature_C", "temperature_F", "humidity", "wind_avg_km_h", "rain_mm")):
        return "weather", "Weather or temperature sensor"
    return "radio", "Other radio device"


def meter_id(r):
    """The number printed on a utility meter, as it's broadcast."""
    return next((str(r[k]) for k in ("id", "EndpointID", "ERTSerialNumber", "ID") if r.get(k) not in (None, "")), "")


def usage(r):
    """A meter's own count. The units depend on the utility."""
    return next((v for k, v in r.items() if "consumption" in k.lower() and isinstance(v, (int, float)) and not isinstance(v, bool)), None)


def fahrenheit(r):
    t = r.get("temperature_C")
    f = t * 1.8 + 32 if isinstance(t, (int, float)) else r.get("temperature_F")
    return round(f) if isinstance(f, (int, float)) else None


def details():
    """Ask the Bluetooth service what each gadget says about itself."""
    r = subprocess.run(["busctl", "--json=short", "call", "org.bluez", "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"],
                       capture_output=True, text=True, timeout=15)
    if r.returncode:
        return
    for path, ifs in json.loads(r.stdout)["data"][0].items():
        d = ifs.get("org.bluez.Device1")
        if not d or blue.get("hci") and f"/{blue['hci']}/" not in path:
            continue
        with lock:
            x = bt.get(d["Address"]["data"])
            if x:
                x["name"] = x["name"] or str((d.get("Name") or {}).get("data") or "")[:60]
                raw = d
                n = classify.nest_id(d)
                if n:                            # scrambled with a new secret each start, and only used to spot one device showing up twice
                    x["nid"] = hashlib.sha256(SALT + n.encode()).hexdigest()[:16]
                x["kind"] = classify.nest_kind(d) or x.get("kind")
                if x["kind"]:                    # Nest devices don't say what they are in every broadcast
                    d = {**d, "ServiceData": {"data": {**((d.get("ServiceData") or {}).get("data") or {}), **x["kind"]}}}
                x["group"], x["label"], x["maker"], x["sig"] = classify.classify(x["name"], d)
                x["how"] = classify.how
                x["clue"] = classify.clue(d) if x["group"] in ("unknown", "nest") or x["group"] == "smart" and x["how"] != "name" else ""
                # random addresses are swapped every few minutes for privacy, except those that start 11 in binary
                x["rot"] = (d.get("AddressType") or {}).get("data") == "random" and int(d["Address"]["data"][:2], 16) >> 6 != 3
                rssi = (d.get("RSSI") or {}).get("data")
                if x["dbm"] is None and isinstance(rssi, int) and time.time() - x["seen"] < 30:       # heard once, so its strength wasn't printed
                    x["dbm"], x["n"] = rssi, max(1, x.get("n", 0))
                x["unit"] = classify.unit(x["name"], x["maker"])
                x["classic"] = bool((d.get("Class") or {}).get("data"))
                if mine["bt"]:
                    follow(d["Address"]["data"], n)
                    if x["unit"]:
                        follow(d["Address"]["data"], "name " + x["unit"])
                    else:
                        follow_name(d["Address"]["data"])
                if d["Address"]["data"] in mine["bt"]:
                    rename(d["Address"]["data"])
                    x["facts"] = facts(raw, x)
                    x["raw"] = {k: raw[k]["data"] for k in ("Name", "Alias", "AddressType", "Class", "Appearance", "Icon", "Paired", "TxPower", "UUIDs", "ManufacturerData", "ServiceData") if k in raw}


def follow(mac, nest):
    """Keeps up with your own Nest or MyQ devices when they change their Bluetooth ID, by the fixed ID they announce, or by a name
    that belongs to one device ("name N704B"). Other people's are never matched up."""
    if not nest:
        return
    old = mine["nest"].get(nest)
    if mac in mine["bt"]:
        if old != mac:
            mine["nest"][nest] = mac
            save()
        return
    now, was = time.time(), bt.get(old, {})
    if old not in mine["bt"] or now - bt[mac]["seen"] > 30 or now - was.get("seen", 0) < 30:
        return                                    # not yours, or the old ID is still in use
    mine["nest"][nest] = mac
    move(old, mac, f"Matched by its own broadcast name, {nest[5:]}. A name can be copied, so this isn't proof" if nest.startswith("name ") else f"Matched by the fixed Nest ID it broadcasts, {nest}")


def rename(mac):
    """A device ticked before it said what it was has a vague name, such as Google Nest Device. Gives it its proper one, unless you chose a name."""
    name, t = mine["bt"][mac], headed(bt[mac], True)["title"]
    if work["case"] or not re.fullmatch(r"(Google Nest|Ricoh Printer or Office) Device( \d+)?", name) or not re.fullmatch(r"Google Nest (?!Device).+|Ricoh GR Camera", t):
        return
    used = set(mine["bt"].values())
    mine["bt"][mac] = next(n for n in (t, *(f"{t} {i}" for i in range(2, 99))) if n not in used)
    save()


PRIVATE = ("phone", "watch", "tag", "computer", *classify.HIDDEN)      # never matched up or grouped by name


def plain_name(d):
    """The name a device broadcasts, without the LE that some makers add."""
    return re.sub(r"^b?le[-_ ]+|[-_ ]+b?le$", "", (d.get("name") or "").strip().lower())


def follow_name(mac):
    """Picks up your own speaker or streaming box again after it changes its ID. Only by an exact product name, only if nothing else
    nearby has that name, and only within 10 minutes. The name alone isn't proof, so a case's audit log says how it was matched."""
    x, now = bt[mac], time.time()
    name = plain_name(x)
    if mac in mine["bt"] or not x.get("rot") or len(name) < 4 or x.get("group") in PRIVATE or not look(x["name"], x["label"], x.get("maker", ""), x["group"])["exact"]:
        return
    same = [k for k, d in bt.items() if k != mac and plain_name(d) == name]
    old = [k for k in same if k in mine["bt"]]
    if len(old) != 1 or not bt[old[0]].get("rot") or not 30 < now - bt[old[0]]["seen"] < 600 or now - x["seen"] > 30 or any(now - bt[k]["seen"] < 600 for k in same if k not in old):
        return
    move(old[0], mac, f"Matched by its broadcast name, {x['name']}. No other device with that name had been heard in the last 10 minutes")


def move(old, mac, why):
    now, was = time.time(), bt.get(old, {})
    name = mine["bt"].pop(old)
    mine["bt"][mac] = name
    save()
    bt[mac].update({k: was[k] for k in ("hist", "here") if k in was})
    bt.pop(old, None)
    if os.path.exists(photo_path("bt", old)):
        os.replace(photo_path("bt", old), photo_path("bt", mac))
    c = work["case"]
    if c and ("bt", old) in c.scope:
        on_case("note", "Bluetooth ID changed", f"{name}: {old} is now {mac}. {why}")
        on_case("set_scope", "bt", mac, name, True)
        on_case("set_scope", "bt", old, "", False)
        on_case("start", mac, bt[mac]["dbm"], None)


def detail_loop():
    while not stopping:
        time.sleep(4)
        try:
            details()
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, subprocess.SubprocessError):
            pass                          # types fall back to names


def save():
    tmp = MINE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(mine, f, indent=1)
    os.replace(tmp, MINE)


SESSION = os.path.join(HERE, "session.db")


def db(temp=False, create=False):
    """The main database, or the temporary session's own. That one is only ever created by starting a session."""
    if temp:
        c = sqlite3.connect(f"{Path(SESSION).as_uri()}?mode={'rwc' if create else 'rw'}", uri=True, timeout=10)
        if not create:
            return c
    else:
        c = sqlite3.connect(os.path.join(HERE, "scanner.db"), timeout=10)
    c.execute("CREATE TABLE IF NOT EXISTS my_tires(ts REAL, name TEXT, psi REAL, temp_f REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS my_radio(ts REAL, name TEXT, reading REAL, temp_f REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS recordings(id INTEGER PRIMARY KEY, name TEXT, start REAL, planned REAL, stop REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS my_bluetooth(ts REAL, name TEXT, event TEXT, dbm INTEGER)")
    c.execute("CREATE TABLE IF NOT EXISTS my_signal(minute INTEGER, name TEXT, dbm INTEGER)")
    c.execute("CREATE TABLE IF NOT EXISTS life_list(kind TEXT, label TEXT, first_day TEXT, most INTEGER, PRIMARY KEY(kind, label))")
    c.execute("CREATE TABLE IF NOT EXISTS day_kinds(day TEXT, kind TEXT, label TEXT, maker TEXT, model TEXT, most INTEGER, PRIMARY KEY(day, kind, label, maker, model))")
    c.execute("CREATE TABLE IF NOT EXISTS links(kind TEXT, key TEXT, name TEXT, url TEXT, source TEXT, at REAL, PRIMARY KEY(kind, key))")
    c.execute("CREATE TABLE IF NOT EXISTS names(key TEXT PRIMARY KEY, title TEXT, at REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS types(minute INTEGER, kind TEXT, n INTEGER)")
    c.execute("CREATE TABLE IF NOT EXISTS counts(minute INTEGER, bluetooth INTEGER, tire_signals INTEGER)")
    return c


def log(sql, row, temp=False):
    c = db(temp)
    try:
        with c:
            c.execute(sql, row)
    finally:
        c.close()


work = {"case": None}                     # the open case, if there is one


def on_case(what, *args):
    """Passes something to the open case. A full disk or a damaged file is reported, and never stops the scanner."""
    c = work["case"]
    if c:
        try:
            return getattr(c, what)(*args)
        except (OSError, sqlite3.Error, ValueError) as e:
            work["error"] = f"{type(e).__name__}: {e}"
            tell("error", f"The case couldn't be saved: {work['error']}")


def check_session():
    """If someone removes the temporary session's file by hand, the session is simply over."""
    if rec.get("id") == TEMP and not os.path.exists(SESSION):
        rec.clear()
        tell("warning", "The temporary session's database was removed, so the session ended")


def record(sql, row):
    """Saves history only while a recording is running."""
    check_session()
    if rec and time.time() < rec["end"]:
        log(sql, row, rec["id"] == TEMP)


def drop_session():
    """Deletes the temporary session's database. Blanks the file first, as far as the disk allows."""
    try:
        with open(SESSION, "r+b") as f:
            left = os.path.getsize(SESSION)
            while left > 0:
                left -= f.write(bytes(min(left, 1 << 20)))
            f.flush()
            os.fsync(f.fileno())
    except OSError:
        pass
    for p in (SESSION, SESSION + "-journal"):
        try:
            os.remove(p)
        except FileNotFoundError:
            pass
        except OSError as e:
            tell("error", f"Couldn't delete the temporary session: {e.strerror}")


def rows(sql, args=(), temp=False):
    c = db(temp)
    try:
        return c.execute(sql, args).fetchall()
    finally:
        c.close()


def rec_start(name, hours, temp=False):
    now = time.time()
    hours = max(5 / 60, min(MAX_HOURS, float(hours)))
    rec_stop()
    if temp:
        drop_session()
    c = db(temp, temp)
    try:
        with c:
            i = c.execute("INSERT INTO recordings(id, name, start, planned) VALUES(?,?,?,?)", (TEMP if temp else None, name, now, now + hours * 3600)).lastrowid
    finally:
        c.close()
    rec.update(id=i, name=name, start=now, end=now + hours * 3600)
    LOG.info(f"{'Temporary session' if temp else 'Recording'} started for {hours:g} hours")
    for mac in mine["bt"]:
        if bt.get(mac, {}).get("here"):
            record("INSERT INTO my_bluetooth VALUES(?,?,?,?)", (now, mine["bt"][mac], "arrived", bt[mac]["dbm"]))


def rec_stop():
    if rec.get("id") == TEMP:
        rec.clear()
        drop_session()
        LOG.info("Temporary session ended and deleted")
    elif rec:
        log("UPDATE recordings SET stop=? WHERE id=?", (min(time.time(), rec["end"]), rec["id"]))
        rec.clear()
        LOG.info("Recording stopped")


def rec_resume():
    """After a restart or power cut, carry on if there's time left. Otherwise close it."""
    now = time.time()
    if os.path.exists(SESSION):
        try:
            i, name, a, b = rows("SELECT id, name, start, planned FROM recordings", temp=True)[0]
        except (sqlite3.Error, IndexError):
            b = 0
        if b > now:
            rec.update(id=i, name=name, start=a, end=b)
        else:
            drop_session()
            LOG.info("Temporary session had ended, so it was deleted")
    for i, name, a, b in rows("SELECT id, name, start, planned FROM recordings WHERE stop IS NULL ORDER BY id"):
        if b > now and not rec:
            rec.update(id=i, name=name, start=a, end=b)
        else:
            log("UPDATE recordings SET stop=? WHERE id=?", (min(b, now), i))


def report(i):
    """Everything saved during one recording, added up."""
    if i == TEMP and rec.get("id") != TEMP:
        return None
    get = lambda sql, args=(): rows(sql, args, i == TEMP)
    r = get("SELECT name, start, planned, stop FROM recordings WHERE id=?", (i,))
    if not r:
        return None
    name, a, planned, b = r[0]
    b = b or min(time.time(), planned)
    m = (int(a // 60), int(b // 60))
    counts = get("SELECT minute, bluetooth, tire_signals FROM counts WHERE minute BETWEEN ? AND ? ORDER BY minute", m)
    step = max(1, -(-(m[1] - m[0] + 1) // 240))
    buckets = collections.defaultdict(list)
    for t, n, _ in counts:
        buckets[(t - m[0]) // step].append(n)
    line = [round(sum(buckets[k]) / len(buckets[k]), 1) if k in buckets else None for k in range((m[1] - m[0]) // step + 1)]
    logged = max(1, len(counts))
    own = []
    for n, heard, avg, best in get("SELECT name, COUNT(DISTINCT minute), AVG(dbm), MAX(dbm) FROM my_signal WHERE minute BETWEEN ? AND ? GROUP BY name ORDER BY 2 DESC", m):
        on = {(t - m[0]) * 96 // (m[1] - m[0] + 1) for t, in get("SELECT DISTINCT minute FROM my_signal WHERE name=? AND minute BETWEEN ? AND ?", (n, *m))}
        left = get("SELECT COUNT(*) FROM my_bluetooth WHERE name=? AND event='left' AND ts BETWEEN ? AND ?", (n, a, b))[0][0]
        own.append({"name": n, "pct": min(100, round(100 * heard / logged)), "avg": avg and round(avg), "best": best, "left": left, "strip": [k in on for k in range(96)]})
    wheels = [dict(zip(("name", "n", "low", "high", "cold", "hot"), x)) for x in
              get("SELECT name, COUNT(*), MIN(psi), MAX(psi), MIN(temp_f), MAX(temp_f) FROM my_tires WHERE ts BETWEEN ? AND ? GROUP BY name ORDER BY name", (a, b))]
    radios = []
    for n, heard, cold, hot in get("SELECT name, COUNT(*), MIN(temp_f), MAX(temp_f) FROM my_radio WHERE ts BETWEEN ? AND ? GROUP BY name ORDER BY name", (a, b)):
        use = [u for u, in get("SELECT reading FROM my_radio WHERE name=? AND reading IS NOT NULL AND ts BETWEEN ? AND ? ORDER BY ts", (n, a, b))]
        radios.append({"name": n, "n": heard, "cold": cold, "hot": hot, "first": use[0] if use else None, "last": use[-1] if use else None})
    kinds = [[k, round(tot / logged, 1), top] for k, tot, top in get("SELECT kind, SUM(n), MAX(n) FROM types WHERE minute BETWEEN ? AND ? GROUP BY kind ORDER BY 2 DESC", m)]
    ns = [n for _, n, _ in counts]
    return {"id": i, "cats": classify.titles(), "name": name, "start": a, "end": b, "running": rec.get("id") == i, "minutes": len(counts), "line": line, "step": step, "avg": round(sum(ns) / logged, 1), "most": max(ns, default=0),
            "least": min(ns, default=0), "tires": sum(t for *_, t in counts), "kinds": kinds, "own": own, "wheels": wheels, "radios": radios}


def sheet(i):
    """The same recording as a spreadsheet, one row per minute."""
    r = report(i)
    if not r:
        return None
    get = lambda sql, args=(): rows(sql, args, i == TEMP)
    m = (int(r["start"] // 60), int(r["end"] // 60))
    kinds, names = [k for k, *_ in r["kinds"]], [o["name"] for o in r["own"]]
    k_at = {(a, b): c for a, b, c in get("SELECT minute, kind, n FROM types WHERE minute BETWEEN ? AND ?", m)}
    s_at = {(a, b): c for a, b, c in get("SELECT minute, name, dbm FROM my_signal WHERE minute BETWEEN ? AND ?", m)}
    f = io.StringIO()
    w = csv.writer(f)
    safe = lambda t: "'" + t if t[:1] in "=+-@" else t      # keeps a spreadsheet from running a name as a formula
    w.writerow(["time", "bluetooth", "tire_signals", *("kind_" + k for k in kinds), *(safe(n) + " (dBm)" for n in names)])
    for t, n, q in get("SELECT minute, bluetooth, tire_signals FROM counts WHERE minute BETWEEN ? AND ? ORDER BY minute", m):
        w.writerow([time.strftime("%Y-%m-%d %H:%M", time.localtime(t * 60)), n, q, *(k_at.get((t, k), 0) for k in kinds), *(s_at.get((t, x), "") for x in names)])
    return f.getvalue().encode()


def band(r):
    f = r.get("freq", r.get("freq1"))
    return min(BANDS, key=lambda b: abs(int(b) - f)) if isinstance(f, (int, float)) else (bands_on[0] if len(bands_on) == 1 else "")


def battery(r):
    b = r.get("battery_ok")
    return "" if b is None else "battery OK" if b else "battery low"


def psi(r):
    for k, m in (("pressure_PSI", 1), ("pressure_kPa", .1450377), ("pressure_bar", 14.50377)):
        if isinstance(r.get(k), (int, float)):
            return round(r[k] * m, 1)


def on_radio(r):
    now = time.time()
    with lock:
        radio["heard"] += 1
        hits.append((now, band(r)))
        if r.get("type") != "TPMS":
            g, label = radio_kind(r)
            count["meters" if g == "meter" else "other"] += 1
            k = f"{r.get('model')}:{r.get('id', r.get('EndpointID', ''))}:{r.get('EndpointID', '')}:{r.get('channel', '')}"
            if g == "meter":
                k = "meter:" + meter_id(r)
            old = air.get(k, {})
            if label == "Utility meter":          # some of its messages don't say which kind
                label = old.get("label", label)
            air[k] = {"group": g, "label": label, "seen": now, "rssi": r.get("rssi"), "n": old.get("n", 0) + 1,
                      "band": band(r), "snr": r.get("snr"), "info": battery(r)}
            if k in mine["radio"]:               # readings are kept only for your own
                u, f = usage(r), fahrenheit(r)
                air[k].update(use=u if u is not None else old.get("use"), temp=f if f is not None else old.get("temp"), last=now)
                if now - old.get("seen", 0) > 5:
                    record("INSERT INTO my_radio VALUES(?,?,?,?)", (now, mine["radio"][k], u, f))
                on_case("see", "radio", k, "reading", now, r.get("rssi"), r)
            return
        key, p = f"{r.get('model')}:{r.get('id')}", psi(r)
        t = r.get("temperature_C")
        if t is None and isinstance(r.get("temperature_F"), (int, float)):
            t = (r["temperature_F"] - 32) / 1.8
        f = round(t * 1.8 + 32) if isinstance(t, (int, float)) else None
        # two decoders sometimes read one transmission: count it once
        twin = any(now - ts < 1.5 and k != key and q and p and abs(q - p) < 1 for ts, k, q in last_tire)
        last_tire.append((now, key, p))
        if key not in mine["tire"] and twin:
            return
        on_case("see", "tire", key, "reading", now, r.get("rssi"), r)
        old = tires.get(key)
        if not old or now - old["seen"] > 5:
            count["tires"] += 1
            if minutes:
                minutes[-1][2] += 1
            if key in mine["tire"] and p is not None:
                record("INSERT INTO my_tires VALUES(?,?,?,?)", (now, mine["tire"][key], p, f))
        tires[key] = {"psi": p, "temp": f, "seen": now, "rssi": r.get("rssi"), "n": (old["n"] if old else 0) + 1,
                      "model": str(r.get("model")), "band": band(r), "snr": r.get("snr"), "info": battery(r)}


def radio_loop(bands):
    if not shutil.which("rtl_433"):
        radio["error"] = "rtl_433 isn't installed."
        return
    f = [x for b in bands for x in ("-f", BANDS[b])] + (["-H", str(HOP)] if len(bands) > 1 else []) + (["-s", "1024k"] if "915" in bands else [])
    while not stopping:
        p = subprocess.Popen(["rtl_433", "-d", "0", *f, "-v", "-M", "level", "-F", "json", "-F", "log"], text=True,
                             errors="replace", stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        procs.append(p)
        tail = collections.deque(maxlen=12)
        threading.Thread(target=lambda: tail.extend(p.stderr), daemon=True).start()
        up = threading.Timer(4, lambda: p.poll() is None and radio.update(on=True, error=""))
        up.start()
        for line in p.stdout:
            try:
                r = json.loads(line)
            except ValueError:
                m = re.search(r"Tuned to ([\d.]+) ?MHz", line)
                if m:                            # it says so each time it switches bands
                    radio["tune"] = (min(BANDS, key=lambda b: abs(int(b) - float(m[1]))), time.time())
                elif "Registered" not in line:
                    tail.append(line)
                continue
            if isinstance(r, dict) and "model" in r:
                on_radio(r)
        up.cancel()
        p.wait()
        procs.remove(p)
        why = " ".join(tail).lower()
        radio.update(on=False, tune=None, error="Another program is using the radio. Close Gqrx or the plane map." if "busy" in why or "claim" in why
                     else "The radio isn't responding. Unplug the dongle, wait 5 seconds and plug it back in.")
        for _ in range(15):
            if stopping:
                return
            time.sleep(1)


ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|[\x00-\x09\x0b-\x1f]")
DEV = re.compile(r"\[(NEW|CHG|DEL)\] Device ((?:[0-9A-F]{2}:){5}[0-9A-F]{2}) ?(.*)")


def on_blue(line):
    m = DEV.search(ANSI.sub("", line))
    if not m:
        return
    what, mac, rest = m.groups()
    now = time.time()
    with lock:
        d = bt.setdefault(mac, {"name": "", "dbm": None, "seen": 0, "here": False})
        if what == "DEL":
            return
        d.setdefault("group", None)
        r = re.match(r"RSSI: (?:0x[0-9a-f]+ )?\(?(-?\d+)\)?", rest)
        if r:
            d["dbm"] = int(r.group(1))
            d["n"] = d.get("n", 0) + 1
        elif rest.startswith("Name: ") or rest.startswith("Alias: "):
            d["name"] = rest.split(": ", 1)[1].strip()[:60]
        elif what == "NEW":
            d["name"] = "" if rest.replace("-", ":") == mac else rest.strip()[:60]
            if now - blue.get("since", now) < 3:
                return                    # remembered from before, not necessarily here now
        elif not rest.startswith(("ManufacturerData", "ServiceData", "TxPower", "AdvertisingFlags")):
            return
        d["seen"] = now
        if mac in mine["bt"] and not d["here"]:
            d["here"] = True
            record("INSERT INTO my_bluetooth VALUES(?,?,?,?)", (now, mine["bt"][mac], "arrived", d["dbm"]))
        on_case("presence", mac, True, now, d["dbm"])


def controller():
    """The Bluetooth radio to use, as (hci0, its address). The computer's own rather than a USB one, so plugging in an adapter changes nothing."""
    r = subprocess.run(["busctl", "--json=short", "call", "org.bluez", "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"], capture_output=True, text=True, timeout=15)
    have = {p.rsplit("/", 1)[1]: i["org.bluez.Adapter1"]["Address"]["data"] for p, i in (json.loads(r.stdout)["data"][0].items() if not r.returncode else ()) if "org.bluez.Adapter1" in i}
    if blue.get("wanted"):
        return blue["wanted"], have.get(blue["wanted"], "")
    return min(have.items(), key=lambda x: ("/usb" in os.path.realpath(f"/sys/class/bluetooth/{x[0]}"), x[0]), default=("", ""))


def blue_loop():
    if not shutil.which("bluetoothctl"):
        blue["error"] = "bluetoothctl isn't installed."
        return
    while not stopping:
        try:
            blue["hci"], address = controller()
        except (OSError, ValueError, KeyError, IndexError, TypeError, subprocess.SubprocessError):
            blue["hci"], address = "", ""
        if blue.get("wanted") and not address:
            blue["error"] = f"There's no Bluetooth radio called {blue['wanted']}."
            return
        a, b = pty.openpty()
        p = subprocess.Popen(["bluetoothctl"], stdin=b, stdout=b, stderr=b, start_new_session=True,
                             env={**os.environ, "TERM": "dumb", "LC_ALL": "C.UTF-8"})
        os.close(b)
        procs.append(p)
        blue["since"] = time.time() + 2
        time.sleep(2)
        buf = b""
        try:
            os.write(a, (f"select {address}\n" if address else "").encode() + b"power on\nscan on\n")
            while True:
                buf += os.read(a, 65536)
                *lines, buf = re.split(rb"[\r\n]+", buf)
                for ln in lines:
                    s = ln.decode("utf-8", "replace")
                    if "Discovery started" in s or "Discovering: yes" in s:
                        blue.update(on=True, error="")
                    elif "No default controller" in s or "Failed to" in s or "NotReady" in s:
                        blue.update(on=False, error="Bluetooth isn't ready. Is it switched on, and is Kismet closed?")
                    on_blue(s)
        except OSError:
            pass
        os.close(a)
        p.wait()
        procs.remove(p)
        blue.update(on=False, error=blue["error"] or "Bluetooth stopped. Trying again.")
        for _ in range(10):
            if stopping:
                return
            time.sleep(1)


said = {}


def watch():
    """Logs radio and Bluetooth trouble once, when it changes."""
    for name, x in (("Radio", radio), ("Bluetooth", blue), ("Wi-Fi", air_wifi)):
        state = x["error"] or ("on" if x["on"] else "")
        if state and said.get(name) != state:
            said[name] = state
            with lock:
                if state == "on":
                    on_case("note", "Equipment ready", f"{name}: listening")
                elif "switched off for this run" not in state:
                    on_case("note", "Equipment problem", f"{name}: {state}")
            if state == "on":
                LOG.info(f"{name}: listening")
            elif "switched off for this run" not in state:
                tell("error", f"{name}: {state}")


def tidy():
    while True:
        watch()
        now = time.time()
        with lock:
            check_session()
            for mac, d in list(bt.items()):
                if now - d["seen"] > NEAR:
                    on_case("presence", mac, False, now, d["dbm"])
                    if mac in mine["bt"]:
                        if d["here"]:
                            d["here"] = False
                            record("INSERT INTO my_bluetooth VALUES(?,?,?,?)", (now, mine["bt"][mac], "left", d["dbm"]))
                    elif now - d["seen"] > (CHANGED if d.get("rot") else max(NEAR, live_keep())):
                        del bt[mac]
            for k, t in list(tires.items()):
                if k not in mine["tire"] and now - t["seen"] > max(LEARN, live_keep()):
                    del tires[k]
            for k, x in list(nets.items()):
                if k not in mine["wifi"] and now - x["seen"] > live_keep():
                    del nets[k]
            for k, x in list(air.items()):
                if k not in mine["radio"] and now - x["seen"] > live_keep():
                    del air[k]
            m = int(now // 60)
            n = sum(now - d["seen"] <= NEAR for d in bt.values())
            if not minutes or minutes[-1][0] != m:
                if minutes:
                    record("INSERT INTO counts VALUES(?,?,?)", tuple(minutes[-1][:3]))
                life_list(None if rec.get("id") == TEMP else now)      # a temporary session leaves nothing behind
                note_kinds(now)
                kinds = collections.Counter(x["group"] for x in everything(now))
                for g, n_ in kinds.items():
                    record("INSERT INTO types VALUES(?,?,?)", (m, g, n_))
                for mac, name in mine["bt"].items():
                    d = bt.get(mac)
                    if d and now - d["seen"] <= NEAR:
                        d.setdefault("hist", collections.deque(maxlen=60)).append((m, d["dbm"]))
                        record("INSERT INTO my_signal VALUES(?,?,?)", (m, name, d["dbm"]))
                on_case("minute", now, kinds, {k: d["dbm"] for k, d in bt.items() if now - d["seen"] <= NEAR}, {k: d["raw"] for k, d in bt.items() if "raw" in d})
                minutes.append([m, n, 0, kinds])
            else:
                minutes[-1][1] = max(minutes[-1][1], n)
            while hits and now - hits[0][0] > 3600:
                hits.popleft()
            if rec and now >= rec["end"]:
                rec_stop()
        time.sleep(2)


def day(now, back=0):
    return time.strftime("%Y-%m-%d", time.localtime(now - back * 86400))


def note_kinds(now):
    """For the 1 day and 1 week views: which kinds and models were around on each day. No names, IDs or times of day."""
    temp = rec.get("id") == TEMP
    if prefs["keep"] <= 60:
        log("DELETE FROM day_kinds", ())
        if not temp:
            return
    c = db(temp)
    try:
        with c:
            if not temp:
                c.execute("DELETE FROM day_kinds WHERE day < ?", (day(now, 7),))
            for k, n in collections.Counter((x["group"], x["label"], x.get("brand") or "", x.get("model") or "") for x in everything(now) if not x["mine"]).items():
                c.execute("INSERT INTO day_kinds VALUES(?,?,?,?,?,?) ON CONFLICT(day, kind, label, maker, model) DO UPDATE SET most=max(most, excluded.most)", (day(now), *k, n))
    finally:
        c.close()


def earlier(now, shown):
    """Kinds heard in the last day or week that aren't in the live list."""
    if prefs["keep"] <= 60:
        return []
    live = {(x["group"], x["label"], x.get("brand") or "", x.get("model") or "") for x in shown}
    found = {}
    for temp in (False, True) if rec.get("id") == TEMP else (False,):
        for r in rows("SELECT kind, label, maker, model, max(day), max(most) FROM day_kinds WHERE day >= ? GROUP BY kind, label, maker, model", (day(now, 1 if prefs["keep"] == 1440 else 7),), temp):
            was = found.get(r[:4], ("", 0))
            found[r[:4]] = (max(was[0], r[4]), max(was[1], r[5]))
    found = [(*k, *v) for k, v in found.items()]
    out = [dict(zip(("group", "label", "maker", "model", "day", "most"), r)) for r in found if r[:4] not in live]
    for x in out:
        e = exact(x["group"], x["label"], x["maker"], x["model"])
        x["title"], x["code"] = classify.heading("", x["label"], x["maker"], x["model"])
        x.update(links(x["maker"], e, classify.slug(e), ask=x["group"] != "health"))
    return out


def life_list(now=None):
    """Every KIND of thing ever heard, kept for good. No names, IDs or times for individual gadgets."""
    c = db()
    try:
        if now:
            with c:
                for (g, label), n in collections.Counter((x["group"], x["label"]) for x in everything(now)).items():
                    c.execute("INSERT INTO life_list VALUES(?,?,?,?) ON CONFLICT(kind, label) DO UPDATE SET most=max(most, excluded.most)",
                              (g, label, time.strftime("%Y-%m-%d", time.localtime(now)), n))
        life[:] = [dict(zip(("group", "label", "first", "most"), r)) for r in c.execute("SELECT * FROM life_list ORDER BY kind, label")]
    finally:
        c.close()


SALT = os.urandom(16)


def ticket(kind, key):
    """Stands in for a device's ID on the page. Changes every time this program starts."""
    return hashlib.sha256(SALT + f"{kind}{key}".encode()).hexdigest()[:16]


def facts(d, x):
    """Everything one of your own devices says about itself. Only ever called for devices marked as yours."""
    get = lambda k: (d.get(k) or {}).get("data")
    own = lambda c: f"{c} ({classify.LOOKUP['services'][c]})" if c in classify.LOOKUP["services"] else STANDARD.get(c, c)
    raw = lambda v: " ".join(f"{n:02x}" for n in (v or {}).get("data") or [])
    out = [("Bluetooth name", get("Name")), ("ID", get("Address")), ("ID type", "changes every few minutes" if x["rot"] else "random, but stays the same" if get("AddressType") == "random" else "fixed"),
           ("Type", x["label"]), ("Maker", x["maker"]), ("Paired with this computer", "yes" if get("Paired") else "no"), ("Transmit power", f"{get('TxPower')} dBm" if get("TxPower") is not None else "")]
    for u, v in (get("ServiceData") or {}).items():
        if u[4:8].lower() == "180f" and (v or {}).get("data"):
            out.append(("Battery", f"{v['data'][0]}%"))
    codes = classify.codes(d)
    out.append(("Services it announces", ", ".join(own(c) for c in codes if c != "private") + (" and a private one" if "private" in codes else "")))
    out += [(f"Maker data ({classify.real_maker(k) or 'code ' + str(k)})", raw(v)) for k, v in (get("ManufacturerData") or {}).items()]
    out += [(f"Service data ({own(u[4:8].lower())})", raw(v)) for u, v in (get("ServiceData") or {}).items()]
    return [(a, str(b)[:300]) for a, b in out if b]


STANDARD = {"1800": "basic info", "1801": "basic info", "180a": "device information", "180f": "battery", "1812": "keyboard, mouse or controller", "181a": "environment sensor", "110b": "audio playback", "110e": "remote control", "111e": "hands-free calls", "1802": "find me", "1803": "link loss", "1804": "transmit power"}


def erase(everything_too):
    """Clears the logs. With everything_too, also your devices, settings, categories and pictures, as if new."""
    rec.clear()
    drop_session()
    log_clear()
    c = db()
    try:
        c.execute("PRAGMA secure_delete=ON")       # overwrite the old data, don't just forget where it was
        with c:
            for t in ("recordings", "counts", "types", "my_signal", "my_tires", "my_radio", "my_bluetooth", "life_list", "day_kinds", *(("links", "names") if everything_too else ())):
                c.execute(f"DELETE FROM {t}")
        c.execute("VACUUM")
    finally:
        c.close()
    for x in (life, minutes, hits, last_tire, tires, bt, air, nets):
        x.clear()
    count.update(tires=0, meters=0, other=0)
    if not everything_too:
        return
    mine.update(tire={}, bt={}, radio={}, wifi={}, nest={})
    found.clear()
    fixes.clear()
    wanted.clear()
    learn.update(tire=0, bt=0)
    prefs.update({k: FRESH.get(k, False) for k in prefs})
    log_setup()
    classify.reset()
    products.clear()
    image_job["epoch"] += 1
    wipe()


def wipe():
    for folder in (LOGOS, PHOTOS, PRODUCTS):
        for f in os.listdir(folder) if os.path.isdir(folder) else ():
            if os.path.isfile(os.path.join(folder, f)):
                os.remove(os.path.join(folder, f))
    for f in ("mine.json", "settings.json", "my_categories.json", "makers.json"):
        if os.path.exists(os.path.join(HERE, f)):
            os.remove(os.path.join(HERE, f))
    find_logos()


def twins():
    """Speakers, TVs and headphones often show up twice: once on Bluetooth Classic, once on Low Energy. Returns {the extra one: the one to show}.
    Low Energy may swap its ID, so that only counts when there's one of each. Never phones, watches or anything else in PRIVATE."""
    by, out, swaps, now = collections.defaultdict(lambda: ([], [])), {}, collections.defaultdict(list), time.time()
    for k, d in bt.items():
        name = plain_name(d)
        if len(name) > 3 and "classic" in d and d.get("group") not in PRIVATE:
            swaps[name].append(k) if d.get("rot") else by[name][d["classic"]].append(k)
    for low, classic in by.values():
        alone = len(low) == len(classic) == 1
        for a in low:
            for b in classic:
                x, y = bt[a]["dbm"], bt[b]["dbm"]
                if b in out or b in out.values() or a in out or a in mine["bt"] and b in mine["bt"]:
                    continue
                if a[:14] == b[:14] or alone and (x is None or y is None or abs(x - y) <= 20):       # nearly the same ID, or the only pair with that name
                    out.update({a: b} if b in mine["bt"] else {b: a})
    nests = collections.defaultdict(list)
    for k, d in bt.items():
        if d.get("nid") and (k in mine["bt"] or now - d["seen"] <= NEAR):       # other people's only while both are on the air
            nests[d["nid"]].append(k)
        if d.get("unit") and (k in mine["bt"] or now - d["seen"] <= CHANGED):
            nests[d["unit"]].append(k)
    for ks in nests.values():
        ks.sort(key=lambda k: (k not in mine["bt"], not bt[k]["name"], -bt[k]["seen"]))
        out.update({k: out.get(ks[0], ks[0]) for k in ks[1:] if k not in mine["bt"] and k not in out and k not in out.values()})
    for name, ks in swaps.items():
        ks = [k for k in ks if now - bt[k]["seen"] <= NEAR] or ks
        kept = [k for k in by[name][0] + by[name][1] if k not in out] if name in by else []
        if len(ks) == len(kept) == 1 and not (ks[0] in mine["bt"] and kept[0] in mine["bt"]):
            a, b = ks[0], kept[0]
            x, y = bt[a]["dbm"], bt[b]["dbm"]
            if a not in mine["bt"] and (x is None or y is None or abs(x - y) <= 20):
                out[a] = b
    return out


fixes = {}                               # names you corrected: kind of device (and model) -> what to call it. Kept in the database


def fix_key(sig, model):
    """A kind of device, never a single one: serial numbers in sig are wildcards."""
    return f"{sig}|{model}".lower() if model else sig


def headed(d, own, show=False):
    """What a Bluetooth device is, its model or ID, and how that's known."""
    b, _ = classify.brand(d["name"], d["label"], d.get("maker", ""))
    t, code = classify.heading(d["name"] if own or show else classify.polite(d["name"]), d["label"], b, classify.model(d["name"], b))
    yours = fixes.get(fix_key(d.get("sig", ""), classify.model(d["name"], b)))
    return {"title": yours or t, "how": "you" if yours else d.get("how", ""), "code": code if own or d["group"] not in ("watch", "vehicle") else ""}       # these numbers could identify whoever wears or drives it


def wifi_code(x):
    """'WPA2, 2.4 and 5 GHz, channels 6 and 36'"""
    f = sorted({a["freq"] for a in x["aps"].values()})
    ands = lambda v: " and ".join([", ".join(v[:-1]), v[-1]] if len(v) > 1 else v)
    ch = list(dict.fromkeys(str(wifi.channel(a)) for a in f))
    return f"{x['security']}, {ands(list(dict.fromkeys(wifi.band(a) for a in f)))} GHz, channel{'s' if len(ch) > 1 else ''} {ands(ch)}"


def on_wifi(aps):
    now = time.time()
    with lock:
        by = collections.defaultdict(list)
        for a in aps:
            by[a["ssid"] or "hidden " + a["bssid"]].append(a)
        for k, v in by.items():
            x = nets.setdefault(k, {"n": 0, "aps": {}})
            for a in v:
                x["aps"][a["bssid"]] = {**a, "at": now - a["ago"]}
            x["aps"] = {b: a for b, a in x["aps"].items() if now - a["at"] < 600}
            name, level = min((wifi.security(a) for a in x["aps"].values()), key=lambda t: t[1])      # as strong as its weakest part
            x.update(seen=now - min(a["ago"] for a in v), dbm=max((a["dbm"] for a in v if a["dbm"] is not None), default=None), n=x["n"] + 1, security=name, level=level)
            if k in mine["wifi"]:
                x["finds"] = wifi.findings(x["aps"].values())
                on_case("network", k, now, x["dbm"], {"network": k, "security": name, "findings": x["finds"],
                        "access_points": sorted(({f: a[f] for f in ("bssid", "freq", "privacy", "wps", "locked", "rsn", "wpa")} for a in x["aps"].values()), key=lambda a: a["bssid"])})


WAIT = 45                # seconds between Wi-Fi scans


def wifi_loop(wanted):
    while not stopping:
        air_wifi["next"] = 0                     # scanning now
        name = wifi.pick(wanted)
        aps, err = wifi.scan(name) if name else ([], f"There's no Wi-Fi adapter called {wanted}." if wanted else "No Wi-Fi adapter found.")
        air_wifi.update(on=not err, error=err, adapter=name)
        on_wifi(aps)
        air_wifi["next"] = time.time() + WAIT
        for _ in range(WAIT):
            if stopping:
                return
            time.sleep(1)


def everything(now, hold=None):
    """What is on the air: right now, or with hold, everything from the last hour. IDs are left out on purpose."""
    out, extra, at = [], twins(), {}
    for k, d in bt.items():
        if hold and k in mine["bt"] and d["seen"] or now - d["seen"] <= (hold or NEAR) and (now - d["seen"] <= CHANGED or not d.get("rot") or k in mine["bt"]):
            if not d.get("group"):
                d["group"], d["label"], d["maker"], d["sig"] = classify.classify(d["name"], {})
                d["how"] = classify.how
            own = k in mine["bt"]
            if d["group"] in classify.HIDDEN and not own:     # other people's health and police equipment is none of our business
                out.append({"group": "personal", "label": "Personal device", "name": "", "title": "Personal Device", "code": "", "dbm": d["dbm"], "seen": d["seen"], "mine": False, "maker": "", "rot": False, "n": d.get("n", 0)})
                continue
            out.append({"group": d["group"], "label": d["label"], "sig": d["sig"], "name": mine["bt"].get(k, ""), **headed(d, own, prefs["names"] and hold), "dbm": d["dbm"], "seen": d["seen"], "mine": k in mine["bt"], "tk": ticket("bt", k),
                        "maker": d.get("maker", ""), "clue": d.get("clue", ""), "rot": bool(d.get("rot")), "n": d.get("n", 0), **look(d["name"], d["label"], d.get("maker", ""), d["group"], mine["bt"].get(k, ""))})
            at[k] = out[-1]
    for k, main in extra.items():
        if k in at and main in at:
            x, y = at[main], at[k]
            keep = {f: x[f] for f in ("tk", "mine", "sig")}
            if x["group"] == "unknown" or not x.get("model") and y.get("model") or not x.get("maker") and y.get("maker") and y["group"] != "unknown":
                x.update({f: v for f, v in y.items() if f not in ("dbm", "seen", "n", "rot", "clue")}, **keep, name=mine["bt"].get(main, ""))
            x.update(seen=max(x["seen"], y["seen"]), n=x["n"] + y["n"], both=True, dbm=max((v for v in (x["dbm"], y["dbm"]) if v is not None), default=None))
            out = [o for o in out if o is not y]
    for k, t in tires.items():
        if hold and k in mine["tire"] or now - t["seen"] <= (hold or 300):
            out.append({"group": "tire", "label": "Tire sensor", "title": "Tire Sensor", "code": "", "name": mine["tire"].get(k, ""), "psi": t["psi"], "seen": t["seen"], "mine": k in mine["tire"], "tk": ticket("tire", k),
                        "temp": t["temp"], "band": t["band"], "snr": t["snr"], "info": t["info"], "n": t["n"], **look("", "Tire sensor", "", "tire")})
    for k, x in nets.items():
        own = k in mine["wifi"]
        if now - x["seen"] > (hold or 300) and not (hold and own) or classify.POLICE.search(k):
            continue
        out.append({"group": "wifi", "label": "Wi-Fi network", "title": "Hidden network" if k.startswith("hidden ") else k if own or prefs["names"] and hold else classify.polite(k), "code": wifi_code(x), "how": "wifi",
                    "name": mine["wifi"].get(k, "") if mine["wifi"].get(k) != k else "", "n": x["n"], "seen": x["seen"], "dbm": x["dbm"], "mine": own, "kd": "wifi", "tk": ticket("wifi", k), "band": "", "info": "",
                    "level": x["level"], **look("", "Wi-Fi network", "", "personal")})
    for k, x in air.items():
        if now - x["seen"] > (hold or 300) and not (hold and k in mine["radio"]):
            continue
        own = k in mine["radio"]
        out.append({"group": x["group"], "label": x["label"], "title": classify.heading("", x["label"], "", "")[0], "code": (k[6:] if k.startswith("meter:") else "") if own else "", "name": mine["radio"].get(k, ""), "n": x["n"], "seen": x["seen"], "mine": own, "kd": "radio", "tk": ticket("radio", k),
                    **({"use": x.get("use"), "temp": x.get("temp")} if own else {}),
                    "band": x["band"], "snr": x["snr"], "info": x["info"], **look("", x["label"], "", x["group"])})
    return out


def needle():
    """Just enough for the signal meter, which asks several times a second."""
    now, top, own = time.time(), None, {}
    with lock:
        for k, d in bt.items():
            if d["dbm"] is None or now - d["seen"] > 10:
                continue
            if k in mine["bt"]:
                own[k] = d["dbm"]
            if not top or d["dbm"] > top[0]:
                hide = d.get("group") in classify.HIDDEN and k not in mine["bt"]
                top = (d["dbm"], "Personal Device" if hide else mine["bt"].get(k) or (headed(d, False)["title"] if d.get("label") else "Unknown Bluetooth Device"))
        return {"top": top, "own": own, "hit": [now - hits[-1][0], hits[-1][1]] if hits else None,
                "wifi": [max(0, air_wifi["next"] - now), WAIT] if air_wifi["on"] else None,
                "tune": [radio["tune"][0], now - radio["tune"][1], HOP] if radio.get("tune") else None}


# Kinds that were sorted differently before: old label -> new category and label (None: drop it)
RESORTED = {"Google Nest device": ("nest", "Google Nest device"), "Google device": ("nest", "Google device"), "LaMetric clock": ("smart", "LaMetric clock"), "HomeKit accessory": ("smart", "HomeKit accessory"),
            "Smart light": ("light", "Smart light"), "Car (Tesla)": ("vehicle", "Tesla"), "Windows computer": ("computer", "Windows computer"), "AirPlay speaker or Apple TV": ("tv", "AirPlay speaker or Apple TV"),
            "Etekcity device": ("smart", "Smart home device"), "Qingdao Haier Technology device": ("appliance", "Appliance"), "Ricoh Company device": ("office", "Printer or office device"),
            "Bluetooth SIG Specification Reserved Def device": None}


def resort():
    """Tidies the life list after the sorting rules improve."""
    c = db()
    try:
        with c:
            c.execute("UPDATE OR REPLACE day_kinds SET label=replace(label, 'gadget', 'device') WHERE label LIKE '%gadget%'")
            for g, label, first, most in c.execute("SELECT * FROM life_list").fetchall():
                if "gadget" in label:
                    c.execute("DELETE FROM life_list WHERE kind=? AND label=?", (g, label))
                    label = label.replace("gadget", "device")
                    c.execute("INSERT INTO life_list VALUES(?,?,?,?) ON CONFLICT(kind, label) DO UPDATE SET most=max(most, excluded.most), first_day=min(first_day, excluded.first_day)", (g, label, first, most))
                new = RESORTED.get(label, (g, label)) if g in ("home", "smart", "phone", "audio", "unknown") else (g, label)
                if new == (g, label):
                    continue
                c.execute("DELETE FROM life_list WHERE kind=? AND label=?", (g, label))
                if new:
                    c.execute("INSERT INTO life_list VALUES(?,?,?,?) ON CONFLICT(kind, label) DO UPDATE SET most=max(most, excluded.most), first_day=min(first_day, excluded.first_day)", (*new, first, most))
    finally:
        c.close()


def case_view():
    c = work["case"]
    if not c:
        return None
    return {"id": c.id, "number": c.info["number"], "title": c.info["title"], "examiner": c.info["examiner"], "opened": c.info["opened"], "n": c.counted, "error": work.get("error", ""),
            "scope": [{"kind": k, "key": d, "name": n} for (k, d), n in c.scope.items()], "log": c.seq}


def snapshot():
    now = time.time()
    with lock:
        check_session()
        near = {k: d for k, d in bt.items() if now - d["seen"] <= NEAR}
        out = {"build": int(os.path.getmtime(os.path.join(HERE, "scanner.html"))), "cats": classify.titles(), "rec": dict(rec), "case": case_view(), "hits": collections.Counter(b for t, b in hits if now - t < 3600), "now": now, "up": now - start, "radio": radio, "blue": {k: blue[k] for k in ("on", "error")}, "count": count,
               "minutes": list(minutes), "learn": {k: max(0, v - now) for k, v in learn.items()},
               "life": life, "prefs": prefs, "all": everything(now, live_keep()), "bands": bands_on,
               "others": sum(k not in mine["bt"] for k in near),
               "tires": [{"key": k, "name": n, **tires.get(k, {})} for k, n in mine["tire"].items()],
               "radios": [{"key": k, "name": n, **air.get(k, {"group": "meter" if k.startswith("meter:") else "radio"})} for k, n in mine["radio"].items()]
                         + [{"key": k, "kd": "wifi", "name": n, "group": "wifi", "label": "Wi-Fi network" + (": " + wifi_code(nets[k]) if k in nets else ""), "seen": nets.get(k, {}).get("seen", 0), "finds": nets.get(k, {}).get("finds") or (wifi.findings(nets[k]["aps"].values()) if k in nets else None)} for k, n in mine["wifi"].items()],
               "wifi": air_wifi,
               "pics": {"logos": len(logo_names), "judge": bool(Image), "found": sum("neat" in v or "mine" in v for k, v in products.items() if not k.startswith("logo:")), "stamp": pics_changed(), "resting": max(0, resting["until"] - now), **image_job}, "log": {"level": prefs["log"], "errors": trouble_count["error"], "warnings": trouble_count["warning"]}, "pages": {"found": sum(bool(v["url"]) for v in found.values()), "left": len(wanted) if prefs["pages"] else 0}, "credits": {k: v for k, v in products.items() if "title" in v},
               "bt": [{"key": k, "name": n, "group": bt.get(k, {}).get("group") or "unknown", "photo": os.path.basename(photo_path("bt", k)) if os.path.exists(photo_path("bt", k)) else "",
                       **look(bt.get(k, {}).get("name") or n, bt.get(k, {}).get("label", ""), bt.get(k, {}).get("maker", ""), bt.get(k, {}).get("group") or "unknown", n), "dbm": bt.get(k, {}).get("dbm"), "seen": bt.get(k, {}).get("seen", 0),
                       "here": k in near, "maker": bt.get(k, {}).get("maker", ""), "label": bt.get(k, {}).get("label", ""), "rot": bool(bt.get(k, {}).get("rot")), **(headed(bt[k], True) if bt.get(k, {}).get("label") else {"title": "", "code": ""}), "nest": k in mine["nest"].values(),
                       "n": bt.get(k, {}).get("n", 0), "facts": bt.get(k, {}).get("facts", []), "hist": [[int(now // 60) - a, b] for a, b in bt.get(k, {}).get("hist", ())]} for k, n in mine["bt"].items()]}
        out["earlier"] = earlier(now, out["all"])
        if learn["tire"] > now:           # only sensors heard since you pressed the button
            t0 = learn["tire"] - LEARN
            out["pickTires"] = sorted(({"key": k, **t} for k, t in tires.items() if k not in mine["tire"] and t["seen"] >= t0),
                                      key=lambda t: (-t["n"], -(t["rssi"] or -99)))[:12]
        if learn["bt"] > now:             # anything with a name, plus unnamed things in the room with you
            private = lambda d: d.get("group") in classify.HIDDEN
            out["pickBt"] = sorted(({"key": k, "name": "" if private(d) else d["name"], **({"title": "Personal Device", "code": ""} if private(d) or not d.get("label") else headed(d, False)), "dbm": d["dbm"], "label": "Personal device" if private(d) else d.get("label", ""),
                                     "rot": bool(d.get("rot")), "phone": d.get("group") == "phone"} for k, d in near.items()
                                    if k not in mine["bt"] and d["dbm"] is not None and (d["name"] or d["dbm"] >= -70)), key=lambda d: (d["rot"], -d["dbm"]))[:40]
    return out


class Web(BaseHTTPRequestHandler):
    def reply(self, body, kind="application/json"):
        self.send_response(200)
        for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff")):
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def local(self):
        ok = self.headers.get("Host", "").split(":")[0] in ("localhost", "127.0.0.1")
        if not ok:
            self.send_error(403)
        return ok

    def do_GET(self):
        if not self.local():
            return
        if self.path == "/data":
            self.reply(json.dumps(snapshot()).encode())
        elif self.path == "/needle":
            self.reply(json.dumps(needle()).encode())
        elif self.path == "/recordings":
            with lock:
                self.reply(json.dumps([dict(zip(("id", "name", "start", "planned", "stop"), r)) for r in rows("SELECT * FROM recordings ORDER BY id DESC")]).encode())
        elif re.fullmatch(r"/(report|csv)/\d{1,9}", self.path):
            _, what, i = self.path.split("/")
            with lock:                             # so a temporary session can't end halfway through
                r = report(int(i)) if what == "report" else sheet(int(i))
            if r is None:
                self.send_error(404)
            elif what == "report":
                self.reply(json.dumps(r).encode())
            else:
                self.reply(r, "text/csv; charset=utf-8")
        elif self.path == "/session.db":
            with lock:
                b = b""
                if rec.get("id") == TEMP:
                    with open(SESSION, "rb") as f:
                        b = f.read()
            self.reply(b, "application/vnd.sqlite3") if b else self.send_error(404)
        elif self.path == "/cases":
            self.reply(json.dumps(casefile.sealed()).encode())
        elif re.fullmatch(r"/case/[a-z0-9-]{1,80}/(verify|report|zip)", self.path):
            _, _, i, what = self.path.split("/")
            try:
                if what == "verify":
                    self.reply(json.dumps(casefile.verify(i)).encode())
                elif what == "zip":
                    self.reply(casefile.pack(i), "application/zip")
                else:
                    with open(os.path.join(casefile.folder(i), "report.html"), "rb") as f:
                        self.reply(f.read(), "text/html; charset=utf-8")
            except (KeyError, OSError):
                self.send_error(404)
        elif self.path == "/log":
            self.reply(json.dumps(log_lines()).encode())
        elif self.path == "/log.txt":
            self.reply("\n".join("  ".join(p) for p in log_lines()).encode(), "text/plain; charset=utf-8")
        elif self.path == "/brand.png":
            with open(os.path.join(HERE, "brand.png"), "rb") as f:
                self.reply(f.read(), "image/png")
        elif self.path in ("/icons.svg", "/app.svg"):
            with open(os.path.join(HERE, self.path[1:]), "rb") as f:
                self.reply(f.read(), "image/svg+xml")
        elif re.fullmatch(r"/(logo/[a-z0-9-]{1,40}|product/[a-z0-9-]{1,40}|photo/[0-9a-f]{20})(\?.*)?", self.path):
            what, n = self.path.partition("?")[0][1:].split("/")
            for p in ([os.path.join(LOGOS, n + e) for e in (".png", ".svg", ".jpg", ".webp")] if what == "logo" else [os.path.join(PRODUCTS if what == "product" else PHOTOS, n)]):
                if os.path.isfile(p):
                    with open(p, "rb") as f:
                        b = f.read(8_000_000)
                    if picture(b):
                        return self.reply(b, picture(b))
            self.send_error(404)
        elif self.path == "/":
            with open(os.path.join(HERE, "scanner.html"), "rb") as f:
                self.reply(f.read(), "text/html; charset=utf-8")
        else:
            self.send_error(404)

    def do_POST(self):
        if not self.local():
            return
        if self.headers.get("X-Gadgets") != "1":      # blocks other web pages from sending changes
            return self.send_error(403)
        if self.path.startswith("/photo?"):        # a picture you chose for one of your own devices
            key, size = urllib.parse.unquote(self.path[7:]), int(self.headers.get("Content-Length", 0))
            b = self.rfile.read(size) if 0 <= size <= 8_000_000 else b""
            p = photo_path("bt", key)
            if key not in mine["bt"] or (b and picture(b) not in ("image/png", "image/jpeg", "image/webp")):
                return self.send_error(400)
            os.makedirs(PHOTOS, exist_ok=True)
            if b:
                with open(p, "wb") as f:
                    f.write(b)
            elif os.path.exists(p):
                os.remove(p)
            return self.reply(b"{}")
        m = re.fullmatch(r"/picture\?(logo|product)=([a-z0-9-]{1,40})", self.path)
        if m:                                      # a picture you chose for a maker or a kind of product
            size = int(self.headers.get("Content-Length", 0))
            b = self.rfile.read(size) if 0 <= size <= 8_000_000 else None
            with lock:
                known = any(m[2] == x.get("lk" if m[1] == "logo" else "pk") for x in everything(time.time(), 3600))
                if b is None or not known or (b and picture(b) not in ("image/png", "image/jpeg", "image/webp")):
                    return self.send_error(400)
                set_picture(m[1], m[2], b)
            return self.reply(b"{}")
        try:
            q = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 32768)))
            kind, do = q["kind"], q.get("do")
            if kind == "prefs":
                with lock:
                    for k in ("names", "logos", "images", "pages"):
                        if k in q:
                            if q[k] is True and k != "names" and not (prefs["warned_" + k] or q.get("agreed") is True):
                                raise ValueError          # the warning has to be accepted first
                            prefs[k] = q[k] is True
                            if prefs[k] and k != "names":
                                prefs["warned_" + k] = True
                    wake.set()
                    if q.get("keep") in KEEPS:
                        prefs["keep"] = q["keep"]
                        note_kinds(time.time())
                    if q.get("log") in LEVELS:
                        prefs["log"] = q["log"]
                        LOG.setLevel(LEVELS[q["log"]])
                    if q.get("warned_own") is True:
                        prefs["warned_own"] = True
                    save_prefs()
                return self.reply(b"{}")
            if kind == "cat":
                with lock:
                    sig = str(q["sig"])[:200]
                    if not sig:
                        raise ValueError
                    if not any(d.get("sig") == sig for d in bt.values()):
                        raise ValueError
                    if q.get("title") is not None:
                        classify.assign(sig, str(q["title"]).strip()[:40])
                    if q.get("name") is not None:
                        key, name = fix_key(sig, str(q.get("model") or "")[:40]), " ".join(str(q["name"]).split())[:60]
                        fixes.pop(key, None)
                        log("DELETE FROM names WHERE key=?", (key,))
                        if name:
                            fixes[key] = name
                            log("INSERT INTO names VALUES(?,?,?)", (key, name, time.time()))
                    for d in bt.values():
                        if d.get("sig") == sig:
                            d["group"] = None
                return self.reply(b"{}")
            if kind == "rec":
                with lock:
                    if do == "start":
                        rec_start(str(q.get("name") or "").strip()[:60] or time.strftime("Recording, %b %-d"), q["hours"], q.get("temp") is True)
                    elif do == "stop":
                        rec_stop()
                    elif do == "delete" and rec.get("id") != int(q["id"]):
                        r = rows("SELECT start, COALESCE(stop, planned) FROM recordings WHERE id=?", (int(q["id"]),))
                        if r:
                            a, b = r[0]
                            for t in ("counts", "types", "my_signal"):
                                log(f"DELETE FROM {t} WHERE minute BETWEEN ? AND ?", (int(a // 60), int(b // 60)))
                            for t in ("my_tires", "my_radio", "my_bluetooth"):
                                log(f"DELETE FROM {t} WHERE ts BETWEEN ? AND ?", (a, b))
                            log("DELETE FROM recordings WHERE id=?", (int(q["id"]),))
                return self.reply(b"{}")
            if kind == "case":
                with lock:
                    c = work["case"]
                    if do == "open" and not c:
                        pick = {(str(k), str(d)): mine[k][d] for k, d in q["scope"] if k in OWN and d in mine[k]}      # only devices marked as yours
                        work["case"] = casefile.create(q, pick, bands_on)
                        work["error"] = ""
                        for name, x in (("Radio", radio), ("Bluetooth", blue), ("Wi-Fi", air_wifi)):
                            on_case("note", "Equipment problem" if x["error"] else "Equipment ready" if x["on"] else "Equipment starting", f"{name}: {x['error'] or ('listening' if x['on'] else 'not listening yet')}")
                        for k, d in bt.items():
                            if time.time() - d["seen"] <= NEAR:
                                on_case("start", k, d["dbm"], d.get("raw"))
                        LOG.info("Case opened")
                    elif c and do == "note" and str(q["text"]).strip():
                        c.note("Examiner's note", str(q["text"]).strip())
                    elif c and do == "scope" and q["what"] in OWN and (q["key"] in mine[q["what"]] or not q.get("on")):
                        c.set_scope(q["what"], q["key"], mine[q["what"]].get(q["key"], ""), q.get("on") is True)
                    elif c and do == "seal":
                        out = c.seal()
                        work["case"] = None
                        LOG.info("Case sealed")
                        return self.reply(json.dumps({"print": out, "id": c.id}).encode())
                    else:
                        raise ValueError
                return self.reply(b"{}")
            if kind == "erase":
                if q.get("what") not in ("logs", "all", "applog"):
                    raise ValueError
                if q["what"] == "applog":
                    log_clear()
                    return self.reply(b"{}")
                with lock:
                    if work["case"]:
                        raise ValueError                      # seal the case first, so nothing goes missing from it
                    erase(q["what"] == "all")
                return self.reply(b"{}")
            assert kind in OWN
            heard = {"tire": tires, "bt": bt, "radio": air, "wifi": nets}[kind]
            if do == "claim" and not prefs["warned_own"]:
                raise ValueError                              # the ownership warning has to be accepted first
            if do == "nearest":                               # phones all look alike, so only the one held next to the antenna can be checked
                with lock:
                    now = time.time()
                    near = sorted(((d["dbm"], k) for k, d in bt.items() if kind == "bt" and d.get("group") == "phone" and k not in mine["bt"] and d["dbm"] is not None and now - d["seen"] < 15), reverse=True)
                    if not prefs["warned_own"] or not near or near[0][0] < CLOSE or len(near) > 1 and near[0][0] - near[1][0] < 8:
                        raise ValueError
                    q["key"], do = near[0][1], "claim"
            if "ticket" in q:                                 # the page never sees the ID of a device that isn't yours
                with lock:
                    q["key"] = next(k for k in heard if ticket(kind, k) == q["ticket"])
            if kind == "radio" and do == "claim" and "number" in q:       # a meter: only with the number printed on it
                n = re.sub(r"\D", "", str(q["number"])).lstrip("0")
                with lock:
                    q["key"] = next(k for k in air if k.startswith("meter:") and len(n) > 3 and n == k[6:].lstrip("0"))
            elif kind == "radio" and do == "claim" and q["key"].startswith("meter:") and q["key"] not in mine["radio"]:
                raise ValueError
            with lock:
                if do == "learn" and kind in ("tire", "bt"):
                    learn[kind] = time.time() + LEARN if q.get("on") else 0
                elif do == "claim" and (q["key"] in heard or q["key"] in mine[kind]):
                    name = first = str(q["name"]).strip()[:40] or "Unnamed"
                    taken, n = {v for k in OWN for x, v in mine[k].items() if x != q["key"]}, 2
                    while name in taken:             # history is kept by name, so every name has to be different
                        name, n = f"{first} {n}", n + 1
                    was = found.get(("page", page_key("", mine[kind].get(q["key"], ""))))
                    if was:                          # renamed: its link comes along
                        keep_link("page", page_key("", name), name, was["url"], was["source"])
                    mine[kind][q["key"]] = name
                    save()
                elif do == "link" and kind == "bt" and q["key"] in mine["bt"]:       # the product page you chose for your own device
                    u = str(q["url"]).strip()
                    if u and not re.fullmatch(LINK, u, re.I) or len(u) > 500:
                        raise ValueError
                    d, n = bt.get(q["key"], {}), mine["bt"][q["key"]]
                    x = look(d.get("name", ""), d.get("label", ""), d.get("maker", ""), d.get("group") or "unknown")
                    find = product(x["brand"], x["find"] if x["exact"] else "", n)[1]
                    key = page_key(find, n)
                    if u:
                        keep_link("page", key, find or n, u, "you")
                    else:
                        found.pop(("page", key), None)
                        log("DELETE FROM links WHERE kind='page' AND key=?", (key,))
                elif do == "forget":
                    on_case("set_scope", kind, q["key"], "", False)
                    mine[kind].pop(q["key"], None)
                    mine["nest"] = {n: k for n, k in mine["nest"].items() if k in mine["bt"]}
                    for f in ("facts", "hist", "raw", "use", "temp") if kind != "tire" else ():
                        heard.get(q["key"], {}).pop(f, None)
                    save()
                else:
                    return self.send_error(400)
        except (ValueError, KeyError, TypeError, AssertionError, StopIteration):
            return self.send_error(400)
        except (OSError, sqlite3.Error) as e:
            tell("error", f"Couldn't save that: {type(e).__name__}: {e}")
            return self.send_error(500)
        self.reply(b"{}")

    def log_message(self, *a):
        pass


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        e = sys.exc_info()[1]
        if not isinstance(e, OSError):   # a closed browser tab is not an error
            tell("error", f"Page request failed: {''.join(traceback.format_exception(e))[-900:]}")


def options():
    p = argparse.ArgumentParser(description="Sam's SDR Scanner: see the Bluetooth and radio devices around you, live, in your browser.")
    p.add_argument("--port", type=int, metavar="N", help=f"port for the page, 1024 to 65535 (normally {PORT})")
    p.add_argument("--bands", default="315,433,915", metavar="LIST", help="radio bands to visit: any of 315,345,433,915 (normally 315,433,915)")
    p.add_argument("--no-radio", action="store_true", help="Bluetooth only")
    p.add_argument("--no-bluetooth", action="store_true", help="radio only")
    p.add_argument("--no-wifi", action="store_true", help="leave Wi-Fi out")
    p.add_argument("--wifi", default="", metavar="NAME", help="the Wi-Fi adapter to scan with, such as wlan1 (normally a spare one)")
    p.add_argument("--bluetooth", default="", metavar="NAME", help="the Bluetooth radio to use, such as hci1 (normally the built-in one)")
    p.add_argument("--no-browser", action="store_true", help="don't open the page automatically")
    a = p.parse_args()
    if a.port is not None and not 1024 <= a.port <= 65535:
        p.error("choose a port from 1024 to 65535")
    bad = [b for b in a.bands.split(",") if b not in BANDS]
    if bad:
        p.error("choose from these bands: 315,345,433,915")
    return a


def ours(port):
    """Is this scanner already running on that port?"""
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"http://localhost:{port}/", timeout=3) as r:
            return "<title>Sam’s SDR Scanner</title>" in r.read(2000).decode("utf-8", "replace")
    except (OSError, ValueError):
        return False


def open_port(wanted):
    """The server and its port. Without a choice from you, a busy port just means trying another."""
    for port in [wanted] if wanted else [PORT, *range(8100, 8111)]:
        try:
            return Server(("127.0.0.1", port), Web), port
        except OSError:
            if ours(port):
                return None, port
            if wanted:
                sys.exit(f"Port {port} is in use by another program. Try a different one, such as --port {port + 1 if port < 65535 else 9000}")
            print(f"Port {port} is in use by another program. Trying another.", flush=True)
    sys.exit("Couldn't find a free port. Choose one with --port, such as --port 9000")


def main():
    global stopping
    a = options()
    log_setup()
    threading.excepthook = lambda a: tell("error", f"{a.thread.name if a.thread else 'A part'} stopped working: {''.join(traceback.format_exception(a.exc_type, a.exc_value, a.exc_traceback))[-900:]}")
    srv, port = open_port(a.port)
    url = f"http://localhost:{port}"
    if not srv:
        print(f"The scanner is already running. Open this in your browser:\n\n    {url}\n", flush=True)
        if not a.no_browser:
            webbrowser.open(url)
        return
    srv.daemon_threads = True
    bands_on.extend(b for b in BANDS if b in a.bands.split(","))
    life_list()
    find_logos()
    load_products()
    load_links()
    try:
        work["case"] = casefile.resume()
    except (OSError, ValueError, KeyError, IndexError, sqlite3.Error) as e:
        tell("error", f"The open case couldn't be continued: {type(e).__name__}: {e}")
    resort()
    if not rows("SELECT 1 FROM recordings"):      # history from before recordings existed
        old = rows("SELECT MIN(minute), MAX(minute) FROM counts")[0]
        if old[0]:
            log("INSERT INTO recordings(name, start, planned, stop) VALUES(?,?,?,?)", ("First run", old[0] * 60, old[1] * 60 + 59, old[1] * 60 + 59))
    rec_resume()
    blue["wanted"] = a.bluetooth
    if a.no_radio:
        radio["error"] = "Radio is switched off for this run."
    else:
        threading.Thread(target=radio_loop, args=(bands_on,), daemon=True).start()
    if a.no_bluetooth:
        blue["error"] = "Bluetooth is switched off for this run."
    else:
        threading.Thread(target=blue_loop, daemon=True).start()
        threading.Thread(target=detail_loop, daemon=True).start()
    if a.no_wifi or not (shutil.which("iw") and shutil.which("nmcli")):
        air_wifi["error"] = "Wi-Fi is switched off for this run." if a.no_wifi else "Wi-Fi needs iw and NetworkManager."
    else:
        threading.Thread(target=wifi_loop, args=(a.wifi,), daemon=True).start()
    threading.Thread(target=tidy, daemon=True).start()
    threading.Thread(target=image_loop, daemon=True).start()
    threading.Thread(target=page_loop, daemon=True).start()
    LOG.info(f"Started on port {port}, listening on " + ", ".join(bands_on) + " MHz")
    if not Image:
        tell("warning", "python3-pil isn't installed, so photos from Wikimedia can't be checked and are skipped")
    print(f"\nSam's SDR Scanner is running. {'Open this in' if a.no_browser else 'Opening'} your browser:\n\n    {url}\n\nPress Ctrl+C to stop.", flush=True)
    if not a.no_browser:
        threading.Timer(1, webbrowser.open, [url]).start()
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        stopping = True
        LOG.info("Stopped")
        for p in list(procs):
            p.terminate()
        for p in list(procs):
            try:
                p.wait(4)
            except subprocess.TimeoutExpired:
                p.kill()
        with lock:
            on_case("note", "Recording interrupted", "The scanner was stopped with the case open")
            work["case"] = None
        print("\nStopped.")


if __name__ == "__main__":
    main()
