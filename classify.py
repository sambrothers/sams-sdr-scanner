"""Works out what kind of device something is, using only what it announces about itself.

Order: your own rules, then its name, its official Bluetooth type, its services, its maker.
If a device gives an official type that has no category here, a new category is made for it.
lookup.json holds the public maker and type lists. Nothing is looked up online.
"""
import json, os, re

HERE = os.path.dirname(os.path.abspath(__file__))
MINE = os.path.join(HERE, "my_categories.json")
with open(os.path.join(HERE, "lookup.json"), encoding="utf-8") as f:
    LOOKUP = json.load(f)

# id: (title, color family)
CATS = {"tire": ("Tire sensors", 2), "meter": ("Utility meters", 3), "weather": ("Weather and temperature sensors", 4), "remote": ("Remotes and sensors", 4), "radio": ("Other radio devices", 4), "wifi": ("Wi-Fi networks", 5),
        "lock": ("Locks", 5), "camera": ("Cameras and doorbells", 5), "alarm": ("Smoke and security alarms", 5), "garage": ("Garage doors and gates", 5),
        "light": ("Lights", 6), "climate": ("Heating, cooling and air", 6), "appliance": ("Appliances", 6), "nest": ("Google and Nest", 6), "smart": ("Other smart home", 6), "home": ("Home devices", 6),
        "tv": ("TVs and streaming", 7), "audio": ("Speakers and earbuds", 7), "phone": ("Phones and tablets", 1), "computer": ("Computers and accessories", 1), "office": ("Printers and office", 1),
        "watch": ("Watches and fitness", 1), "vehicle": ("Cars and vehicles", 2), "tag": ("Trackers and beacons", 5), "health": ("My health devices", 1), "police": ("My police equipment", 0), "personal": ("Personal devices", 0), "unknown": ("Not identified", 0)}
NAMES = [("smart", "Smart plug", r"_H50[89]\d(_|$)"), ("audio", "Bose SoundLink Flex", r"flex soundlink|soundlink flex"), ("tv", "NVIDIA Shield", r"\bshield\b"), ("audio", "Bose SoundLink", r"soundlink"), ("climate", "Humidifier", r"^LUH-|humidif"), ("watch", "WHOOP band", r"whoop"), ("office", "Voice recorder", r"notta"),
         ("lock", "Smart lock", r"schlage|kwikset|\byale\b|august|\block|ultraloq|nuki|tedee|igloo|sesame|wyze lock|\bassa\b|lockly"),
         ("garage", "Garage door opener", r"\bmyq|chamberlain|liftmaster|genie|ratgdo|garage"),
         ("camera", "GR camera", r"^GR_[0-9A-F]{6}$"), ("camera", "Camera or doorbell", r"\bcam\b|camera|gopro|arlo|blink|wyze ?cam|eufy|doorbell|\bring[ -]|insta360|\bdji\b"),
         ("alarm", "Smoke or security alarm", r"smoke|first alert|kidde|simplisafe|\badt\b|alarm|protect"),
         ("tag", "Tracker tag", r"\btile\b|airtag|smarttag|chipolo|tracker|pebblebee"),
         ("vehicle", "Tesla", r"^S[0-9a-f]{16}C$"), ("vehicle", "Car", r"\b(ford|toyota|honda|bmw|audi|subaru|kia|hyundai|jeep|volvo|chevy|nissan|mazda|lexus|rivian|carplay|obd|vlink)\b"),
         ("climate", "GoveeLife fan", r"(?:govee_|ihoment_|gv)h71[01]\d"), ("climate", "GoveeLife air purifier", r"(?:govee_|ihoment_|gv)h712\d"), ("climate", "GoveeLife heater", r"(?:govee_|ihoment_|gv)h713[0-5]"), ("climate", "GoveeLife humidifier", r"(?:govee_|ihoment_|gv)h71(?:4\d|60)"), ("climate", "GoveeLife dehumidifier", r"(?:govee_|ihoment_|gv)h715[01]"), ("appliance", "GoveeLife kettle", r"(?:govee_|ihoment_|gv)h717[13]"), ("appliance", "GoveeLife ice maker", r"(?:govee_|ihoment_|gv)h7172"), ("appliance", "GoveeLife appliance", r"(?:govee_|ihoment_|gv)h71"), ("light", "LED light strip", r"elk-|bledom|triones|ledble|melk"), ("light", "Smart light", r"govee_h[67]|ihoment|\bhue\b|lifx|\blight|\blamp|\bbulb|\bled\b|lumary|nanoleaf|wiz_"),
         ("climate", "Thermostat, fan or air cleaner", r"ecobee|thermostat|levoit|vesync|humidif|purif|dyson|\bfan\b|hvac|sensibo"),
         ("weather", "Temperature sensor", r"govee_h5|gvh5|thermobeacon|\btp3\d\d|lywsd|ruuvi|inkbird|\batc_"),
         ("appliance", "Appliance", r"\[lg\] ?(dryer|washer|fridge|refrig|oven|range|dish|styler)|litter|fridge|refrigerat|washer|dryer|\boven\b|dishwash|roomba|irobot|roborock|vacuum|instant pot|joule|coffee|toothbrush|oral-b|sonicare"),
         ("tv", "TV or streaming box", r"\btv\b|webos|bravia|roku|chromecast|\bshield\b|fire ?tv|aquos|vizio"),
         ("audio", "Speaker or earbuds", r"sound|speaker|buds|airpod|headphone|\bbose\b|\bjbl\b|sonos|\bhw-|beats|\becho\b|nest audio|marshall|\bue boom|wh-1000|wf-1000"),
         ("watch", "Watch or fitness band", r"watch|fitbit|garmin|forerunner|fenix|whoop|\boura\b|amazfit|polar |charge \d|versa"),
         ("phone", "Phone or tablet", r"iphone|ipad|galaxy [saz]\d|pixel \d|\bphone\b|tablet"),
         ("computer", "Computer or accessory", r"macbook|laptop|desktop|\bimac\b|surface|keyboard|mouse|trackpad|\bmx \w+|xbox|dualsense|controller|joy-con|steam"),
         ("office", "Printer or office device", r"printer|brother|epson|canon|\bhp |officejet|laserjet|envy|dymo|notta"),
         ("smart", "LaMetric clock", r"^LM\d{3,}$"), ("smart", "Smart home device", r"nest|homgar|tuya|wyze|\bplug\b|\bswitch\b|smartthings|aqara|eve ")]
# official Bluetooth type number -> category. Anything missing here gets a category of its own.
LOOKS = {1: "phone", 2: "computer", 3: "watch", 4: "smart", 5: "tv", 6: "remote", 8: "tag", 9: "tag", 10: "audio", 12: "weather", 15: "computer", 17: "watch", 18: "watch",
         19: "smart", 21: "smart", 22: "light", 23: "climate", 24: "climate", 25: "climate", 26: "climate", 27: "climate", 28: "lock", 30: "smart", 31: "light", 32: "smart",
         33: "audio", 34: "audio", 35: "vehicle", 36: "appliance", 37: "audio", 39: "tv", 40: "tv", **{n: "health" for n in (13, 14, 16, 41, 49, 50, 51, 52, 53, 54, 55)}}
APPLE = {0x02: ("tag", "Beacon"), 0x06: ("smart", "HomeKit accessory"), 0x07: ("audio", "Apple earbuds"), 0x09: ("tv", "AirPlay speaker or Apple TV"), 0x12: ("tag", "Find My tag or device"),
         0x0B: ("watch", "Apple Watch"), **{n: ("phone", "Apple phone, tablet or computer") for n in (0x0C, 0x0D, 0x0E, 0x0F, 0x10)}}
SERVICES = [("fd5a", "tag", "Samsung tracker tag"), ("feed", "tag", "Tile tracker"), ("feaa", "tag", "Beacon"), ("fe2c", "audio", "Earbuds or speaker"), ("fe07", "audio", "Sonos speaker"),
            ("fe24", "lock", "August smart lock"), ("fd6f", "phone", "Phone"), ("fef3", "phone", "Android phone"), ("feaf", "nest", "Google Nest device"), ("feb0", "nest", "Google Nest device"), ("fe9f", "nest", "Google device"), ("fea0", "nest", "Google device"),
            ("fff6", "smart", "Matter home device"), ("a201", "smart", "Tuya home device"), ("fd50", "smart", "Tuya home device"), ("fe0f", "light", "Philips Hue light"), ("fcd2", "weather", "Sensor"),
            ("181a", "weather", "Environment sensor"), ("1816", "watch", "Cycling sensor"), ("1812", "computer", "Keyboard, mouse or controller"), ("184e", "audio", "Bluetooth audio"), ("110b", "audio", "Speaker or headphones"),
            *((u, "health", "Health device") for u in ("1808", "1809", "180d", "1810", "181d", "181f", "1822", "183a", "fdf0"))]
MAKERS = [("lock", "Smart lock", r"assa abloy|allegion|master lock|sentrilock|salto|mul-t-lock|igloohome|tedee|\byale\b|dormakaba|\block\b"),
          ("health", "Health device", r"dexcom|medtronic|abbott|insulet|omron|roche|resmed|philips respironics|withings|hearing|resound|oticon|starkey|phonak|sonova|widex|tandem|senseonics|ypsomed|biotronik|lifescan|ascensia|boston sci|jude medical|nonin|cochlear|medical|healthcare|diabetes|\bhealth"),
          ("audio", "Speaker or earbuds", r"\bbose\b|sonos|harman|jabra|gn netcom|sennheiser|skullcandy|bang & olufsen|audio|plantronics|beats"),
          ("watch", "Watch or fitness band", r"garmin|fitbit|polar electro|suunto|whoop|huami|fossil|peloton|wahoo"), ("light", "Smart light", r"signify|lifx|lutron|lighting|nanoleaf|ledvance"),
          ("tag", "Tracker tag", r"^tile|chipolo|pebblebee"), ("climate", "Thermostat, fan or air cleaner", r"ecobee|resideo|honeywell|dyson|sensibo"), ("vehicle", "Car", r"bmw|volkswagen|tesla|ford motor|toyota|general motors|daimler|mercedes|volvo|honda|nissan|hyundai|rivian|automotive"),
          ("camera", "Camera or doorbell", r"gopro|ring llc|arlo|axis comm"), ("office", "Printer or office device", r"\bhp\b|canon|epson|brother|zebra|ricoh|xerox|lexmark|kyocera"), ("computer", "Computer or accessory", r"microsoft|logitech|razer|nintendo|valve|dell"),
          ("tv", "TV or appliance", r"^lg elec|^lg$|roku|vizio"), ("appliance", "Appliance", r"procter|whirlpool|irobot|miele|bsh|samsung sds|haier|electrolux|weber-stephen|sharkninja|de'?longhi"), ("weather", "Sensor", r"ruuvi|sensirion"), ("nest", "Google Nest device", r"^nest labs"), ("nest", "Google device", r"^google"), ("smart", "Smart home device", r"tuya|amazon|etekcity|eve systems|allterco|aqara|leviton|wyze|anker"),
          ("phone", "Samsung device", r"samsung electronics")]
# Nest devices announce a model number. Numbers are from Nest's own open-source Weave code.
NEST = {**dict.fromkeys((1, 2, 3, 4, 0x0A, 0x0B, 0x14, 0x15), ("climate", "Nest Thermostat")), **dict.fromkeys((6, 7, 0x0F), ("climate", "Nest heating control")),
        **dict.fromkeys((5, 9, 0x1E, 0x1F, 0x20, 0x21), ("alarm", "Nest Protect smoke alarm")), **dict.fromkeys((0x0D, 0x10, 0x11, 0x12), ("camera", "Nest Cam"))}
# HomeKit accessories announce their type
HOMEKIT = {2: ("smart", "HomeKit bridge"), 3: ("climate", "HomeKit fan"), 4: ("garage", "HomeKit garage door"), 5: ("light", "HomeKit light"), 6: ("lock", "HomeKit lock"), 7: ("smart", "HomeKit outlet"), 8: ("smart", "HomeKit switch"),
           9: ("climate", "HomeKit thermostat"), 10: ("smart", "HomeKit sensor"), 11: ("alarm", "HomeKit security system"), 14: ("smart", "HomeKit blinds"), 15: ("smart", "HomeKit button"), 17: ("camera", "HomeKit camera"), 18: ("camera", "HomeKit doorbell"),
           **{n: ("climate", "HomeKit heating, cooling or air") for n in range(19, 24)}, 28: ("smart", "HomeKit sprinkler"), 31: ("tv", "HomeKit TV")}
ICONS = [("audio", "audio", "Speaker or headphones"), ("video-display", "tv", "TV or screen"), ("multimedia", "tv", "Media player"), ("phone", "phone", "Phone"), ("computer", "computer", "Computer"),
         ("watch", "watch", "Watch"), ("printer", "office", "Printer"), ("camera", "camera", "Camera"), ("input", "computer", "Keyboard, mouse or controller")]
for _t in (NAMES, MAKERS):
    _t[:] = [(g, l, re.compile(p, re.I)) for g, l, p in _t]
try:
    with open(MINE, encoding="utf-8") as f:
        mine = json.load(f)
    assert isinstance(mine["rules"], dict) and isinstance(mine["titles"], dict)
except (OSError, ValueError, KeyError, TypeError, AssertionError):
    mine = {"titles": {}, "rules": {}}
auto = {}                                # categories made on the fly from official types


def slug(t):
    return re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")[:30] or "other"


def titles():
    """Every category there is right now, as id: [title, color family]."""
    return {**{k: list(v) for k, v in CATS.items()}, **{k: [t, 4] for k, t in auto.items()}, **{k: [t, 3] for k, t in mine["titles"].items()}}


def reset():
    mine.update(titles={}, rules={})
    auto.clear()


def signature(name, label, maker):
    """A family of similar devices, never one single device: serial numbers become wildcards."""
    if name:
        name = polite(name)
        s = re.sub(r"(?i)(?<![a-z])[0-9a-f]*\d[0-9a-f]*|\d+[0-9a-z]*", "#", name)
        s = re.sub(r"(#[\W_]*)+", "#", s)
        if len(re.sub(r"[^A-Za-z]", "", s)) >= 2:
            return "name:" + s.lower()
    return "" if label == "Unknown Bluetooth" else f"type:{maker}|{label}".lower()


def assign(sig, title):
    """You moved something: remember it for everything of that kind. Empty title undoes it."""
    if not title:
        mine["rules"].pop(sig, None)
    else:
        k = next((i for i, (t, _) in titles().items() if t.lower() == title.lower()), None)
        if not k:
            k = "my-" + slug(title)
            mine["titles"][k] = title[:40]
        mine["rules"][sig] = k
    used = set(mine["rules"].values())
    mine["titles"] = {k: t for k, t in mine["titles"].items() if k in used}
    with open(MINE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(mine, f, indent=1, ensure_ascii=False)
    os.replace(MINE + ".tmp", MINE)


def codes(d):
    """The short service codes a device announces, such as feaf."""
    get = lambda k: (d.get(k) or {}).get("data")
    return list(dict.fromkeys(u[4:8].lower() if re.match(r"(?i)0000....-0000-1000-8000-00805f9b34fb$", u) else "private" for u in [*(get("UUIDs") or []), *(get("ServiceData") or {})]))


def clue(d):
    """What there is to go on when a device can't be identified. Nothing here is unique to one device."""
    man = [int(k) for k in (d.get("ManufacturerData") or {}).get("data") or {}]
    out = [f"service {c} ({LOOKUP['services'][c]})" if c in LOOKUP["services"] else f"service {c}" for c in codes(d) if c != "private"][:3]
    kind = nest_kind(d)
    if kind and not nest(d):
        b = next(iter(kind.values()))["data"]
        out = [f"Nest product number {b[6] | b[7] << 8}"]
    out += ["a private service"] * ("private" in codes(d)) + [f"maker code {k} isn't registered" for k in man if not real_maker(k)][:1]
    return ", ".join(out)


def real_maker(k):
    m = LOOKUP["companies"].get(str(k), "")
    return "" if "Reserved" in m or m.startswith("Bluetooth SIG") else m


def nest(d):
    """The model number a Nest device announces, if it does."""
    for u, v in ((d.get("ServiceData") or {}).get("data") or {}).items():
        b = (v or {}).get("data") or []
        # length, type 1, version (2 bytes), vendor 0x235A, model. The rest is its serial-like ID: see nest_id.
        if u.lower().startswith("0000feaf-") and len(b) >= 8 and b[1] == 1 and b[4:6] == [0x5A, 0x23]:
            return NEST.get(b[6] | b[7] << 8)


def nest_kind(d):
    """The part of a Nest broadcast that says which product it is, without its ID. For remembering between broadcasts."""
    for u, v in ((d.get("ServiceData") or {}).get("data") or {}).items():
        b = (v or {}).get("data") or []
        if u.lower().startswith("0000feaf-") and len(b) >= 8 and b[1] == 1 and b[4:6] == [0x5A, 0x23]:
            return {u: {"data": b[:8]}}


UNIT = re.compile(r"MyQ-[0-9A-Z]{3,}|[A-Z0-9]{5}")


def unit(name, maker):
    """A name that belongs to one device rather than a model, such as N704B or MyQ-113. Empty for anything else."""
    return name if name and UNIT.fullmatch(name) and (name.startswith("MyQ-") or maker in ("Google", "Nest Labs", "Nest Labs Inc.")) else ""


def nest_id(d):
    """The fixed ID a Nest device announces. Only for devices marked as yours, to follow them when their Bluetooth ID changes."""
    for u, v in ((d.get("ServiceData") or {}).get("data") or {}).items():
        b = (v or {}).get("data") or []
        if u.lower().startswith("0000feaf-") and len(b) >= 16 and b[1] == 1 and b[4:6] == [0x5A, 0x23] and any(b[8:16]):
            return bytes(b[8:16]).hex()
    return ""


SHORT = {"Nest Protect smoke alarm": "Nest Protect", "HomeKit garage door": "HomeKit Garage Door Opener", "Unknown Bluetooth": "Unknown Bluetooth Device", "LaMetric clock": "LaMetric Time Clock"}
SMALL = {"or", "and", "of", "a"}
FILLER = {"webos", "tv", "ble", "le", "smart", "device", "ihoment", "gvh", "gv"}       # words in broadcast names that say nothing extra


def tv(brand_name, model_name):
    """'77" OLED TV' from OLED77C3AUA. Only what the model number really says: the 85 in QNED85AQA is a series, not a size."""
    kind = next((k for k in ("OLED", "QNED", "NANO") if brand_name == "LG" and k in model_name.upper()), "").replace("NANO", "NanoCell")
    size = re.match({"LG": r"(?:OLED)?(\d\d)", "Samsung": r"(?:QN|UN|KQ|QE|UE)(\d\d)", "Sony": r"(?:XR|KD|K)-?(\d\d)"}.get(brand_name, r"(?!)"), model_name, re.I)
    size = f'{size[1]}"' if size and 24 <= int(size[1]) <= 98 else ""
    return " ".join(x for x in (size, kind, "TV") if x)


def heading(name, label, brand_name, model_name):
    """(what it is, its model or ID), the same way for every device: ('Schlage Smart Lock', '0011B8B2'), ('LG TV', 'OLED77C3AUA').
    name is what it broadcasts. The second part isn't called a serial number, because often it's only part of an ID."""
    t = SHORT.get(label, label)
    if t.startswith("TV or") and re.search(r"\btv\b|bravia|webos", name, re.I):
        t = tv(brand_name, model_name)
    t = " ".join(w if w.lower() in SMALL and i or re.search(r"[A-Z]", w) else w[:1].upper() + w[1:] for i, w in enumerate(t.split()))
    if brand_name and label == "Unknown Bluetooth":
        t = f"{brand_name} Device"
    first = model_name.split()[0] if model_name else ""
    if first.isalpha() and not first.isupper():                 # a product name, such as Flip 6 or SoundLink Flex, not a number
        t, model_name = model_name, ""
    if brand_name and brand_name.lower() == t.lower():
        t += " Car" if brand_name in CARS else " Device"
    elif brand_name and not re.search(rf"\b{re.escape(brand_name)}(?:Life)?\b", t, re.I):
        t = f"{brand_name} {t}"
    rest = name.replace(model_name, " ") if model_name else name
    rest = re.sub(r"^\[[^\]]*\]", " ", rest)
    if brand_name:
        rest = re.sub(rf"(?i)(?<![a-z]){re.escape(brand_name)}(?![a-z])", " ", rest)
    known = {w.lower() for w in re.split(r"[\s_\-]+", t)} | FILLER
    if model_name:
        known |= {w.lower() for w in re.split(r"[\s_\-]+", model_name)}
    left = [w for w in re.split(r"[\s_\-]+", rest) if w and w.lower() not in known]
    if any(re.fullmatch(r"[^\W\d_]*[a-z][^\W\d_]*(['’]s)?", w) and len(w) > 2 for w in left):      # someone named it, so keep that whole
        left = [name]
    elif left == [w for w in re.split(r"[\s_\-]+", name) if w]:
        left = [name] if left else []
    return t, ", ".join(x for x in (model_name, " ".join(left)) if x)


CARS = {"Tesla", "Ford", "Toyota", "Honda", "BMW", "Audi", "Hyundai", "Kia", "Subaru", "Nissan", "Volvo"}

# Health devices that can be told by their own name, even when they don't say who made them
BODY = re.compile(r"dexcom|^dxcm|medtronic|freestyle ?libre|omnipod|insulet|omron|^bp[-_ ]?\d|resmed|airsense|hearing aid|oticon|phonak|resound|starkey|widex|glucose|insulin|\bcgm\b|pacemaker|\bcpap\b", re.I)

# Police equipment can give away where an officer is, so it's only ever shown as "Personal device".
POLICE = re.compile(r"\baxon\b|\btaser\b|motorola solutions|watchguard video|digital ally|wolfcom|reveal media|body ?-?(worn|cam)", re.I)
HIDDEN = ("health", "police")            # kinds of other people's devices that are never described


how = ""          # what the last guess was based on: "code" (a standard code it broadcasts), "name", "service", "maker" or nothing


def guess(name, d):
    global how
    how = "code"
    get = lambda k: (d.get(k) or {}).get("data")
    man = {int(k): (v or {}).get("data") or [] for k, v in (get("ManufacturerData") or {}).items()}
    maker = next((real_maker(k) for k in man if real_maker(k)), "") or next((LOOKUP["services"][c] for c in codes(d) if c in LOOKUP["services"]), "")
    if any(POLICE.search(t) for t in [name or "", *(real_maker(k) for k in man), *(LOOKUP["services"].get(c, "") for c in codes(d))]):
        return "police", "Police equipment", maker
    if name and BODY.search(name):
        return "health", "Health device", maker
    known = nest(d)
    if known:
        return *known, "Google"
    for g, label, pat in NAMES:
        if name and pat.search(name):
            how = "name"
            return g, label, maker
    look = get("Appearance")
    if isinstance(look, int) and look >> 6:
        kind = LOOKUP["appearance"].get(str(look >> 6))
        if kind:
            label = kind[1].get(str(look & 63)) or kind[0]
            g = "garage" if look in (28 << 6 | 2, 28 << 6 | 7) else LOOKS.get(look >> 6)
            if not g:                    # an official type we have no category for: make one
                g = slug(kind[0])
                auto[g] = kind[0]
            return g, label, maker
    hap = man.get(0x004C) or []
    if len(hap) > 10 and hap[0] == 6 and hap[9] | hap[10] << 8 in HOMEKIT:
        return *HOMEKIT[hap[9] | hap[10] << 8], maker if maker != "Apple" else ""
    if 0x004C in man:
        how = "service"
        return (*APPLE.get((man[0x004C] or [0])[0], ("phone", "Apple device")), "Apple")
    ids = " ".join([*(get("UUIDs") or []), *(get("ServiceData") or {})]).lower()
    for code, g, label in SERVICES:
        if "0000" + code + "-" in ids:
            how = "service"
            return g, label, maker
    icon = str(get("Icon") or "")
    for key, g, label in ICONS:
        if key in icon:
            return g, label, maker
    for g, label, pat in MAKERS:
        if maker and pat.search(maker):
            how = "maker"
            return g, label, maker
    how = "maker" if maker else ""
    return "unknown", (maker + " device") if maker else "Unknown Bluetooth", maker


def classify(name, d):
    """(category, what it is, maker, family signature)"""
    g, label, maker = guess(name, d)
    sig = signature(name, label, maker)
    return mine["rules"].get(sig, g), label, maker, sig


# maker as people know it, its logo file name, and how to spot it in a name or an official maker name
BRANDS = [(b, l, re.compile(p, re.I)) for b, l, p in (
    ("Apple", "apple", r"^apple|iphone|ipad|macbook|airpod|\bimac\b|apple watch"), ("Samsung", "samsung", r"samsung|galaxy|\bhw-"), ("Google", "google", r"^google|pixel|chromecast|\bnest\b"), ("LG", "lg", r"\[lg\]|^lg\b|webos"),
    ("Govee", "govee", r"govee|^gvh|ihoment"), ("iHome", "ihome", r"\bihome\b"), ("Schlage", "schlage", r"schlage|allegion"), ("Yale", "yale", r"\byale\b"), ("Kwikset", "kwikset", r"kwikset"), ("August", "august", r"\baugust\b"),
    ("Chamberlain", "chamberlain", r"myq|chamberlain|liftmaster"), ("NVIDIA", "nvidia", r"nvidia|\bshield\b"), ("Bose", "bose", r"\bbose\b"), ("Sonos", "sonos", r"sonos"), ("JBL", "jbl", r"\bjbl\b"), ("Beats", "beats", r"\bbeats\b"),
    ("Sony", "sony", r"\bsony\b|bravia|w[hf]-1000"), ("Roku", "roku", r"\broku\b"), ("Garmin", "garmin", r"garmin|forerunner|fenix"), ("Fitbit", "fitbit", r"fitbit|versa"), ("Tesla", "tesla", r"^tesla|^S[0-9a-f]{16}C$"),
    ("Tile", "tile", r"^tile\b"), ("Ring", "ring", r"^ring\b"), ("Wyze", "wyze", r"wyze"), ("Philips Hue", "philipshue", r"\bhue\b|signify"), ("LIFX", "lifx", r"lifx"), ("LaMetric", "lametric", r"^LM\d{3,}$|lametric"),
    ("Microsoft", "microsoft", r"^microsoft|surface|xbox"), ("Amazon", "amazon", r"^amazon|\becho\b"), ("Logitech", "logitech", r"logitech"), ("HP", "hp", r"^hp\b"), ("Dell", "dell", r"^dell\b"), ("Epson", "epson", r"epson"), ("Brother", "brother", r"^brother"),
    ("Canon", "canon", r"^canon"), ("iRobot", "irobot", r"irobot|roomba"), ("ecobee", "ecobee", r"ecobee"), ("Levoit", "levoit", r"levoit|vesync|^LUH-"), ("WHOOP", "whoop", r"whoop"), ("Notta", "notta", r"notta"), ("Whisker", "whisker", r"litter-?robot"), ("Tuya", "tuya", r"tuya"), ("Espressif", "espressif", r"espressif"),
    ("DJI", "dji", r"\bdji\b"), ("GoPro", "gopro", r"gopro"), ("PlayStation", "playstation", r"playstation|dualsense"), ("Nintendo", "nintendo", r"nintendo|joy-con"), ("Toyota", "toyota", r"toyota"), ("Honda", "honda", r"honda"), ("Ford", "ford", r"^ford\b"),
    ("BMW", "bmw", r"\bbmw\b"), ("Audi", "audi", r"\baudi\b"), ("Hyundai", "hyundai", r"hyundai"), ("Kia", "kia", r"\bkia\b"), ("Subaru", "subaru", r"subaru"), ("Nissan", "nissan", r"nissan"), ("Volvo", "volvo", r"volvo"))]


# Model numbers people would recognize, by maker. Only text that matches one of these is ever treated as a model,
# so serial numbers and personal names never are.
MODELS = [(b, re.compile(p, re.I)) for b, p in (
    ("LG", r"\b(?:(?:OLED|QNED|NANO)\d\d[A-Z0-9]{2,8}|\d\d(?:U|N|Q|S|L)[A-Z0-9]{4,9})\b"), ("Samsung", r"\b(?:QN|UN|KQ|QE|UE)\d\d[A-Z0-9]{3,10}\b|\bHW-[A-Z]{1,3}\d{2,4}[A-Z]{0,2}\b"),
    ("Sony", r"\b(?:WH|WF|WI|SRS|HT|KD|XR|K)-[A-Z0-9]{3,10}\b"), ("Govee", r"(?:(?<=_)|(?<=GV))H[0-9A-F]{4}(?=_|$)"), ("Levoit", r"\b(?:LUH|LAP|LEH|LV|LPF)-[A-Z0-9]{3,8}\b"), ("Etekcity", r"\b(?:ESW|EFS|ESF)-?[A-Z0-9]{3,8}\b"),
    ("Epson", r"\b(?:ET|XP|WF|EP|SC|DS)-[A-Z]?\d{3,5}\b"), ("Brother", r"\b(?:HL|MFC|DCP|QL|PT)-[A-Z]?\d{3,5}[A-Z]{0,3}\b"), ("Canon", r"\b(?:TS|TR|MG|MX|G|LBP|MF)\d{3,5}\b"),
    ("HP", r"\b(?:OfficeJet|LaserJet|DeskJet|ENVY|Smart Tank)(?: Pro)?(?: MFP)? [A-Z]?\d{3,5}\b"), ("JBL", r"\b(?:Flip|Charge|Clip|Go|Xtreme|Pulse|Boombox|PartyBox|Tune|Live) ?\d{1,3}\w{0,3}\b"),
    ("Bose", r"\b(?:QC ?\d\d(?: II)?|QuietComfort(?: Ultra)?(?: Earbuds| Headphones)?|SoundLink (?:Flex|Micro|Mini|Max|Color|Revolve\+?)|Flex SoundLink)\b"), ("Garmin", r"\b(?:Forerunner|fenix|Venu|Instinct|Vivoactive|Edge) ?\d{0,4}\w?\b"),
    ("Fitbit", r"\b(?:Charge|Versa|Inspire|Sense|Luxe) ?\d?\b"), ("GoPro", r"\bHERO ?\d{1,2}\b"), ("Logitech", r"\bMX (?:Master|Anywhere|Keys|Ergo|Vertical)(?: \d\w?)?\b"), ("Notta", r"\bNotta Memo(?: Pro)?\b"), ("DJI", r"\b(?:Mini|Air|Mavic|Osmo|Avata) ?(?:Pro|Pocket|Action)? ?\d?\b"))]


KNOWN = {b for b, _ in MODELS}
# For makers not listed above, including new ones: only the usual catalog style, such as ET-4850 or XR-55A80K.
# Anything else could be a serial number, so it's left alone.
ANY_MODEL = re.compile(r"(?<![A-Za-z0-9-])[A-Z]{1,4}-[A-Z]{0,2}\d{2,5}[A-Z]{0,4}(?![A-Za-z0-9-])")
NEWER = os.path.join(HERE, "makers.json")


def add_makers(rows):
    """Companies registered since lookup.json was made."""
    for r in rows:
        k, n = str(int(r["code"])), str(r["name"]).strip()[:80]
        if n:
            LOOKUP["companies"].setdefault(k, n)


try:
    with open(NEWER, encoding="utf-8") as f:
        add_makers(json.load(f))
except (OSError, ValueError, KeyError, TypeError):
    pass


def model(name, brand_name):
    """The exact model a device's own name gives away, such as 'OLED77C3AUA', or nothing."""
    m = next((m for b, p in MODELS if b == brand_name and (m := p.search(name or ""))), None)
    if not m and brand_name and brand_name not in KNOWN:
        m = ANY_MODEL.search(name or "")
    t = " ".join(m[0].split()) if m else ""
    return "SoundLink Flex" if t.lower() == "flex soundlink" else t


def brand(name, label, maker):
    """(maker's everyday name, logo file name)"""
    for text in (name, maker, label):
        for b, l, pat in BRANDS if text else ():
            if pat.search(text):
                return b, l
    m = everyday(maker)
    return m, slug(m) if m else ""


def everyday(maker):
    """'Qingdao Haier Technology' becomes 'Haier': what people call the company."""
    m = re.sub(r"\([^)]*\)", " ", maker)
    m = re.sub(r"(?i)\b(the|qingdao|shenzhen|hangzhou|guangdong|shanghai|beijing|co|company|corporation|corp|inc|llc|ltd|limited|gmbh|ag|ab|bv|asa|technology|technologies|electronics|electronic|international|holdings?|group|systems?|services|mfg|manufacturing|industries|usa|america)\b\.?", " ", m)
    return " ".join(m.replace(",", " ").split()) or maker


def polite(name):
    """'Sarah's iPhone' becomes 'Someone's iPhone', for devices that aren't yours."""
    return re.sub(r"^.{1,40}?['’]s\b", "Someone's", name)
