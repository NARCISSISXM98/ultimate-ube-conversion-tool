# UBE Male Tailor - a HIMBO -> UBE fork of UBE Tailor (Copyright (C) 2026 Desertravel). GNU GPL v3 or later.
"""Where everything is: the Mod Organizer 2 modpack the user picked, and the tool's own folders.

The user picks the folder of their modpack once (the folder with ModOrganizer.exe / ModOrganizer.ini); the rest
is read from ModOrganizer.ini: game folder, profile, mods, overwrite. Works for portable instances (ini next to the
exe, e.g. Wabbajack lists) and global ones (ini in %LOCALAPPDATA%\\ModOrganizer\\<name>).

Settings: %LOCALAPPDATA%\\UBE Male Tailor\\settings.json (or the folder in the UBE_MALE_TAILOR_HOME environment variable).
The other modules read the paths below at import time; after the modpack changes the program restarts.
"""
import configparser
import ctypes
import hashlib
import json
import os
import re
import struct

TOOL = os.path.dirname(os.path.abspath(__file__))
HOME = os.environ.get("UBE_MALE_TAILOR_HOME") or os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "UBE Male Tailor")
SETTINGS = os.path.join(HOME, "settings.json")
OUTPUT_MOD_NAME = "UBE Male Tailor Output"
AUTHOR = "vanilla -> HIMBO / CBBE -> UBE, all in one"   # tagline shown in the window (credits: CREDITS.md)
VERSION = "0.4.0-beta"
# converted male meshes live in their own folder, so they never collide with female !UBE conversions
MESH_PREFIX = "!UBEM"
PREFIX_KEY = MESH_PREFIX.lower() + "\\"
GAMES = ("Skyrim Special Edition",)
GLOBAL_INSTANCES = os.path.join(os.environ.get("LOCALAPPDATA") or "", "ModOrganizer")


# ---------------------------------------------------------------- ModOrganizer.ini
def _unwrap(v):
    v = v.strip()
    m = re.match(r"^@ByteArray\((.*)\)$", v)
    if m:
        v = m.group(1)
    if len(v) >= 2 and v[0] == v[-1] == '"':
        v = v[1:-1]
    return v.replace("\\\\", "\\")


def read_ini(path):
    cp = configparser.RawConfigParser(strict=False, interpolation=None)
    cp.optionxform = str
    with open(path, encoding="utf-8", errors="replace") as f:
        cp.read_file(f)

    def g(sec, key):
        return _unwrap(cp.get(sec, key)) if cp.has_option(sec, key) else ""
    return {"game": g("General", "gameName"), "game_path": g("General", "gamePath"),
            "profile": g("General", "selected_profile"), "base": g("Settings", "base_directory"),
            "mods": g("Settings", "mod_directory"), "profiles": g("Settings", "profiles_directory"),
            "overwrite": g("Settings", "overwrite_directory")}


def layout(ini_path, profile=None):
    """All folders of one modpack, from its ModOrganizer.ini."""
    d = read_ini(ini_path)
    inst = os.path.dirname(os.path.abspath(ini_path))
    base = os.path.normpath(d["base"].replace("%BASE_DIR%", inst)) if d["base"] else inst

    def sub(v, default):
        v = (v or default).replace("%BASE_DIR%", base)
        return os.path.normpath(v if os.path.isabs(v) else os.path.join(base, v))
    L = {"ini": os.path.abspath(ini_path), "instance": inst, "base": base, "game_name": d["game"],
         "game": os.path.normpath(d["game_path"]) if d["game_path"] else "",
         "mods": sub(d["mods"], "%BASE_DIR%/mods"), "profiles": sub(d["profiles"], "%BASE_DIR%/profiles"),
         "overwrite": sub(d["overwrite"], "%BASE_DIR%/overwrite")}
    L["profile_name"] = profile or d["profile"]
    L["profile"] = os.path.join(L["profiles"], L["profile_name"])
    L["data"] = os.path.join(L["game"], "Data") if L["game"] else ""
    return L


def profiles(L):
    d = L["profiles"]
    if not os.path.isdir(d):
        return []
    return sorted((p for p in os.listdir(d) if os.path.isfile(os.path.join(d, p, "modlist.txt"))), key=str.lower)


def problems(L):
    """What is wrong with this modpack for the tool (empty list = fine)."""
    out = []
    if L["game_name"] and L["game_name"] not in GAMES:
        out.append(f"This modpack is for '{L['game_name']}'. UBE Male Tailor works with Skyrim Special Edition only.")
    if not L["data"] or not os.path.isdir(L["data"]):
        out.append(f"Game folder not found: {L['game'] or '(not set in ModOrganizer.ini)'}")
    if not os.path.isdir(L["mods"]):
        out.append(f"Mods folder not found: {L['mods']}")
    if not os.path.isfile(os.path.join(L["profile"], "modlist.txt")):
        out.append(f"Profile not found: {L['profile_name']}")
    elif not os.path.isfile(os.path.join(L["profile"], "plugins.txt")):
        out.append(f"The profile '{L['profile_name']}' has no plugins.txt yet. Start the game from MO2 once.")
    return out


def global_instances():
    d = GLOBAL_INSTANCES
    if not d or not os.path.isdir(d):
        return []
    return [os.path.join(d, n, "ModOrganizer.ini") for n in sorted(os.listdir(d))
            if os.path.isfile(os.path.join(d, n, "ModOrganizer.ini"))]


def inis_in(folder):
    """ModOrganizer.ini files that belong to a folder the user picked (MO2 folder, instance folder, a subfolder)."""
    folder = os.path.abspath(folder)
    for up in (folder, os.path.dirname(folder), os.path.dirname(os.path.dirname(folder))):
        ini = os.path.join(up, "ModOrganizer.ini")
        if os.path.isfile(ini):
            return [ini]
    if os.path.isfile(os.path.join(folder, "ModOrganizer.exe")):
        return global_instances()                 # MO2 installed without a portable instance
    return []


def _running_mo2_dirs():
    out = []
    try:
        psapi, k = ctypes.windll.psapi, ctypes.windll.kernel32
        arr, needed = (ctypes.c_ulong * 8192)(), ctypes.c_ulong()
        psapi.EnumProcesses(arr, ctypes.sizeof(arr), ctypes.byref(needed))
        for pid in arr[:needed.value // 4]:
            h = k.OpenProcess(0x1000, False, pid)            # query limited information
            if not h:
                continue
            buf, n = ctypes.create_unicode_buffer(1024), ctypes.c_ulong(1024)
            if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) and \
                    buf.value.lower().endswith("\\modorganizer.exe"):
                out.append(os.path.dirname(buf.value))
            k.CloseHandle(h)
    except Exception:
        pass
    return out


def guesses():
    """Likely modpacks, best first: an MO2 that is running, a modpack around the tool's folder, global instances."""
    seen, out = set(), []
    for ini in [i for d in _running_mo2_dirs() for i in inis_in(d)] + inis_in(TOOL) + global_instances():
        key = os.path.normcase(os.path.abspath(ini))
        if key not in seen:
            seen.add(key)
            out.append(ini)
    return out


# ---------------------------------------------------------------- settings
def load_settings():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_settings(s):
    os.makedirs(HOME, exist_ok=True)
    tmp = SETTINGS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=1)
    os.replace(tmp, SETTINGS)


S = load_settings()
L = None
try:
    if S.get("ini") and os.path.isfile(S["ini"]):
        L = layout(S["ini"], S.get("profile"))
except (OSError, configparser.Error):
    L = None
READY = L is not None and not problems(L)

if READY:
    INSTANCE, MODS, OVERWRITE, PROFILE, DATA = L["instance"], L["mods"], L["overwrite"], L["profile"], L["data"]
    OUT_MOD = os.path.normpath(S.get("output_dir") or os.path.join(MODS, OUTPUT_MOD_NAME))
    _key = hashlib.sha1(os.path.normcase(L["ini"] + "|" + L["profile_name"]).encode("utf-8")).hexdigest()[:10]
    WORK = os.path.join(HOME, "work", re.sub(r"[^A-Za-z0-9_\-]", "_", L["profile_name"])[:30] + "_" + _key)
    os.makedirs(WORK, exist_ok=True)
else:
    INSTANCE = MODS = OVERWRITE = PROFILE = DATA = OUT_MOD = WORK = None


def need_ready():
    if not READY:
        raise RuntimeError("No modpack chosen yet. Start UBE Male Tailor and pick your Mod Organizer 2 folder.")


# ---------------------------------------------------------------- the modpack's virtual file system
_ML = {}


def _modlist():
    """modlist.txt, read again only when the file changes (the patch build asks for the mod folders per mesh)."""
    p = os.path.join(PROFILE, "modlist.txt")
    st = os.stat(p)
    key = (os.path.normcase(p), st.st_mtime_ns, st.st_size)
    if _ML.get("key") != key:
        with open(p, encoding="utf-8", errors="replace") as f:
            mods = [ln[1:].rstrip("\r\n") for ln in f if ln.startswith("+") and not ln.rstrip().endswith("_separator")]
        _ML.clear()
        _ML.update(key=key, mods=mods, dirs=[OVERWRITE] + [os.path.join(MODS, m) for m in mods] + [DATA], has={})
    return _ML


def enabled_mods():
    """Enabled mods, highest priority first (modlist.txt lists the highest priority first)."""
    return list(_modlist()["mods"])


def _hidden(name):
    """Tests only: UBE_MALE_TAILOR_HIDE_PLUGINS="a*.esp;b.esp" makes the tool act as if those plugins were not
    enabled (to try a modpack as if it had no UBE patches yet)."""
    import fnmatch
    pats = [p.strip().lower() for p in os.environ.get("UBE_MALE_TAILOR_HIDE_PLUGINS", "").split(";") if p.strip()]
    return any(fnmatch.fnmatch(name.lower(), p) for p in pats)


def enabled_plugins():
    out = []
    with open(os.path.join(PROFILE, "plugins.txt"), encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if line.startswith("*") and not _hidden(line[1:]):
                out.append(line[1:])
    return out


def load_order():
    """Plugin names (lower case) in load order."""
    p = os.path.join(PROFILE, "loadorder.txt")
    if not os.path.isfile(p):
        p = os.path.join(PROFILE, "plugins.txt")
    with open(p, encoding="utf-8", errors="replace") as f:
        return [ln.strip().lstrip("*").lower() for ln in f if ln.strip() and not ln.startswith("#")]


def loose_dirs():
    """Folders whose files the game sees, highest priority first (overwrite, mods, then the game's Data)."""
    return list(_modlist()["dirs"])


def dirs_with(sub):
    """loose_dirs() that have the folder sub (e.g. "meshes"): only they can hold a file under it, so lookups skip
    the rest (a modpack has 2000+ mods, a few hundred with meshes, about ten with meshes/!UBE). Looked at again
    at most every 20 s, so a folder BodySlide or MO2 makes meanwhile is found."""
    import time
    ml = _modlist()
    hit = ml["has"].get(sub.lower())
    if hit is None or time.time() - hit[0] > 20:
        hit = ml["has"][sub.lower()] = (time.time(), [d for d in ml["dirs"] if os.path.isdir(os.path.join(d, sub))])
    return list(hit[1])


def find(rel, dirs=None):
    """Winning loose file for a Data-relative path, or None."""
    for d in dirs or loose_dirs():
        p = os.path.join(d, rel)
        if os.path.isfile(p):
            return p
    return None


def bodyslide_dirs(sub):
    """Existing CalienteTools\\BodySlide\\<sub> folders of the modpack, highest priority first."""
    out = []
    for d in loose_dirs():
        p = os.path.join(d, "CalienteTools", "BodySlide", sub)
        if os.path.isdir(p):
            out.append(p)
    return out


def find_shapedata(filename, folder=None):
    """A BodySlide ShapeData file by name, in any mod (whatever the mod is called). folder = its ShapeData folder
    if known (faster). Returns the path or None."""
    for d in bodyslide_dirs("ShapeData"):
        names = [folder] if folder else os.listdir(d)
        for n in names:
            p = os.path.join(d, n, filename)
            if os.path.isfile(p):
                return p
    if folder:
        return find_shapedata(filename)
    return None


def output_mod_enabled():
    return os.path.normcase(os.path.dirname(OUT_MOD)) != os.path.normcase(MODS) or \
        os.path.basename(OUT_MOD).lower() in (m.lower() for m in enabled_mods())


def mo2_running():
    return bool(_running_mo2_dirs())


def inside_mo2():
    """True when MO2 started this process (its virtual file system DLL is loaded in us)."""
    try:
        k = ctypes.windll.kernel32
        return bool(k.GetModuleHandleW("usvfs_x64.dll") or k.GetModuleHandleW("usvfs_x86.dll"))
    except Exception:
        return False


def can_edit_profile():
    """MO2 keeps the profile files in memory and writes them back, so they may only be changed while MO2 is
    closed. Not even when MO2 started us: it writes its own lists again as soon as the user starts another program
    from it (BodySlide), and our change is lost. While MO2 is open the tool asks the user to tick instead.
    UBE_MALE_TAILOR_READONLY_PROFILE=1 (tests) never allows it."""
    if os.environ.get("UBE_MALE_TAILOR_READONLY_PROFILE"):
        return False
    return not mo2_running()


def enable_output_mod():
    """Put the output mod at the top priority of modlist.txt, enabled. True if written (or already there)."""
    if output_mod_enabled():
        return True
    if not can_edit_profile():
        return False
    name = os.path.basename(OUT_MOD)
    p = os.path.join(PROFILE, "modlist.txt")
    with open(p, "rb") as f:
        raw = f.read()
    nl = "\r\n" if b"\r\n" in raw else "\n"
    lines = [ln for ln in raw.decode("utf-8", "replace").splitlines() if ln[1:].lower() != name.lower()]
    head = [i for i, ln in enumerate(lines) if ln.startswith("#")]
    lines.insert(head[-1] + 1 if head else 0, "+" + name)      # modlist.txt: first line = highest priority
    backup(p)
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(nl.join(lines) + nl)
    return True


def backup_dir():
    import datetime
    d = os.path.join(HOME, "backups", datetime.date.today().isoformat())
    os.makedirs(d, exist_ok=True)
    return d


def backup(path):
    """Copy a file into today's backup folder once (the first copy of the day is kept)."""
    import shutil
    bk = os.path.join(backup_dir(), os.path.basename(path))
    if os.path.isfile(path) and not os.path.exists(bk):
        shutil.copy2(path, bk)
    return bk


# ---------------------------------------------------------------- what the tool needs from other mods / programs
# Found by their file names wherever they are installed (any mod name, overwrite or the game's Data folder).
UBE_PLUGIN = "UBE_AllRace.esp"
UBE_PARTS = ()                                      # (UBE Tailor's female parts: not used by the male fork)
UBE_MALE_RX = re.compile(r"^ube\b.*\b(body|hands?|feet|foot)\b.*\bmale\b", re.I)
HIMBO_RX = re.compile(r"himbo", re.I)
REFIT_RX = re.compile(r"^\s*refit\s*:\s*himbo\s+vanilla\b", re.I)
_CACHE = {}


def _attr(el, name):
    """XML attribute, any letter case: BodySlide reads RefTemplates case-insensitively and mods write both
    'sourceFile' and 'sourcefile' (HIMBO uses the latter)."""
    low = name.lower()
    return next((v for k, v in el.attrib.items() if k.lower() == low), None)


def bodyslide_file(rel):
    """Winning file for a path relative to CalienteTools\\BodySlide (e.g. 'SliderSets\\HIMBO.osp'), or None."""
    parts = [x for x in re.split(r"[\\/]+", rel) if x]
    return find(os.path.join("CalienteTools", "BodySlide", *parts)) if parts else None


def _scan_sets():
    """Read every BodySlide project once per process: {set name: dict(osp, out_path, out_file, shapes)}."""
    if "setinfo" in _CACHE:
        return _CACHE["setinfo"]
    import xml.etree.ElementTree as ET
    out = {}
    for d in bodyslide_dirs("SliderSets"):         # highest priority first: the first one seen wins
        for fn in sorted(os.listdir(d)):
            if not fn.lower().endswith(".osp"):
                continue
            try:
                root = ET.parse(os.path.join(d, fn)).getroot()
            except (ET.ParseError, OSError):
                continue
            for ss in root.iter("SliderSet"):
                name = ss.get("name") or ""
                if name in out:
                    continue
                out[name] = {"osp": os.path.join(d, fn),
                             "out_path": (ss.findtext("OutputPath") or "").strip().replace("/", "\\").lower(),
                             "out_file": (ss.findtext("OutputFile") or "").strip().lower(),
                             "shapes": [(sh.text or "").strip() for sh in ss.findall("Shape")]}
    _CACHE["setinfo"] = out
    return out


def slider_sets():
    """{slider set name: winning .osp path} of every BodySlide project in the modpack (read once per process)."""
    return {n: v["osp"] for n, v in _scan_sets().items()}


def ube_male_sets():
    """[(set name, osp)] of UBE's MALE body / hands / feet slider sets (e.g. 'UBE SE 2.0 Release Body Male'), or the
    sets named in the settings ('ube_male_sets': [names]). The female sets are never used."""
    sets = slider_sets()
    want = S.get("ube_male_sets")
    if want:
        return [(n, sets[n]) for n in want if n in sets]
    hits = [n for n in sets if UBE_MALE_RX.search(n) and "female" not in n.lower()]
    hits.sort(key=lambda n: (not n.lower().startswith("ube se 2.0 release"), len(n), n.lower()))
    out, keys = [], set()
    for n in hits:                                  # one set per part: the plainest name wins
        low = n.lower()
        key = "hands" if "hand" in low else "feet" if ("feet" in low or "foot" in low) else "body"
        if key not in keys:
            keys.add(key)
            out.append((n, sets[n]))
    return out


def _template_files():
    """Reference template definition files: every RefTemplates\\*.xml (BodySlide 4.9+, shipped by mods) and the old
    single RefTemplates.xml next to BodySlide (BodySlide 4.0 - 4.8, still present in many installs)."""
    files = []
    for d in bodyslide_dirs("RefTemplates"):
        files += [os.path.join(d, fn) for fn in sorted(os.listdir(d)) if fn.lower().endswith(".xml")]
    for d in loose_dirs():
        p = os.path.join(d, "CalienteTools", "BodySlide", "RefTemplates.xml")
        if os.path.isfile(p):
            files.append(p)
    return files


def ref_templates():
    """[(template name, osp path, slider set name, shape name)] of the HIMBO reference templates, highest priority
    mod first (only those are resolved; the result is kept for the life of the process)."""
    if "templates" in _CACHE:
        return _CACHE["templates"]
    import xml.etree.ElementTree as ET
    extra = (S.get("refit_template") or "").lower()
    seen, out = set(), []
    for path in _template_files():
        try:
            root = ET.parse(path).getroot()
        except (ET.ParseError, OSError):
            continue
        for t in root.iter("Template"):
            name = (t.text or "").strip()
            hay = " ".join([name, _attr(t, "set") or "", _attr(t, "shape") or "", _attr(t, "sourceFile") or ""])
            if not name or name.lower() in seen or not (HIMBO_RX.search(hay) or name.lower() == extra):
                continue
            osp = bodyslide_file(_attr(t, "sourceFile") or "")
            if not osp:
                continue
            seen.add(name.lower())
            out.append((name, osp, _attr(t, "set") or "", _attr(t, "shape") or ""))
    _CACHE["templates"] = out
    return out


def _is_body_template(t):
    """A HIMBO template for the plain body (not a conversion, dress / cloak refit, genitals or hole reference)."""
    low = " ".join(t[:1] + t[2:]).lower()
    return not low.startswith("convert") and not any(w in low for w in (
        "convert", "dress", "cloak", "genital", "hole", "gap", "cover", "hand", "feet", "foot", "sos phys"))


def himbo_body_sets():
    """HIMBO body projects found WITHOUT a template: the project that builds the male body itself (output file
    malebody / malebody_*, under actors\\character\\...) and mentions HIMBO. [(set name, osp, set, shape)]."""
    out = []
    for name, v in _scan_sets().items():
        hay = " ".join([name] + v["shapes"]).lower()
        if "himbo" not in hay or "character" not in v["out_path"]:
            continue
        if not re.match(r"^malebody(_|$)", v["out_file"]):
            continue
        shape = next((sh for sh in v["shapes"] if "himbo" in sh.lower()), v["shapes"][0] if v["shapes"] else "")
        out.append((name, v["osp"], name, shape))
    out.sort(key=lambda t: (len(t[0]), t[0].lower()))
    return out


def reset_cache():
    """Forget the cached BodySlide lookups (after the settings or the mod list changed)."""
    _CACHE.clear()


def refit_template():
    """HIMBO's base body, the body the HIMBO armor was made on, as (name, osp, set, shape); None when not found.
    Order: settings 'refit_template' (a template or a set name); 'Refit: HIMBO Vanilla'; other 'Refit: HIMBO
    Vanilla ...' variants; any plain-body HIMBO template; the project that builds HIMBO's body (any name)."""
    ts = ref_templates()
    want = (S.get("refit_template") or "").lower()
    if want:
        hit = next((t for t in ts if t[0].lower() == want), None)
        if hit:
            return hit
        hit = next((t for t in himbo_body_sets() if t[0].lower() == want), None)
        if hit is None and want in {n.lower() for n in _scan_sets()}:
            n = next(n for n in _scan_sets() if n.lower() == want)
            v = _scan_sets()[n]
            hit = (n, v["osp"], n, v["shapes"][0] if v["shapes"] else "")
        if hit:
            return hit
    # the project that builds HIMBO's body comes first: until 0.3.0 the reference templates were never read
    # (HIMBO writes 'sourcefile' in lower case), so every conversion so far used this body - kept so the HIMBO ->
    # UBE results stay exactly as they were
    body = himbo_body_sets()
    if body:
        return body[0]
    exact = [t for t in ts if t[0].strip().lower() == "refit: himbo vanilla"]
    if exact:
        return exact[0]
    for group in (sorted((t for t in ts if REFIT_RX.match(t[0])), key=lambda t: (len(t[0]), t[0].lower())),
                  sorted((t for t in ts if _is_body_template(t)), key=lambda t: (len(t[0]), t[0].lower()))):
        if group:
            return group[0]
    return None


def himbo_report():
    """What the HIMBO search saw, for the requirements screen when nothing matched."""
    files = _template_files()
    names = [n for n, v in _scan_sets().items() if "himbo" in (n + " ".join(v["shapes"])).lower()]
    return (f"searched {len(files)} reference-template file(s) and {len(_scan_sets())} BodySlide project(s); "
            f"HIMBO templates: {', '.join(t[0] for t in ref_templates()[:5]) or 'none'}; HIMBO-named projects: "
            f"{', '.join(sorted(names)[:6]) or 'none'}")


def himbo_templates():
    return [t for t in ref_templates() if HIMBO_RX.search(t[0])]


# ---------------------------------------------------------------- stage 1: vanilla / SOS / SAM -> HIMBO, vanilla -> CBBE
# Body families the first stage can build on. Each needs its base body (a reference template or the project that
# builds the body) and, ideally, conversion references "Convert: <source> to <family>" from the body's own mod.
CONVERT_RX = re.compile(r"^\s*convert\s*:\s*(.+?)\s+to\s+(.+?)\s*$", re.I)
FAMILY_RX = {"himbo": re.compile(r"himbo", re.I), "cbbe": re.compile(r"\b(cbbe|3ba)\b", re.I)}


def all_templates():
    """[(template name, osp path, slider set name, shape name)] of EVERY reference template the modpack has, highest
    priority mod first (resolved once per process)."""
    if "all_templates" in _CACHE:
        return _CACHE["all_templates"]
    import xml.etree.ElementTree as ET
    seen, out = set(), []
    for path in _template_files():
        try:
            root = ET.parse(path).getroot()
        except (ET.ParseError, OSError):
            continue
        for t in root.iter("Template"):
            name = (t.text or "").strip()
            if not name or name.lower() in seen:
                continue
            osp = bodyslide_file(_attr(t, "sourceFile") or "")
            if not osp:
                continue
            seen.add(name.lower())
            out.append((name, osp, _attr(t, "set") or "", _attr(t, "shape") or ""))
    _CACHE["all_templates"] = out
    return out


def convert_templates(family):
    """[(source label, template)] of the conversion references INTO a body family, e.g. ('Vanilla', 'Convert:
    Vanilla to HIMBO'), ('SAM', ...), ('SOS', ...). A reference into another body of the same family counts too
    (e.g. 'Convert: Vanilla to CBBE' for 3BA: 3BA is built on CBBE's mesh)."""
    rx = FAMILY_RX[family]
    out = []
    for t in all_templates():
        m = CONVERT_RX.match(t[0])
        if not m or not rx.search(m.group(2)) or rx.search(m.group(1)):
            continue                     # not into this family, or between two bodies of the family (CBBE -> 3BA)
        out.append((m.group(1).strip(), t))
    return out


def cbbe_body_template():
    """CBBE's base body (the female body the CBBE / 3BA outfits are made on) as (name, osp, set, shape), or None.
    Settings key 'cbbe_template' picks one by name. 3BA first: UBE Tailor converts 3BA outfits."""
    want = (S.get("cbbe_template") or "").lower()
    ts = all_templates()
    if want:
        hit = next((t for t in ts if t[0].lower() == want), None)
        if hit:
            return hit
    plain = [t for t in ts if FAMILY_RX["cbbe"].search(t[0]) and not CONVERT_RX.match(t[0]) and not any(
        w in t[0].lower() for w in ("outfit", "dress", "cloak", "hand", "feet", "foot", "refit", "nevernude",
                                    "underwear", "pubic", "smp", "collision", "hdt", "ube", " to "))]
    plain.sort(key=lambda t: (not re.search(r"3ba", t[0], re.I), len(t[0]), t[0].lower()))
    if plain:
        return plain[0]
    for name, v in _scan_sets().items():           # no template: the project that builds the female body
        hay = " ".join([name] + v["shapes"]).lower()
        if ("cbbe" in hay or "3ba" in hay) and "character" in v["out_path"] and \
                re.match(r"^femalebody(_|$)", v["out_file"]):
            return (name, v["osp"], name, v["shapes"][0] if v["shapes"] else "")
    return None


def body_sets_named(out_prefix, family):
    """Projects that build a body part of a family (e.g. 'femalehands' + cbbe): [(set name, osp, set, '')]."""
    rx = FAMILY_RX[family]
    out = []
    for n, v in _scan_sets().items():
        if v["out_file"].startswith(out_prefix) and rx.search(n + " " + " ".join(v["shapes"])):
            out.append((n, v["osp"], n, ""))
    out.sort(key=lambda t: (len(t[0]), t[0].lower()))
    return out


def stage1_preset(family):
    """Settings 'himbo_preset' / 'cbbe_preset': the preset the first stage anti-clips at, besides the body's own
    zero shape ('' = zero sliders only)."""
    return S.get(family + "_preset") or ""


def bodyslide_exe():
    """The modpack's BodySlide program. BodySlide 5 ships "BodySlide x64.exe" (and a 32-bit "BodySlide.exe"),
    BodySlide 6 only a 64-bit "BodySlide.exe": when 6 was installed over 5 both are there, so the newer file wins."""
    for d in loose_dirs():
        found = [p for p in (os.path.join(d, "CalienteTools", "BodySlide", n) for n in ("BodySlide x64.exe",
                                                                                      "BodySlide.exe"))
                 if os.path.isfile(p)]
        if found:
            return max(found, key=os.path.getmtime)
    return None


_ADDONS_OK = []


def bodyslide_reads_addons():
    """True when the modpack's BodySlide builds add-on projects (SliderSetAddOn, BodySlide 6): older ones ignore
    them, so the body would lack an add-on's sliders and outfits must not get them either. Unknown counts as no."""
    if not _ADDONS_OK:
        p, ok = bodyslide_exe(), False
        if p:
            try:
                with open(p, "rb") as f:
                    ok = b"SliderSetAddOn" in f.read()
            except OSError:
                pass
        _ADDONS_OK.append(ok)
    return _ADDONS_OK[0]


def mo2_executable(binary_names):
    """Title of the MO2 executable (ModOrganizer.ini [customExecutables]) whose binary is one of binary_names."""
    want = {b.lower() for b in binary_names}
    try:
        cp = configparser.RawConfigParser(strict=False, interpolation=None)
        cp.optionxform = str
        with open(L["ini"], encoding="utf-8", errors="replace") as f:
            cp.read_file(f)
        sec = dict(cp.items("customExecutables")) if cp.has_section("customExecutables") else {}
    except (OSError, configparser.Error, TypeError, KeyError):
        return None
    for k, v in sec.items():
        if k.endswith("\\binary") and os.path.basename(_unwrap(v).replace("/", "\\")).lower() in want:
            return _unwrap(sec.get(k[:-len("binary")] + "title", "")) or None
    return None


def launch_bodyslide():
    """Start BodySlide so that it sees the modpack. MO2 started us: start it directly (it then runs in MO2's
    virtual file system as well). Otherwise ask MO2 to start its own BodySlide entry (moshortcut). Returns
    (started, message)."""
    import subprocess
    exe = bodyslide_exe()
    if not exe:
        return False, "BodySlide was not found in the modpack."
    if inside_mo2():
        subprocess.Popen([exe], cwd=os.path.dirname(exe))
        return True, "BodySlide started."
    title = mo2_executable(["BodySlide x64.exe", "BodySlide.exe"])
    mo = next((os.path.join(d, "ModOrganizer.exe") for d in _running_mo2_dirs() + [L["instance"]]
               if os.path.isfile(os.path.join(d, "ModOrganizer.exe"))), None)
    if not (title and mo):
        return False, ("Start BodySlide from MO2 (add it to MO2's executables if it is not there: Binary = "
                       + exe + "). Started on its own it would not see your mods.")
    subprocess.Popen([mo, f"moshortcut://:{title}"], cwd=os.path.dirname(mo))
    return True, f"BodySlide started through MO2 ('{title}')."


def outfit_studio_exe():
    b = bodyslide_exe()
    if not b:
        return None
    found = [p for p in (os.path.join(os.path.dirname(b), n) for n in ("OutfitStudio x64.exe", "OutfitStudio.exe"))
             if os.path.isfile(p)]
    return max(found, key=os.path.getmtime) if found else None    # the newer one, as for BodySlide


def launch_outfit_studio(project, osp):
    """Open a BodySlide project in Outfit Studio (--project <slider set name> <.osp file>), to touch a piece up by
    hand. Only from inside MO2, so Outfit Studio sees the mods. Returns (started, message)."""
    import subprocess
    exe = outfit_studio_exe()
    if not exe:
        return False, "Outfit Studio was not found next to BodySlide in the modpack."
    if not inside_mo2():
        return False, ("Start the Tailor from MO2 to open Outfit Studio from here (started on its own it would not "
                       f"see your mods). Or start Outfit Studio from MO2: File > Load Project > '{project}'.")
    subprocess.Popen([exe, "--project", project, osp], cwd=os.path.dirname(exe))
    return True, f"Outfit Studio started with '{project}'. Save the project there, then Batch Build in BodySlide."


def plugin_path(name):
    """Winning file of a plugin (mods by priority, overwrite, game Data), or None."""
    return find(name)


def _pynifly_ok(d):
    return bool(d) and os.path.isfile(os.path.join(d, "io_scene_nifly", "pyn", "pynifly.py"))


def pynifly_candidates():
    import glob
    out = [S.get("pynifly") or "", os.path.join(TOOL, "pynifly"), os.path.join(TOOL, "lib", "pynifly"),
           os.path.join(os.path.dirname(TOOL), "pynifly")]
    appdata = os.environ.get("APPDATA") or ""
    if appdata:                                     # PyNifly installed in Blender (add-on or 4.2+ extension)
        for pat in (r"Blender Foundation\Blender\*\scripts\addons",
                    r"Blender Foundation\Blender\*\extensions\*"):
            out += sorted(glob.glob(os.path.join(appdata, pat)), reverse=True)
    return out


def find_pynifly():
    """Folder that holds PyNifly's io_scene_nifly package, or None."""
    return next((os.path.normpath(d) for d in pynifly_candidates() if _pynifly_ok(d)), None)


def uses_obody():
    """OBody NG installed: bodies and armor are then built on Zeroed Sliders and OBody applies the preset in game."""
    if find(os.path.join("SKSE", "Plugins", "OBody.dll")):
        return True
    return any("obody" in m.lower() for m in enabled_mods())


def build_preset_hint():
    """What to pick in BodySlide's Preset box for the Batch Build."""
    return "-Zeroed Sliders- (OBody applies your preset in game)" if uses_obody() else "your UBE male preset"


def stage1_build_hint(family):
    """What to pick in BodySlide's Preset box for the HIMBO / CBBE Batch Build of the first stage."""
    if uses_obody():
        return "-Zeroed Sliders- (OBody applies the presets in game)"
    return stage1_preset(family) or f"your {family.upper()} preset"


def preset():
    return S.get("preset") or ""


def set_preset(name):
    S["preset"] = name
    save_settings(S)


# ---------------------------------------------------------------- the game: SE (1.5.97) or AE (1.6.x)
NEW_ESL_RUNTIME = (1, 6, 1130)      # first runtime that loads plugins with header 1.71 without BEES
BEES_DLL = os.path.join("SKSE", "Plugins", "BackportedESLSupport.dll")


def game_version():
    """(major, minor, build) of the modpack's SkyrimSE.exe (MO2 may point at a 'Stock Game' copy), or None."""
    exe = os.path.join(L["game"], "SkyrimSE.exe") if L and L.get("game") else ""
    if not os.path.isfile(exe):
        return None
    try:
        from ctypes import wintypes
        ver = ctypes.windll.version
        n = ver.GetFileVersionInfoSizeW(exe, None)
        if not n:
            return None
        buf = ctypes.create_string_buffer(n)
        p, ln = ctypes.c_void_p(), wintypes.UINT()
        ok = ver.GetFileVersionInfoW(exe, 0, n, buf) and ver.VerQueryValueW(buf, "\\", ctypes.byref(p), ctypes.byref(ln))
        if not ok or ln.value < 16:
            return None
        ms, ls = struct.unpack_from("<II", ctypes.string_at(p.value, 16), 8)
        return ms >> 16, ms & 0xFFFF, ls >> 16
    except (OSError, AttributeError, ValueError):
        return None


def game_edition():
    """('SE' | 'AE' | None, version text). Read from SkyrimSE.exe; when that cannot be read, the answer the user gave
    the Tailor (settings 'game_edition'). None = unknown: the Tailor asks the user."""
    v = game_version()
    if v:
        return ("AE" if v >= (1, 6, 0) else "SE"), ".".join(map(str, v))
    e = S.get("game_edition")
    return (e, "") if e in ("SE", "AE") else (None, "")


def set_game_edition(e):
    S["game_edition"] = e
    save_settings(S)
