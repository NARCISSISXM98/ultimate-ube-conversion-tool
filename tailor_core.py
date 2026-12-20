# UBE Male Tailor - a HIMBO -> UBE fork of UBE Tailor (Copyright (C) 2026 Desertravel). GNU GPL v3 or later.
"""UBE Male Tailor core: find HIMBO armor, turn it into UBE male BodySlide projects in parallel, grade the fit,
and patch the plugins so UBE races use the converted meshes.

Used by tailor.py (command line) and tailor_gui.pyw (window). BodySlide itself does the final Batch Build.
"""
import json
import multiprocessing
import os
import re
import shutil
import struct
import subprocess
import time
import xml.etree.ElementTree as ET

import numpy as np

import make_projects as mp
import ube_field
from collections import Counter

import env
from nifly_env import NifFile, body_points, knn
from plugin_lib import enabled_plugins, plugin_locations, read_plugin, subrecords, zstr
from resolve_mesh import Resolver

DB = os.path.join(env.WORK, "tailor_db.json") if env.WORK else None
NORD = 0x00013746                      # NordRace: an armor addon that Nords can wear is one UBE races can wear
UBE_PLUGIN = env.UBE_PLUGIN
UBE_RACE_RX = re.compile(r"^00UBE_(Breton|Imperial|Nord|Redguard|DarkElf|HighElf|WoodElf|Orc)Race(Vampire)?$", re.I)
GRADES = {"A": "Excellent", "B": "OK", "C": "Needs review"}
HIMBO_STATES = {"mod": "HIMBO project (from its mod)", "made": "HIMBO made here", "": "Will be made here"}
STATES = {"pending": "Not converted", "built": "Project ready (needs patch)", "done": "Done",
          "native": "Native UBE", "handmade": "Hand-made UBE", "nosupport": "Not supported",
          "head": "Head piece (skipped)",
          "oldrim": "Old LE mesh (port to SE first)", "missing": "Mesh missing in the mod"}


KINDS = {"clothing": "Clothing only", "jewelry": "Jewelry & tails", "device": "Bondage devices",
         "body": "NPC body parts"}


def kind_of(base, slots, plugin):
    """Rough item type, so the list can show clothing only: by mesh folder, biped slots and plugin name."""
    low, s, pl = base.lower(), set(slots), plugin.lower()
    if low.startswith("actors\\"):
        return "body"
    if low.startswith(("devious\\", "zaz")) or "devious" in pl or "zaz" in pl:
        return "device"
    if s and (s <= {35, 36} or s <= {40}):
        return "jewelry"
    return "clothing"


def mesh_files(base):
    """File name endings to try for an armor mesh, the one the game loads first: '_1.nif', '_0.nif' (two weights),
    then '.nif' (a single-weight mesh: this fork keeps its base without '.nif'; BodySlide builds its UBE version as
    _0 / _1 under !UBEM). A base that already ends in '.nif' (UBE Tailor's own convention) is the whole file name."""
    return ("",) if base.lower().endswith(".nif") else ("_1.nif", "_0.nif", ".nif")


def set_name_of(base):
    return mp.set_name_of(base)


def osp_of(base):
    return os.path.join(mp.BS, "SliderSets", mp.safe(set_name_of(base)) + ".osp")


def project_files(set_name):
    """The files Outfit Studio saves for a converted piece's project: its .osp and the ShapeData .nif / .osd."""
    osp = os.path.join(mp.BS, "SliderSets", mp.safe(set_name) + ".osp")
    out = [osp]
    try:
        ss = ET.parse(osp).getroot().find("SliderSet")
        folder = os.path.join(mp.BS, "ShapeData", ss.findtext("DataFolder"))
        src = ss.findtext("SourceFile")
        out += [os.path.join(folder, src), os.path.join(folder, src[:-4] + ".osd")]
    except (OSError, ET.ParseError, AttributeError, TypeError):
        pass
    return out


def project_stamp(set_name):
    """{file: modified time} of a piece's project files (missing files left out)."""
    st = {}
    for f in project_files(set_name):
        try:
            st[f] = os.path.getmtime(f)
        except OSError:
            pass
    return st


def mark_opened(set_name):
    """Opened in Outfit Studio from the Tailor: remember how its project files looked (check_hand_edits)."""
    db = load_db()
    if set_name in db:
        db[set_name]["os_open"] = project_stamp(set_name)
        save_db(db)


def check_hand_edits(studio_running):
    """Pieces opened in Outfit Studio whose project files changed since are 'edited by hand' (db[set]["hand"]):
    Fix clipping, Re-convert and the health check's Fix all leave them alone from then on. A piece Outfit Studio
    closed without saving loses its mark. Returns the set names newly marked."""
    db = load_db()
    marked, changed = [], False
    for name, e in db.items():
        if not isinstance(e, dict) or "os_open" not in e:
            continue
        now = project_stamp(name)
        if any(now.get(f) != t for f, t in e["os_open"].items()):
            e["hand"] = True
            e.pop("os_open")
            marked.append(name)
            changed = True
        elif not studio_running:
            e.pop("os_open")
            changed = True
    if changed:
        save_db(db)
    return marked


def hand_edited(db, set_name):
    return bool(db.get(set_name, {}).get("hand"))


def running(exe):
    """True if a process with this file name runs. tasklist writes in the console's code page (German, French...
    Windows: umlauts, accents), which Python's default decoding can fail on, leaving stdout None: decode leniently
    (only the ASCII file name matters) and never fail."""
    try:
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {exe}", "/NH"], capture_output=True, text=True,
                             encoding="oem", errors="replace", creationflags=0x08000000).stdout
    except (OSError, LookupError, ValueError):
        return False
    return exe.lower() in (out or "").lower()


# ---------------------------------------------------------------- database (heel flag, log line, QA per project)
def load_db():
    try:
        with open(DB, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_db(db):
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    tmp = DB + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=0)
    os.replace(tmp, DB)


# ---------------------------------------------------------------- scan
def female_model(data):
    """The female model (MOD3) of an armor addon as a mesh base (lower case, no _0/_1), or None."""
    for t, x in subrecords(data):
        if t == b"MOD3":
            mo = re.match(r"(?:!ube\\)?(.*)_[01]\.nif$", zstr(x).replace("/", "\\"), re.I)
            return mo.group(1).lower() if mo else None
    return None
_MESH_PREFIX = re.compile(r"(?i)^[\\/]*(data[\\/]+)?meshes[\\/]+")


def mesh_path(m3):
    """An armor addon's model path as the game reads it: meshes-relative, backslashes. Some mods (TEWOBA, a few
    ninistuff outfits) write "meshes\\armor\\..." - the game drops that prefix, so must we, or the mesh is not
    found."""
    return _MESH_PREFIX.sub("", (m3 or "").replace("/", "\\")).lstrip("\\")


def arma_info(data):
    flags, m3, edid, rnam, races = 0, None, "", None, []   # m3: here the MALE model (MOD2)
    for t, x in subrecords(data):
        if t in (b"BOD2", b"BODT"):
            flags = struct.unpack_from("<I", x)[0]
        elif t == b"MOD2":
            m3 = mesh_path(zstr(x))
        elif t == b"EDID":
            edid = zstr(x)
        elif t == b"RNAM" and len(x) == 4:
            rnam = struct.unpack("<I", x)[0]
        elif t == b"MODL" and len(x) == 4:
            races.append(struct.unpack("<I", x)[0])
    return edid, m3, {i + 30 for i in range(32) if flags >> i & 1}, rnam, races


def merged_files():
    import merged_patch
    return merged_patch.merged_files()


_RES = {}
HEAD_ONLY = set()             # plugins not in the patch whose pieces are all head pieces (scan() fills it)


def mesh_exists(base):
    """True if the game can find the outfit mesh (_1 or _0, loose or in a loaded BSA). One resolver per scan."""
    r = _RES.get("r")
    if r is None:
        r = _RES["r"] = Resolver()
    return any(r.resolve(base + s)[0] for s in mesh_files(base))


def is_outdated(rec):
    """A project made with an older conversion method. Methods 2-4 only changed armor WITHOUT a HIMBO BodySlide
    project of its own (stage 1, vanilla / SOS / SAM -> HIMBO), so a project read from a HIMBO project (or made with
    method 4) was still right for them. Method 5 (UBE Tailor 0.9.5's one-bone and metal changes) only changes pieces
    with such shapes: settle_method() marks every older project it leaves the same with "settled": 5, once."""
    m = rec.get("method", 0)
    if m >= mp.METHOD:
        return False
    src = (rec.get("src") or [""])[0] or ""
    stage_ok = m >= 4 or (m >= 1 and "\\shapedata\\" in src.lower())
    return not (stage_ok and rec.get("settled", 0) >= mp.METHOD)


def project_names():
    """Names (lower case) of the BodySlide project files in the output mod. (UBE Tailor 0.9.5 named this one
    project_files too; defined after project_files(set_name), it replaced it and broke project_stamp / hand_edited.)"""
    d = os.path.join(mp.BS, "SliderSets") if mp.BS else ""
    try:
        return {f.lower() for f in os.listdir(d) if f.lower().endswith(".osp")}
    except OSError:
        return set()


def outdated(items):
    """Converted pieces whose project was made with an older conversion method (make_projects.METHOD)."""
    return [i for i in items if i.get("outdated")]


BIG_FOLDER = 25      # a mesh folder with more pieces than this holds many outfits (Caenarvon\Cosplay: hundreds)


def _outfit_keys(items):
    """{base lower: outfit key}. Usually one mesh folder is one outfit. A big folder that many outfits share is split
    by plugin and by the first word of the file name (Sailor_Garter, Sailor_panty -> 'sailor'); a group that is
    still big is not an outfit at all (key None: such pieces are never pulled in with another one)."""
    folder = lambda i: os.path.dirname(i["base"]).lower()
    size = Counter(folder(i) for i in items)
    keys = {}
    for i in items:
        f = folder(i)
        if size[f] <= BIG_FOLDER:
            keys[i["base"].lower()] = f
        else:
            word = re.match(r"[a-z]+", os.path.basename(i["base"]).lower())
            keys[i["base"].lower()] = (f, i["plugin"].lower(), word.group(0) if word else "")
    big = Counter(k for k in keys.values() if isinstance(k, tuple))
    return {b: (None if isinstance(k, tuple) and big[k] > BIG_FOLDER else k) for b, k in keys.items()}


def outfit_mates(chosen, items):
    """Not-yet-converted pieces of the same outfits as the chosen ones (_outfit_keys), so a conversion always
    covers the whole outfit: a HIMBO piece worn over the UBE body sinks in or floats."""
    keys = _outfit_keys(items)
    want = {keys.get(i["base"].lower()) for i in chosen} - {None}
    have = {i["base"].lower() for i in chosen}
    return [i for i in items if i["state"] == "pending" and i["base"].lower() not in have
            and keys.get(i["base"].lower()) in want]


def to_fix(items):
    """Everything the Tailor should fix on its own: pieces left out of converted outfits + outdated projects."""
    return left_out(items) + outdated(items)


def left_out(items):
    """Pieces not converted although another piece of the same outfit (_outfit_keys) is: worn together, the
    HIMBO one no longer fits the UBE body under it (it sinks in or floats). Returns the items."""
    keys = _outfit_keys(items)
    started = {keys.get(i["base"].lower()) for i in items if i["state"] in ("built", "done")} - {None}
    return [i for i in items if i["state"] == "pending" and keys.get(i["base"].lower()) in started]


def slot53_models(path):
    """Models (lower case) of an outfit plugin whose body piece must not carry UBE's extra slot 53: the plugin has
    its own slot-53 piece (pants, leggings) and its original armor addon with that model has no slot 53. Worn
    together, two pieces on slot 53 make the game hide one of them."""
    ms, recs = read_plugin(path, {b"ARMA"})
    bod = lambda d: next((struct.unpack_from("<I", x)[0] for t, x in subrecords(d) if t in (b"BOD2", b"BODT")), 0)
    own = [d for _s, fid, d, _fl in recs if fid >> 24 >= len(ms)]
    if not any(bod(d) & 1 << 23 and not bod(d) & 4 for d in own):
        return set()
    out = set()
    for d in own:
        if bod(d) & 4 and not bod(d) & 1 << 23:
            m3 = next((zstr(x) for t, x in subrecords(d) if t == b"MOD2"), "")
            if m3:
                out.add(m3.replace("/", "\\").lower())
    return out


def foreign_armas(aware=None):
    """UBE armor addons that OTHER UBE patches add to outfit mods (e.g. made with UBE's xEdit script, or a mod's own
    UBE patch): [dict(patch, path, ms, src, fid, data, flags)] - fid as numbered inside that patch, src = the outfit
    plugin whose armor the patch overrides. The Tailor never edits those patches: UBE Tailor.esp overrides their
    armor addons (merged_patch.foreign_overrides) once the converted mesh is built."""
    if aware is None:
        _cov, aware = covered_armos()
    ours = {f.lower() for f in merged_files()}
    loc = plugin_locations()
    names = {p.lower(): p for p in enabled_plugins()}
    out = []
    for low in sorted(aware - ours - {UBE_PLUGIN.lower()}):
        path = loc.get(low)
        if not path:
            continue
        try:
            ms, recs = read_plugin(path, {b"ARMO", b"ARMA"})
        except Exception:
            continue
        lms = [m.lower() for m in ms]
        if UBE_PLUGIN.lower() not in lms:
            continue
        ui, n = lms.index(UBE_PLUGIN.lower()), len(ms)
        armas = {fid: (d, fl) for sig, fid, d, fl in recs if sig == b"ARMA"}
        src_of = {}
        for sig, fid, d, _fl in recs:
            if sig != b"ARMO" or fid >> 24 >= n:
                continue                                  # only the armors of other plugins it overrides
            for t, x in subrecords(d):
                if t == b"MODL" and len(x) == 4:
                    a = struct.unpack("<I", x)[0]
                    if a in armas:
                        src_of.setdefault(a, ms[fid >> 24])
        mates = {}                                        # UBE addon -> the outfit's own addons of the same armor
        for sig, fid, d, _fl in recs:
            if sig == b"ARMO" and fid >> 24 < n:
                ml = [struct.unpack("<I", x)[0] for t, x in subrecords(d) if t == b"MODL" and len(x) == 4]
                for a in ml:
                    if a in armas:
                        mates.setdefault(a, []).extend(m for m in ml if m >> 24 < n and m not in armas)
        for a, src in src_of.items():
            d, fl = armas[a]
            d = _male_view(d, mates.get(a, []), ms, loc)
            _e, m3, _slots, rnam, races = arma_info(d)
            if not m3 or rnam is None or rnam >> 24 != ui or is_genital(d):
                continue                                  # not an armor addon for the UBE races, or genitals
            out.append(dict(patch=names.get(low, os.path.basename(path)), path=path, ms=ms, src=src, fid=a,
                            data=d, flags=fl))
    return out


_SRC_ARMAS = {}


def _src_armas(path):
    """{object id: data} of a plugin's own armor addons (cached by file time and size)."""
    st = os.stat(path)
    key = (os.path.normcase(path), st.st_mtime_ns, st.st_size)
    if key not in _SRC_ARMAS:
        ms, recs = read_plugin(path, {b"ARMA"})
        _SRC_ARMAS[key] = {fid & 0xFFFFFF: d for sig, fid, d, _fl in recs if fid >> 24 >= len(ms)}
    return _SRC_ARMAS[key]


def _male_view(d, mates, ms, loc):
    """A UBE armor addon as the male tool must see it. UBE Tailor (0.9.4+, and this package's female tool) gives UBE
    men the converted FEMALE model: its UBE copy's MOD2 / MO2S are copies of MOD3 / MO3S (meshes\\!UBE\\...). Read
    as it is, that looked like a male UBE mesh from another mod ("native") and the male armor was never converted.
    Here the copy gets back the male model (MOD2, MO2S) of the outfit's own addon it was made from - the one of the
    same armor (mates, numbered as in the patch) with the same female model - so it is converted like any other
    piece and the male patch then points it at meshes\\!UBEM. Any other addon is returned as it is."""
    subs = list(subrecords(d))
    get = lambda typ, ss: next((zstr(x) for t, x in ss if t == typ), "")
    m2, m3 = get(b"MOD2", subs), get(b"MOD3", subs)
    norm = lambda p: mesh_path(p).lower()
    if not m3 or norm(m2) != norm(m3) or not norm(m3).startswith("!ube\\"):
        return d
    want = norm(m3)[5:]
    for mfid in mates:
        src = ms[mfid >> 24] if mfid >> 24 < len(ms) else None
        if not src or src.lower() not in loc:
            continue
        try:
            od = _src_armas(loc[src.lower()]).get(mfid & 0xFFFFFF)
        except (OSError, ValueError, struct.error):
            continue
        if od is None:
            continue
        osubs = list(subrecords(od))
        if norm(get(b"MOD3", osubs)) != want:
            continue
        male = [(t, x) for t, x in osubs if t in (b"MOD2", b"MO2S")]
        if not male:
            return d                                      # the outfit has no male model of its own
        rest = [(t, x) for t, x in subs if t not in (b"MOD2", b"MO2T", b"MO2S")]
        at = next((k for k, (t, _x) in enumerate(rest) if t == b"MOD3"), len(rest))
        return b"".join(_sub(t, x) for t, x in rest[:at] + male + rest[at:])
    return d


BASE_GAME = {"skyrim.esm", "update.esm", "dawnguard.esm", "hearthfires.esm", "dragonborn.esm"}


def partly_covered(aware=None):
    """Outfit plugins another UBE patch covers only in part (e.g. BDOR Beate's own UBE patch has the body, skirt,
    hands and shoes but not the veil or wig): the merged patch takes their leftover pieces automatically, or UBE
    races wear nothing in those slots - an invisible veil, and a wig that hides the hair, so the head goes bald.
    The base game's masters and Creation Club files are left out (their armors are many and not one outfit)."""
    loc = plugin_locations()
    out = []
    for f in foreign_armas(aware):
        src = f["src"]
        low = src.lower()
        if low in BASE_GAME or low.startswith("cc") or low not in loc or src in out:
            continue
        out.append(src)
    return out


def _all_armas():
    """(source plugin label, armor addon data, plugin file or None, other UBE patch or None) of every outfit piece the
    Tailor knows: the UBE copies in the merged patch, the UBE armor addons of other UBE patches (as UBE Tailor.esp
    overrides them, if it does), and the armor addons of outfit mods no UBE patch covers yet (file = that mod)."""
    import merged_patch
    for label, data in merged_patch.scan_records():
        yield label, data, None, None
    cov, aware = covered_armos()
    over = merged_patch.override_records()
    for f in foreign_armas(aware):
        key = merged_patch.owner_key(f["ms"], f["patch"], f["fid"])
        yield os.path.splitext(f["src"])[0], over.get(key, f["data"]), None, f["patch"]
    for name, (path, todo) in find_new_plugins(covered=(cov, aware)).items():
        want = {a for _o, al in todo for a in al}
        ms, recs = read_plugin(path, {b"ARMA"})
        for _sig, fid, data, _fl in recs:
            if fid >> 24 >= len(ms) and fid & 0xFFFFFF in want:
                yield os.path.splitext(name)[0], data, name, None


_FORMAT = {}


def plugin_format(path):
    """'SE', 'LE' or 'LE-old' for an outfit plugin, from its header and its armor / armor addon records.
    LE = made for Skyrim LE and never re-saved for SE (header 0.94, or records with form version 40-43): it usually
    works, but such mods can have other LE problems. LE-old = records older than form version 40, whose texture data
    has an older layout (UBE Tailor copies them as they are, so they load; earlier versions crashed on them)."""
    try:
        st = os.stat(path)
    except OSError:
        return "SE"
    key = (os.path.normcase(path), st.st_size, st.st_mtime_ns)
    if key not in _FORMAT:
        with open(path, "rb") as f:
            h = f.read(34)
        hedr = struct.unpack_from("<f", h, 30)[0] if h[24:28] == b"HEDR" else 1.7
        ms, recs = read_plugin(path, {b"ARMO", b"ARMA"})
        # only the plugin's own records: an override (made in xEdit) keeps the form version of the record it
        # overrides, and the game's own files hold version 39 / 43 records too
        low = min((fl.form_version for _s, fid, _d, fl in recs if fl.form_version and fid >> 24 >= len(ms)),
                  default=44)
        official = re.match(r"(?i)(skyrim|update|dawnguard|hearthfires|dragonborn)\.esm$|cc\w+\.es[lm]$",
                            os.path.basename(path))
        _FORMAT[key] = "SE" if official else "LE-old" if low < 40 else "LE" if low < 44 or hedr < 1.695 else "SE"
    return _FORMAT[key]


FORMATS = {"SE": "", "LE": "LE plugin", "LE-old": "old LE plugin"}
LE_NOTE = ("made for Skyrim LE and never re-saved for SE. The tool converts them safely, but such mods can have "
           "other LE problems (crashes, broken meshes or textures). If you see trouble in game, look for the mod's SE "
           "version, or re-save its plugin in the SE Creation Kit.")


def _patch_armas():
    for label, data, _file, _foreign in _all_armas():
        yield label, data


_OSP_OUT = re.compile(r"<OutputPath>(.*?)</OutputPath>\s*<OutputFile[^>]*>(.*?)</OutputFile>", re.S)
_HANDMADE = {}


def handmade_outputs():
    """{mesh base (lower case, as in scan items): (mod, slider set)} of the UBE BodySlide projects other mods ship:
    a hand-made UBE conversion (made in Outfit Studio and shared online) or UBE's own armor conversions. They build
    meshes/!UBE/<the outfit's own path>, the same file a Tailor project would build, so the Tailor never converts
    those pieces and gives up its own project for them (drop_handmade). Our output mod is not looked at."""
    import html
    out = {}
    ours = os.path.normcase(os.path.abspath(os.path.join(mp.BS, "SliderSets"))) if mp.BS else None
    for d in env.bodyslide_dirs("SliderSets"):
        if ours and os.path.normcase(os.path.abspath(d)) == ours:
            continue
        mod = os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(d))))
        for f in os.listdir(d):
            if not f.lower().endswith(".osp"):
                continue
            path = os.path.join(d, f)
            try:
                st = os.stat(path)
                key = (os.path.normcase(path), st.st_mtime_ns, st.st_size)
                if key not in _HANDMADE:
                    with open(path, encoding="utf-8-sig", errors="replace") as fh:
                        txt = fh.read()
                    found = []
                    if "!ube" in txt.lower():
                        for blk in re.findall(r"<SliderSet\b.*?</SliderSet>", txt, re.S):
                            m = _OSP_OUT.search(blk)
                            nm = re.search(r'<SliderSet name="([^"]*)"', blk)
                            if not m:
                                continue
                            rel = html.unescape(m.group(1).strip()).replace("/", "\\")
                            sub = re.sub(r"(?i)^\\*(meshes\\+)?!ube\\+", "", rel)
                            if sub == rel:
                                continue                    # not a UBE output
                            set_name = html.unescape(nm.group(1)) if nm else f
                            if set_name.startswith("UBE Auto - "):
                                continue                    # a Tailor project (another copy of an output mod)
                            base = sub.rstrip("\\") + "\\" + html.unescape(m.group(2).strip())
                            found.append((base, set_name))
                    _HANDMADE[key] = found
                for base, set_name in _HANDMADE[key]:
                    out.setdefault(base.lower(), (mod, set_name))
                    out.setdefault(base.lower() + ".nif", (mod, set_name))
            except OSError:
                continue
    return out


def drop_handmade(log=print, dry=False):
    """The user installed a hand-made UBE version of outfits the Tailor converted (handmade_outputs): move the
    Tailor's own projects for those pieces to the backup folder, so BodySlide builds only the hand-made one (both
    write the same mesh). UBE Tailor.esp keeps pointing the outfit's armors at that mesh, so they wear the hand-made
    UBE version. Returns [(set name, mod)].
    Male tool: never. Its projects build meshes\\!UBEM\\..., a file no hand-made (female) UBE project writes, and
    a hand-made UBE project for the same path is usually the FEMALE model's conversion - the male one is still needed."""
    return []
    hm = handmade_outputs()
    if not hm:
        return []
    import html
    gone = []
    for f in sorted(os.listdir(os.path.join(mp.BS, "SliderSets"))):
        if not f.lower().endswith(".osp"):
            continue
        p = os.path.join(mp.BS, "SliderSets", f)
        try:
            with open(p, encoding="utf-8-sig", errors="replace") as fh:
                txt = fh.read()
        except OSError:
            continue
        m = _OSP_OUT.search(txt)
        nm = re.search(r'<SliderSet name="([^"]*)"', txt)
        fold = re.search(r"<DataFolder>(.*?)</DataFolder>", txt)
        if not (m and nm and fold):
            continue
        sub = re.sub(r"(?i)^\\*(meshes\\+)?!ube\\+", "", html.unescape(m.group(1).strip()).replace("/", "\\"))
        base = (sub.rstrip("\\") + "\\" + html.unescape(m.group(2).strip())).lower()
        if base not in hm:
            continue
        set_name = html.unescape(nm.group(1))
        gone.append((set_name, hm[base][0]))
        if dry:
            continue
        dest = os.path.join(env.backup_dir(), "replaced by hand-made UBE")
        os.makedirs(os.path.join(dest, "SliderSets"), exist_ok=True)
        shutil.move(p, os.path.join(dest, "SliderSets", f))
        sd = os.path.join(mp.BS, "ShapeData", html.unescape(fold.group(1)))
        if os.path.isdir(sd):
            os.makedirs(os.path.join(dest, "ShapeData"), exist_ok=True)
            target = os.path.join(dest, "ShapeData", os.path.basename(sd))
            if os.path.exists(target):
                shutil.rmtree(target)
            shutil.move(sd, target)
    if gone and not dry:
        db = load_db()
        for set_name, _mod in gone:
            db.pop(set_name, None)
        save_db(db)
        mp.write_group([], drop={n for n, _m in gone})
        mods = sorted({m for _n, m in gone})
        log(f"Hand-made UBE version found for {len(gone)} piece(s) you converted ({', '.join(mods[:3])}"
            f"{' ...' if len(mods) > 3 else ''}): the Tailor's own projects moved to the backup folder, BodySlide "
            f"builds the hand-made ones. Run Batch Build in BodySlide.")
    return gone


def scan():
    """Every outfit mesh UBE races should wear -> list of items (one per mesh base), with its state.
    item["file"] = the outfit plugin when it is not in the merged patch yet (repoint() adds it once converted);
    item["foreign"] = the other UBE patch whose armor addon UBE races use for it."""
    items = {}
    heads = set()
    for plugin, data, pfile, foreign in _all_armas():
        edid, m3, slots, _r, _a = arma_info(data)
        if not m3:          # head slots are judged by the mesh when converting: a veil or a hood that drapes onto
            continue        # the shoulders needs a UBE version, a helmet or hair that stays on the head is skipped
        path = m3.replace("/", "\\")
        low = path.lower()
        ube = low.startswith(env.PREFIX_KEY)            # our converted male mesh
        other = low.startswith("!ube\\")              # a male UBE mesh another mod ships
        if ube:
            path = path[len(env.PREFIX_KEY):]
        elif other:
            path = path[5:]
        mo = re.match(r"(.*)_[01]\.nif$", path, re.I)
        # single-weight mesh (no _0/_1, e.g. many male-only armors): converted like a weighted one - BodySlide builds
        # it as _0/_1 under !UBEM and the patch points the armor addon at <path>_1.nif
        base = mo.group(1) if mo else re.sub(r"\.nif$", "", path, flags=re.I)
        it = items.get(base.lower())
        if it is None:
            it = items[base.lower()] = {"base": base, "plugin": plugin, "edids": [], "slots": set(),
                                        "weighted": bool(mo), "ube_all": True, "ube_any": False, "file": pfile,
                                        "foreign": foreign, "native": False}
        it["edids"].append(edid)
        it["slots"] |= slots
        it["ube_all"] &= ube
        it["ube_any"] |= ube
        it["native"] |= other
    out = []
    db = load_db()
    _RES.clear()                          # mods may have changed since the last scan
    try:
        own_himbo = himbo_sources()
    except Exception:
        own_himbo = {}
    loc, fmt = plugin_locations(), {}

    def format_of(label, pfile):
        """'SE' / 'LE' / 'LE-old' of the outfit plugin an item comes from (plugin_format)."""
        if label not in fmt:
            name = pfile or next((label + e for e in (".esp", ".esm", ".esl") if (label + e).lower() in loc), "")
            fmt[label] = plugin_format(loc[name.lower()]) if name.lower() in loc else "SE"
        return fmt[label]
    for it in items.values():
        it["format"] = format_of(it["plugin"], it["file"])
        it["set"] = set_name_of(it["base"])
        proj = os.path.exists(osp_of(it["base"]))
        if proj:
            it["state"] = "done" if it["ube_all"] else "built"
        elif it["ube_any"] or it["native"] or db.get(it["set"], {}).get("native"):
            it["state"] = "native"       # a male UBE mesh from another mod (installed by the user): never touched
        elif db.get(it["set"], {}).get("head") and db[it["set"]].get("method", 0) >= mp.METHOD:
            it["state"] = "head"         # converting found it sits above the neck only
        elif db.get(it["set"], {}).get("oldrim"):
            it["state"] = "oldrim"       # the mod ships a Skyrim LE mesh
        elif db.get(it["set"], {}).get("missing") and not mesh_exists(it["base"]):
            it["state"] = "missing"      # the mod points at a mesh it never shipped (checked again each scan)
        else:
            it["state"] = "pending"
        it["outdated"] = it["state"] in ("built", "done") and is_outdated(db.get(it["set"], {}))
        if it["base"].lower() in own_himbo:
            it["himbo"] = "mod"
        elif os.path.exists(mp.osp_path(it["base"], mp.HIMBO)):
            it["himbo"] = "made"
        else:
            it["himbo"] = ""
        it["via"] = db.get(it["set"], {}).get("via", "")
        it["slots"] = sorted(it["slots"])
        it["kind"] = kind_of(it["base"], it["slots"], it["plugin"])
        out.append(it)
    out.sort(key=lambda i: (i["plugin"].lower(), i["base"].lower()))
    # UBE races have no armor race, so they only wear armor addons that name them: a mod with nothing but head
    # pieces (earrings, circlets, hats, or chokers the conversion found above the neck) never got into the patch
    # and UBE characters saw none of it. Such mods join the patch as they are (nothing to convert). A mod with a
    # piece still to convert joins once it is converted (else UBE characters would wear its 3BA shape), and one
    # with an old LE mesh not at all (that mesh can crash the game).
    left = {}
    for i in out:
        if i.get("file"):
            left.setdefault(i["file"], set()).add(i["state"])
    HEAD_ONLY.clear()
    HEAD_ONLY.update(p for p in heads | set(left)
                     if left.get(p, set()) <= {"head", "missing"} and (p in heads or "head" in left[p]))
    return out


# ---------------------------------------------------------------- new outfits: plugins the patches do not cover
def covered_armos(exclude=()):
    """(armors some UBE-aware plugin already overrides, plugins that are UBE-aware themselves).
    UBE-aware = has UBE_AllRace.esp as master: our patches, and the UBE patches of outfits the user installed.
    exclude = lower-case plugin names to ignore (the merged patch while it is being rebuilt)."""
    cov, aware = set(), set()
    loc = plugin_locations()
    paths = {f.lower(): os.path.join(mp.MOD, f) for f in merged_files()}
    for name in enabled_plugins():
        if name.lower() in loc:
            paths.setdefault(name.lower(), loc[name.lower()])
    for low in exclude:
        paths.pop(low, None)
    for low, path in paths.items():
        try:
            ms, recs = read_plugin(path, {b"ARMO"})
        except Exception:
            continue
        if UBE_PLUGIN.lower() not in (m.lower() for m in ms):
            continue
        aware.add(low)
        for _sig, fid, _data, _fl in recs:
            if fid >> 24 < len(ms):
                cov.add((ms[fid >> 24].lower(), fid & 0xFFFFFF))
    return cov, aware


# Genital and pubic-hair addons (The New Gentleman, Schlongs of Skyrim and their addons) are not clothing. Converted
# like an outfit, their addon left slot 52 (no fabric over the vulva) and TNG / SOS never showed them again: no man
# had genitals, his own or any NPC's, and women lost their pubic hair. They are never touched.
GENITAL_RX = re.compile(r"(?i)(^|\\)(tng|sos|sos_addon)\\|genital|schlong|pubic")


def is_genital(arma_data):
    """True for an armor addon whose male or female model is a genital / pubic-hair mesh (GENITAL_RX)."""
    return any(GENITAL_RX.search(zstr(x).replace("/", "\\")) for t, x in subrecords(arma_data) if t in (b"MOD2", b"MOD3"))


def patchable(path, name, cov):
    """[(armo object id, [arma object ids])] of this plugin's own playable armors that no UBE patch covers.
    Genital addons (is_genital) are left out."""
    ms, recs = read_plugin(path, {b"ARMO", b"ARMA"})
    n = len(ms)
    armas = {fid & 0xFFFFFF: data for sig, fid, data, _fl in recs if sig == b"ARMA" and fid >> 24 >= n}
    out = []
    for sig, fid, data, fl in recs:
        if sig != b"ARMO" or fid >> 24 < n or fl & 0x4 or (name.lower(), fid & 0xFFFFFF) in cov:
            continue
        ok = []
        for t, x in subrecords(data):
            if t != b"MODL" or len(x) != 4:
                continue
            a = struct.unpack("<I", x)[0]
            d = armas.get(a & 0xFFFFFF) if a >> 24 >= n else None
            if d is None or is_genital(d):
                continue
            _edid, m3, _slots, rnam, races = arma_info(d)
            if m3 and (rnam == NORD or NORD in races):
                ok.append(a & 0xFFFFFF)
        if ok:
            out.append((fid & 0xFFFFFF, ok))
    return out


def find_new_plugins(log=None, covered=None):
    """{plugin file name: (path, todo)} for enabled plugins with armors usable by UBE but no UBE patch yet.
    covered = covered_armos() when the caller has it already."""
    cov, aware = covered or covered_armos()
    loc = plugin_locations()
    import merged_patch
    have = {os.path.splitext(p)[0].lower() for p in merged_patch.load_state()["plugins"]}
    cache_path = os.path.join(env.WORK, "tailor_plugins.json")
    try:
        with open(cache_path, encoding="utf-8") as f:
            cache = json.load(f)
    except (OSError, ValueError):
        cache = {}
    found = {}
    for name in enabled_plugins():
        low = name.lower()
        if low in aware or low == UBE_PLUGIN.lower() or os.path.splitext(low)[0] in have:
            continue
        path = loc.get(low)
        if not path:
            continue
        st = os.stat(path)
        key = [st.st_mtime, st.st_size]
        c = cache.get(path)
        if c and c[0] == key and not c[1]:
            continue                      # known to hold no own wearable armors (whatever covers what)
        try:
            todo_all = patchable(path, name, set())
        except Exception as e:            # unreadable plugin: report, keep going
            if log:
                log(f"   could not read {name}: {e!r}")
            continue
        # the cache only says whether the plugin has armors at all: what other patches cover changes on its own
        cache[path] = [key, bool(todo_all)]
        todo = [(o, al) for o, al in todo_all if (low, o) not in cov]
        if todo:
            found[name] = (path, todo)
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(cache, f)
    return found


def ube_races():
    """(target race object id, [additional race object ids]) in UBE_AllRace.esp: 00UBE_BretonRace as the armor
    addon's race, the other playable UBE races (and their vampire versions) as additional races."""
    path = plugin_locations().get(UBE_PLUGIN.lower())
    if not path:
        raise RuntimeError(f"{UBE_PLUGIN} was not found. Install UBE 2.0 and enable its plugin.")
    ms, recs = read_plugin(path, {b"RACE"})
    found = {}
    for _sig, fid, data, _fl in recs:
        if fid >> 24 < len(ms):
            continue
        edid = next((zstr(x) for t, x in subrecords(data) if t == b"EDID"), "")
        if UBE_RACE_RX.match(edid):
            found[edid.lower()] = fid & 0xFFFFFF
    target = found.get("00ube_bretonrace")
    if target is None:
        raise RuntimeError(f"{UBE_PLUGIN} has no 00UBE_BretonRace - is it the UBE 2.0 race plugin?")
    return target, sorted(v for v in found.values() if v != target)


def _sub(t, x):
    if len(x) > 0xFFFF:
        return b"XXXX" + struct.pack("<HI", 4, len(x)) + t + struct.pack("<H", 0) + x
    return t + struct.pack("<H", len(x)) + x


def _rec(sig, fid, flags, data):
    """A record copied from a plugin keeps the form version of its source (plugin_lib.RecFlags): old plugins (form
    version < 40, never re-saved for SE) store some fields in an older layout, and stamping 44 on them crashes the game
    at load (the texture hashes in MO2T..MO5T are read as a count). New data without a source gets 44."""
    ver = getattr(flags, "form_version", 44)
    return struct.pack("<4sIIIIHH", sig, len(data), flags & ~0x40000, fid, 0, ver, 0) + data


def _grup(label, body):
    return struct.pack("<4sI4sIII", b"GRUP", 24 + len(body), label, 0, 0, 0) + body


def backup_dir():
    return env.backup_dir()


def inside_mo2():
    return env.inside_mo2()


def repoint(dry=False, items=None):
    """Rebuild the merged patch: add the outfit mods that now have converted pieces, and point every UBE copy at
    its UBE mesh once BodySlide has built it (and back at the original while it is not built). Returns log text;
    its last line is the summary."""
    import merged_patch
    if items is None:
        items = scan()
    add = sorted({i["file"] for i in items if i.get("file") and i["state"] == "built"} | HEAD_ONLY, key=str.lower)
    add_f = sorted({i["foreign"] for i in items if i.get("foreign") and i["state"] == "built"}, key=str.lower)
    st = merged_patch.load_state()
    lines = [f"outfit mod(s) with converted pieces to add to the patch: {len(add)}"] if add else []
    if add_f:
        lines.append(f"other UBE patch(es) with converted pieces to override: {len(add_f)}")
    if dry:
        lines.append(f"(dry run) {len(st['plugins']) + len(add)} outfit mod(s) and "
                     f"{len(st['foreign']) + len(add_f)} other UBE patch(es) would be in the patch")
        return "\n".join(lines)
    if not (add or add_f or st["plugins"] or st["foreign"]):
        lines.append("Nothing to patch yet: convert some outfits first.")
        return "\n".join(lines)
    res = merged_patch.build(add=add, add_foreign=add_f, log=lines.append)
    placed = merged_patch.place_in_load_order([r[0] for r in res])
    summary = "patch rebuilt: " + ", ".join(f"{f} ({n} mods, {a} armor addons)" for f, n, _o, a, _m in res)
    ms = merged_patch.mo2_status()
    if not placed and (not ms["mod"] or ms["unticked"]):     # only when MO2 really still needs something ticked
        summary += (" - MO2 is open: close it and press Scan again, or press F5 in MO2, enable the mod '"
                    + os.path.basename(env.OUT_MOD) + "' and tick " + ", ".join(r[0] for r in res)
                    + " at the bottom of the load order")
    lines.append(summary)
    return "\n".join(lines)


# ---------------------------------------------------------------- convert (parallel)
_G = {}


def _init(preset, stage1=False):
    _G["pv"] = mp.preset_values(preset)
    _G["refs"] = mp.load_refs()
    _G["ref"] = ube_field.load_cache(_G["pv"], dst=_G["refs"])
    _G["resolver"] = Resolver()
    if stage1:
        _init_stage1("himbo")


def _init_stage1(family, log=None):
    """Stage 1 references of a body family (the main process builds the caches first, workers only load them)."""
    import body_refs
    import stage_field
    key = "s1_" + family
    if key not in _G:
        tgt = body_refs.target_parts(family)
        _G[key] = (stage_field.load_sources(family, tgt=tgt, log=log or (lambda *_a: None)), tgt,
                   stage1_values(family))
    return _G[key]


def stage1_values(family):
    """Preset values the first stage anti-clips at: the body's zero shape, or the preset set in the settings."""
    name = env.stage1_preset(family)
    if not name:
        return {}
    try:
        return preset_values(name)
    except KeyError:
        return {}


def stage1(base, src, slots, family, lines, resolver):
    """Stage 1 of one armor: a HIMBO (CBBE) project for armor made for another body. Returns (set name or None,
    source label, the project's zero-slider nif = the armor on the target body). None set name: the mesh already
    carries the target body, so the original mesh is used as it is."""
    sources, tgt, pv = _init_stage1(family)
    target = mp.TARGETS[family]
    sub = []
    try:
        name = mp.make_project(base, src, sources, tgt, resolver, log=sub.append, slots=slots, pv=pv, target=target)
    except mp.NativeTarget:
        lines.append(f"   stage 1: already on the {family.upper()} body - used as it is")
        return None, mp.stage_label(family), src
    lines += ["   stage 1: " + l for l in sub if not l.startswith("SOURCE: ")]
    label = next((l[8:] for l in sub if l.startswith("SOURCE: ")), "")
    return name, label, mp.shape_nif(base, target)


def _log_failure(base, lines):
    """Full traceback of a failed conversion in work\\failures.log (the window's log line is cut short)."""
    import traceback
    try:
        with open(os.path.join(env.WORK, "failures.log"), "a", encoding="utf-8") as f:
            f.write(f"==== {time.strftime('%Y-%m-%d %H:%M:%S')}  {base}\n")
            f.write("\n".join(lines[-20:]) + "\n" + traceback.format_exc() + "\n")
    except OSError:
        pass


def _convert_one(job):
    base, src, slots, need_s1, shared = job
    lines = []
    try:
        s1, via = None, ""
        if need_s1:
            s1, via, src = stage1(base, src, slots, "himbo", lines, _G["resolver"])
        name = mp.make_project(base, src, _G["ref"], _G["refs"], _G["resolver"], log=lines.append, slots=slots,
                               pv=_G["pv"])
        if need_s1:
            lines.append(f"STAGE1: {s1 or ''}|{via}|{'shared' if shared else ''}")
        return base, name, lines, None
    except mp.HeadPiece as e:
        return base, None, lines, "HEAD: " + str(e)
    except mp.OldrimMesh as e:
        return base, None, lines, "OLDRIM: " + str(e)
    except mp.NativeUbe as e:
        return base, None, lines, "NATIVE: " + str(e)
    except Exception as e:
        _log_failure(base, lines)
        return base, None, lines, repr(e)


def _projects_map():
    """{output mesh base lower: [source nif, is HIMBO]} of the BodySlide projects of enabled mods (UBE outputs and
    ours excluded). Cached per mod list."""
    ml = os.path.join(env.PROFILE, "modlist.txt")
    st = os.stat(ml)
    key = [st.st_mtime, st.st_size]
    cache = os.path.join(env.WORK, "tailor_projects.json")
    try:
        with open(cache, encoding="utf-8") as f:
            c = json.load(f)
        if c.get("key") == key and c.get("v") == 3:
            return c["map"]
    except (OSError, ValueError, KeyError):
        pass
    out = {}
    ours = os.path.normcase(os.path.join(mp.BS, "SliderSets"))
    for d in env.bodyslide_dirs("SliderSets"):     # highest priority first
        if os.path.normcase(d) == ours:
            continue
        for fn in os.listdir(d):
            if not fn.lower().endswith(".osp"):
                continue
            try:
                root = ET.parse(os.path.join(d, fn)).getroot()
            except (ET.ParseError, OSError):
                continue
            for ss in root.iter("SliderSet"):
                folder, srcf, op, of = (ss.findtext(k) for k in ("DataFolder", "SourceFile", "OutputPath", "OutputFile"))
                if not (folder and srcf and op and of):
                    continue
                op = op.strip().replace("/", "\\").strip("\\")
                op = op[7:] if op.lower().startswith("meshes\\") else ("" if op.lower() == "meshes" else op)
                if op.lower().startswith("!ube"):
                    continue                       # already a UBE project (UBE's own, UBE Tailor's or ours)
                src = os.path.join(os.path.dirname(d), "ShapeData", folder, srcf)
                if os.path.isfile(src):
                    k = (op + "\\" + of.strip()).strip("\\").lower()
                    if k not in out:
                        xml = ET.tostring(ss, encoding="unicode").lower()
                        out[k] = [src, "himbo" in xml, bool(re.search(r"cbbe|3ba", xml))]
    with open(cache, "w", encoding="utf-8") as f:
        json.dump({"key": key, "v": 3, "map": out}, f)
    return out


def project_sources():
    """{output mesh base, lower-case: source nif} of the BodySlide projects in enabled mods."""
    return {k: v[0] for k, v in _projects_map().items()}


def himbo_sources():
    """{output mesh base, lower-case: source nif} of the HIMBO BodySlide projects: their source nif is the armor at
    HIMBO's ZERO sliders - the shape the HIMBO -> UBE reference is made for. The built mesh in the game is at the
    user's HIMBO preset instead, so these come first."""
    return {k: v[0] for k, v in _projects_map().items() if v[1]}


SRC_SIG = os.path.join(env.WORK, "tailor_sources.json") if env.WORK else None
SOURCE_SIGS = {}                         # base -> signature of the source used by the last prepare_sources()
HAS_HIMBO = {}                           # base -> True when another mod ships the armor's HIMBO BodySlide project


def source_sig(resolver, base):
    """(kind, path, meshes-relative name, signature) of the mesh the game uses for an outfit: _1.nif, or _0.nif
    when the mod ships only that one. signature = [file, modified time, size] (the BSA's for a packed mesh), so a
    mod update shows as a changed signature. kind None when the game has neither."""
    for w in mesh_files(base):
        rel = base + w
        kind, src = resolver.resolve(rel)
        if kind:
            st = os.stat(src)
            return kind, src, rel, [os.path.normcase(src), int(st.st_mtime), st.st_size]
    return None, None, None, None


def generated_dirs():
    """Folders that hold meshes this tool (through BodySlide) made, never an armor's original: MO2's overwrite, the
    tool's output mod and BodySlide's output folder (Config.xml OutputDataPath, e.g. a 'BodySlide Output' mod).
    Stage 1 builds the HIMBO / CBBE version to the armor's OWN mesh path, so the game's winning mesh after a Batch
    Build lives in one of these - reading it as the 'original' would convert an already converted mesh."""
    if "gen" in _GEN:
        return _GEN["gen"]
    out = [d for d in (env.OVERWRITE, env.OUT_MOD) if d]
    for d in env.loose_dirs():
        cfg = os.path.join(d, "CalienteTools", "BodySlide", "Config.xml")
        if not os.path.isfile(cfg):
            continue
        try:
            p = (ET.parse(cfg).getroot().findtext(".//OutputDataPath") or "").strip()
        except (ET.ParseError, OSError):
            p = ""
        if p:
            out.append(p)
    _GEN["gen"] = [os.path.normcase(os.path.normpath(p)) for p in out]
    return _GEN["gen"]


_GEN = {}


def _generated(path):
    p = os.path.normcase(os.path.normpath(path))
    return any(p == g or p.startswith(g + os.sep) for g in generated_dirs())


def original_sig(resolver, base):
    """Like source_sig, but the armor's ORIGINAL mesh: loose copies in generated_dirs() are passed over (the mesh a
    mod ships, or the game's BSA). (kind, path, rel, signature) or Nones."""
    for w in mesh_files(base):
        rel = base + w
        for d in resolver.dirs:
            p = os.path.join(d, "meshes", rel)
            if os.path.isfile(p) and not _generated(p):
                st = os.stat(p)
                return "loose", p, rel, [os.path.normcase(p), int(st.st_mtime), st.st_size]
        hit = resolver.bsa_index().get("meshes\\" + rel.lower().replace("/", "\\"))
        if hit:
            st = os.stat(hit[1])
            return "bsa", hit[1], rel, [os.path.normcase(hit[1]), int(st.st_mtime), st.st_size]
    return None, None, None, None


def _copy_weight0(resolver, base, src1, read_from_bsa, overwrite=True, hint=None):
    """Copy the game's ORIGINAL _0 mesh of an outfit next to its _1 source copy (src1 ends in _1.nif).
    hint = (kind, path) of the original _1 when it was first read: its _0 sibling (same mod folder or same BSA) is
    tried first. After a Batch Build the winning _0 is the one BodySlide built (stage 1 builds to the armor's own
    path), so the other copies are tried only outside the MO2 overwrite folder and the output mod, and a copy is
    kept only when its shapes match the _1 original."""
    dst0 = src1[:-6] + "_0.nif"
    if os.path.isfile(dst0) and not overwrite:
        return
    try:
        want = {s.name for s in NifFile(src1).shapes}
    except Exception:
        return
    rel = base + "_0.nif"
    cands = []
    if hint and hint[0] == "loose" and re.search(r"_1\.nif$", hint[1] or "", re.I):
        cands.append(("loose", hint[1][:-6] + "_0.nif"))
    elif hint and hint[0] == "bsa":
        cands.append(("bsa", hint[1]))
    for d in resolver.dirs:
        p = os.path.join(d, "meshes", rel)
        if os.path.isfile(p) and not _generated(p):
            cands.append(("loose", p))
    kind, path = resolver.resolve(rel)
    if kind == "bsa":
        cands.append((kind, path))
    tmp = dst0 + ".tmp"
    for kind, path in cands:
        try:
            if kind == "loose":
                if not os.path.isfile(path) or _generated(path):
                    continue
                shutil.copy2(path, tmp)
            else:
                data = read_from_bsa(path, "meshes\\" + rel)
                if not data:
                    continue
                with open(tmp, "wb") as f:
                    f.write(data)
            if {s.name for s in NifFile(tmp).shapes} == want:
                os.replace(tmp, dst0)
                return
        except Exception:
            continue
    if os.path.exists(tmp):
        os.remove(tmp)


def prepare_sources(bases, log=None, family="himbo", prog=None, stop=None):
    """{base: source nif or None}. Each outfit's winning mesh is copied into work\\src, and copied again when the
    mod changed it (the copy is checked against the source's signature). Packed meshes are read straight out of
    their BSA. Armor with a HIMBO BodySlide project uses that project's zero-slider source nif first; armor that
    was never built uses any BodySlide project's source nif."""
    from resolve_mesh import read_from_bsa
    resolver = Resolver()
    try:
        with open(SRC_SIG, encoding="utf-8") as f:
            sigs = json.load(f)
    except (OSError, ValueError):
        sigs = {}
    srcs = {}
    himbo = himbo_sources() if family == "himbo" else {}
    for k, base in enumerate(bases):
        if prog and k % 10 == 0:
            prog(k, len(bases))
        if stop and stop():
            return None                    # stopped: nothing is converted
        hp = himbo.get(base.lower())
        HAS_HIMBO[base] = bool(hp)
        if hp:                              # the armor's own HIMBO project, at zero sliders: the best source
            st = os.stat(hp)
            srcs[base] = hp
            SOURCE_SIGS[base] = [os.path.normcase(hp), int(st.st_mtime), st.st_size]
            continue
        # the armor's ORIGINAL mesh - never one BodySlide built over it (stage 1 builds to the armor's own path)
        kind, src, rel, sig = original_sig(resolver, base)
        orig = os.path.join(env.WORK, "orig_f" if family == "cbbe" else "orig", "meshes", rel or "")
        srcs[base] = None
        if not kind:
            # the mod no longer ships it: a copy kept by an earlier version is all there is
            for w in ("_1.nif", "_0.nif", ".nif"):
                o = os.path.join(env.WORK, "orig_f" if family == "cbbe" else "orig", "meshes", base + w)
                if os.path.isfile(o) and o.lower().endswith(w):
                    st = os.stat(o)
                    srcs[base] = o
                    SOURCE_SIGS[base] = [os.path.normcase(o), int(st.st_mtime), st.st_size]
                    break
            continue
        dst = os.path.join(mp.WORK, "meshes", rel)
        if not (os.path.isfile(dst) and sigs.get(rel.lower()) == sig):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if kind == "loose":
                shutil.copy2(src, dst)
            else:
                data = read_from_bsa(src, "meshes\\" + rel)
                if data is None:
                    if log:
                        log(f"could not read {rel} from {os.path.basename(src)}")
                    continue
                with open(dst, "wb") as f:
                    f.write(data)
            sigs[rel.lower()] = sig
        srcs[base] = dst
        SOURCE_SIGS[base] = sig
        try:                                  # keep a copy of the original (used if the mod later removes it)
            os.makedirs(os.path.dirname(orig), exist_ok=True)
            if not (os.path.isfile(orig) and os.path.getsize(orig) == os.path.getsize(dst)
                    and int(os.path.getmtime(orig)) == int(os.path.getmtime(dst))):
                shutil.copy2(dst, orig)
        except OSError:
            pass
        # stage 1 converts from the _0 mesh (HIMBO refit guide): the original _0 goes next to the _1 copy
        if rel.lower().endswith("_1.nif"):
            _copy_weight0(resolver, base, dst, read_from_bsa, overwrite=True, hint=(kind, src))
    with open(SRC_SIG, "w", encoding="utf-8") as f:
        json.dump(sigs, f)
    missing = [b for b in bases if not srcs[b]]
    if missing:
        if log:
            log(f"{len(missing)} piece(s) were never built: looking for their BodySlide projects")
        proj = project_sources()
        for b in missing:
            srcs[b] = proj.get(b.lower())
            if srcs[b]:
                st = os.stat(srcs[b])
                SOURCE_SIGS[b] = [os.path.normcase(srcs[b]), int(st.st_mtime), st.st_size]
    return srcs


def _results(pool, fn, jobs, stop):
    """Results of fn over the jobs as they finish (any order), from a _pool. Stops (and ends the worker processes)
    when stop() turns true."""
    return pool.run(fn, jobs, stop)


def worker_count(workers):
    """The number of workers asked for now: an int, or a function that returns it (the Workers box, read live)."""
    try:
        n = int(workers() if callable(workers) else workers)
    except Exception:
        n = 1
    return max(1, min(n, 32))


class _LivePool:
    """Worker processes for one run, one multiprocessing pool of one process each, so their number can follow the
    Workers box while the run goes on: more workers start at once when it is raised; when it is lowered, workers
    finish the piece they are on and close (their memory comes back). A worker only starts when there is a job for
    it, so a short run never starts more processes than it has jobs."""

    def __init__(self, workers, init, maxtasks=None, initargs=()):
        self.workers, self.init, self.maxtasks, self.initargs = workers, init, maxtasks, tuple(initargs)
        self.ctx = multiprocessing.get_context("spawn")
        self.idle, self.busy = [], {}            # busy: pool -> AsyncResult

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close(terminate=exc[0] is not None)
        return False

    def _new(self):
        return self.ctx.Pool(1, initializer=self.init, initargs=self.initargs, maxtasksperchild=self.maxtasks)

    def close(self, terminate=False):
        for p in self.idle + list(self.busy):
            try:
                if terminate:
                    p.terminate()
                else:
                    p.close()
                p.join()
            except Exception:
                pass
        self.idle, self.busy = [], {}

    def run(self, fn, jobs, stop):
        todo = list(jobs)
        todo.reverse()                           # pop() from the end = jobs in their order
        while todo or self.busy:
            if stop and stop():
                self.close(terminate=True)
                return
            want = min(worker_count(self.workers), len(todo) + len(self.busy))
            while len(self.idle) + len(self.busy) > want and self.idle:    # fewer asked for: close idle workers
                p = self.idle.pop()
                p.close()
                p.join()
            while todo and len(self.busy) < want:
                p = self.idle.pop() if self.idle else self._new()
                self.busy[p] = p.apply_async(fn, (todo.pop(),))
            done = [p for p, r in self.busy.items() if r.ready()]
            if not done:
                if self.busy:
                    next(iter(self.busy.values())).wait(0.25)
                continue
            for p in done:
                r = self.busy.pop(p)
                self.idle.append(p)
                yield r.get()


def _pool(workers, init, maxtasks=None, initargs=()):
    """Worker processes for a run; workers is a number or a function read while the run goes on (_LivePool).
    initargs go to init in every worker (the preset, whether stage 1 is needed)."""
    for v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[v] = "2"               # workers run side by side; keep each one's math library small
    return _LivePool(workers, init, maxtasks, initargs)


def _crashed(err):
    """An error from inside the mesh library (PyNifly's DLL), not from the mesh: the same piece usually converts
    fine in a fresh process."""
    return bool(err) and (err.startswith("OSError(") or "access violation" in err.lower())


def _keep(db, base, name, err, lines, made, failed, made_s1=None, preset=None):
    """Record one conversion result in the database and the made / failed lists (made_s1: the stage-1 HIMBO
    projects made on the way, to put in their BodySlide group)."""
    if err and err.startswith("HEAD: "):
        # listed as a head piece from now on (until a newer method, which judges the mesh again)
        db[set_name_of(base)] = {"base": base, "head": True, "method": mp.METHOD}
    elif err and err.startswith("OLDRIM: "):
        db[set_name_of(base)] = {"base": base, "oldrim": True}   # listed as "old format" from now on
    elif err and err.startswith("NATIVE: "):
        db[set_name_of(base)] = {"base": base, "native": True}   # already UBE: listed as native
    elif err:
        failed.append((base, err))
    else:
        made.append(name)
        line = next((l for l in lines if l.startswith("== ")), "")
        db[name] = {"base": base, "log": line, "method": mp.METHOD, "preset": preset,
                    "src": SOURCE_SIGS.get(base)}      # to notice when the mod updates the mesh
        s1 = next((l[8:] for l in lines if l.startswith("STAGE1: ")), None)
        if s1 is not None:
            s1name, via, shared = s1.split("|")
            db[name]["via"] = via
            if s1name:
                db[s1name] = {"base": base, "stage": 1, "via": via, "method": mp.METHOD,
                              "shared": bool(shared), "src": SOURCE_SIGS.get(base)}
                if not shared and made_s1 is not None:
                    made_s1.append(s1name)


def convert(bases, workers=6, on=None, stop=None, preset=None, prep=None):
    """Make UBE male projects for the mesh bases, fitted to and anti-clipped at the UBE male `preset` (default:
    the saved one). on(i, total, base, set name or None, error or None, log lines); prep(i, total) while the source
    meshes are copied first."""
    preset = env.preset() if preset is None else preset
    pv = mp.preset_values(preset)        # raises NoPreset at once: there is no male body without a preset
    notes = mp.check_preset(mp.load_refs(), pv)   # raises PresetProblem before anything is written
    db = load_db()
    total = len(bases)
    for n in notes:
        if on:
            on(0, total, n, None, None, [])
    srcs = prepare_sources(bases, log=(lambda s: on(0, total, s, None, None, [])) if on else None, prog=prep,
                           stop=stop)
    if srcs is None:
        return [], []
    # biped slots per piece (from the patches): a stocking that does not take the feet slot gets flat feet
    slot_map, female = {}, set()
    for _plugin, data in _patch_armas():
        _e, m3, slots, _r, _a = arma_info(data)
        if m3:
            mo = re.match(r"(?:!ubem?\\)?(.*?)(?:_[01])?\.nif$", m3.replace("/", "\\"), re.I)
            if mo:
                slot_map.setdefault(mo.group(1).lower(), set()).update(slots)
        fm = female_model(data)
        if fm:
            female.add(fm)
    made, failed, i = [], [], 0
    jobs = []
    for b in bases:
        if srcs.get(b):
            # no HIMBO project of its own: the armor is made for vanilla / SOS / SAM -> HIMBO first (stage 1). A mesh
            # the female model uses too gets the project, but it is not built (it would replace the female mesh)
            jobs.append((b, srcs[b], slot_map.get(b.lower()), not HAS_HIMBO.get(b), b.lower() in female))
        else:                               # fail at once instead of letting a worker search for it
            i += 1
            msg = ("MISSING: the mod does not ship this mesh (no _1/_0 nif loose, in a BSA or as a BodySlide "
                   "project) - it is invisible in game too")
            db[set_name_of(b)] = {"base": b, "missing": True}
            if on:
                on(i, total, b, None, msg, [])
    need_s1 = any(j[3] for j in jobs)
    made_s1 = []
    if need_s1:
        try:
            srcs1, _t, _pv = _init_stage1("himbo", log=(lambda s: on(0, total, s, None, None, [])) if on else None)
            if on:
                on(0, total, "Stage 1 (-> HIMBO) source bodies: " + ", ".join(lb for lb, _d in srcs1), None, None, [])
        except Exception as e:
            raise mp.NoPreset(f"armor without a HIMBO BodySlide project needs HIMBO's body first: {e}") from None
    if jobs:
        ube_field.load_cache(pv)          # build the reference cache once here, not in every worker at the same time
        retry = []
        with _pool(workers, _init, initargs=(preset, need_s1)) as pool:
            for base, name, lines, err in _results(pool, _convert_one, jobs, stop):
                i += 1
                if _crashed(err):
                    retry.append((base, err))       # tried again at the end, in a fresh process
                    err = "RETRY: " + err
                else:
                    _keep(db, base, name, err, lines, made, failed, made_s1, preset)
                if on:
                    on(i, total, base, name, err, lines)
                if i % 25 == 0:
                    mp.write_group(made)
                    if made_s1:
                        mp.write_group(made_s1, mp.HIMBO)
                    save_db(db)
        if retry and not (stop and stop()):
            by_base = {j[0]: j for j in jobs}
            again = [by_base[b] for b, _e in retry]
            # one process per piece (maxtasks=1): whatever the library had left over is gone
            with _pool(workers, _init, maxtasks=1, initargs=(preset, need_s1)) as pool:
                for base, name, lines, err in _results(pool, _convert_one, again, stop):
                    _keep(db, base, name, err, lines, made, failed, made_s1, preset)
                    if on:
                        on(total, total, base, name, err, lines)
        elif retry:
            failed.extend(retry)
    mp.write_group(made)
    if made_s1:
        mp.write_group(made_s1, mp.HIMBO)
    save_db(db)
    return made, failed


# ---------------------------------------------------------------- quality check at a preset
def preset_dirs():
    return env.bodyslide_dirs("SliderPresets")


def list_presets():
    """Names of the BodySlide presets for UBE's male body (in one of the groups UBE's male set is in)."""
    groups = set(mp.ube_male_groups()) | {mp.GROUP}
    names = []
    for d in preset_dirs():
        for fn in os.listdir(d):
            if not fn.lower().endswith(".xml"):
                continue
            try:
                root = ET.parse(os.path.join(d, fn)).getroot()
            except ET.ParseError:
                continue
            for p in root.iter("Preset"):
                gs = {g.get("name") for g in p.findall("Group")}
                male_set = "male" in (p.get("set") or "").lower() and "female" not in (p.get("set") or "").lower()
                if (gs & groups or male_set) and p.get("name") not in names:
                    names.append(p.get("name"))
    return sorted(names, key=str.lower)


def preset_values(name):
    for d in preset_dirs():
        for fn in os.listdir(d):
            if not fn.lower().endswith(".xml"):
                continue
            try:
                root = ET.parse(os.path.join(d, fn)).getroot()
            except ET.ParseError:
                continue
            for p in root.iter("Preset"):
                if p.get("name") == name:
                    pv = {}
                    for s in p.iter("SetSlider"):
                        pv.setdefault(s.get("name"), {})[s.get("size")] = float(s.get("value"))
                    return pv
    raise KeyError(name)


def _slider_value(attrs, pv, size):
    return mp.slider_value(attrs, pv, size)


def body_surface(refs, pv, w, heel=False):
    """UBE male body + feet + hands at the preset (weight w), as one triangle surface with face normals. heel: UBE
    Tailor's heel-posed feet (fix_clip / hide_body pass it); male armor has no heel pose, so it is ignored."""
    return mp.body_surface(refs, pv, w)


def _osd_sparse(path):
    with open(path, "rb") as f:
        b = f.read()
    o, n, out = 12, struct.unpack_from("<I", b, 8)[0], {}
    for _ in range(n):
        ln = b[o]
        name = b[o + 1:o + 1 + ln].decode("utf-8", "replace")
        o += 1 + ln
        c = struct.unpack_from("<H", b, o)[0]
        o += 2
        rec = np.frombuffer(b, dtype=np.dtype([("i", "<u2"), ("d", "<f4", 3)]), count=c, offset=o)
        o += 14 * c
        out[name] = (rec["i"].astype(np.int64), rec["d"].astype(np.float64))
    return out


def outfit_at_preset(set_name, pv, w, ref_names):
    """{shape: vertices} of the project's visible outfit shapes with the preset applied."""
    ss = ET.parse(os.path.join(mp.BS, "SliderSets", mp.safe(set_name) + ".osp")).getroot().find("SliderSet")
    folder, src = ss.findtext("DataFolder"), ss.findtext("SourceFile")
    nif = NifFile(os.path.join(mp.BS, "ShapeData", folder, src))
    osd = _osd_sparse(os.path.join(mp.BS, "ShapeData", folder, src[:-4] + ".osd"))
    zapped = {d.get("target") for sl in ss.findall("Slider") if sl.get("zap") == "true" for d in sl.findall("Data")}
    P, shape_of = {}, {}
    for s in nif.shapes:
        if s.name in ref_names or s.name in zapped or re.match(r"(virtual|collision)", s.name, re.I):
            continue
        if not (s.textures.get("Diffuse") or ""):
            continue                       # untextured helper (physics collision body)
        P[s.name] = np.array(s.verts, dtype=np.float64)
        shape_of[s.name] = s
    size = "big" if w else "small"
    for sl in ss.findall("Slider"):
        if sl.get("zap") == "true" or sl.get("uv") == "true":
            continue
        v = _slider_value(sl.attrib, pv, size)
        if not v:
            continue
        for d in sl.findall("Data"):
            if d.get("local") != "true" or d.get("target") not in P:
                continue
            dn = d.text.split("\\", 1)[1]
            if dn in osd:
                i, dd = osd[dn]
                P[d.get("target")][i] += v / 100.0 * dd
    return {n: body_points(shape_of[n], p) for n, p in P.items()}     # slider data is in each shape's own space


def signed_depth(P, S):
    """Signed distance of points to the body surface (negative = inside); 9 where the side is unclear."""
    SV, SF, FN = S
    tri, bary, dist = ube_field.project(P, SV, SF)
    q = ube_field.interp(SV, SF, tri, bary)
    dot = ((P - q) * FN[tri]).sum(1)
    sd = np.sign(dot) * dist
    ok = (sd > -1.5) & ((np.abs(dot) >= 0.6 * dist) | (dist < 0.02))
    return np.where(ok, sd, 9.0)


MOTION_NEAR = 3.0        # outfit points this close to the UBE body must move with it
MOTION_BAD = 0.35        # share of bone weight that differs from the body under it (0 = same, 1 = other bones)


def _cover_one(set_name, ref_names):
    """{"34": n, "38": n}: points of the outfit's own shapes (not the UBE body parts, not zapped / helper shapes)
    weighted mostly to the forearm / calf bones of the project mesh."""
    ss = ET.parse(os.path.join(mp.BS, "SliderSets", mp.safe(set_name) + ".osp")).getroot().find("SliderSet")
    folder, src = ss.findtext("DataFolder"), ss.findtext("SourceFile")
    nif = NifFile(os.path.join(mp.BS, "ShapeData", folder, src))
    zapped = {d.get("target") for sl in ss.findall("Slider") if sl.get("zap") == "true" for d in sl.findall("Data")}
    out = {"34": 0, "38": 0}
    for s in nif.shapes:
        if s.name in ref_names or s.name in zapped or not s.bone_names or \
                re.match(r"(virtual|3ba|3bbb|collision|baseshape)", s.name, re.I):
            continue
        for slot, key in (("34", "forearm"), ("38", "calf")):
            w = np.zeros(len(s.verts))
            for b, lst in s.bone_weights.items():
                if key in b.lower():
                    for vi, wt in lst:
                        w[vi] += wt
            out[slot] += int((w >= 0.5).sum())
    return out


def slot_cover(sets):
    """{set: {"34": n, "38": n}} for converted pieces: how many of their points lie on the forearms / calves
    (merged_patch.smart_slots). Kept in the database; a new conversion of the piece clears it."""
    db = load_db()
    out, todo = {}, []
    for s in sets:
        c = db.get(s, {}).get("cover")
        if c is not None:
            out[s] = c
        elif s in db and os.path.isfile(os.path.join(mp.BS, "SliderSets", mp.safe(s) + ".osp")):
            todo.append(s)
    if todo:
        ref_names = {r.shape for r in mp.load_refs()}
        for s in todo:
            try:
                db[s]["cover"] = out[s] = _cover_one(s, ref_names)
            except Exception:
                continue
        save_db(db)
    return out


CROTCH_RAY = 4.0         # how far out from the vulva fabric still counts as covering it
CROTCH_SEEN = 30.0       # ... and anything at all in front of it (skirts, plate): hidden from view (TNG revealing)


def _crotch_rays(refs):
    """(origins, directions) of rays from the UBE body's vulva outward (the body normal smoothed over 60 points, so
    the groove's own walls do not turn the rays sideways)."""
    body = next(r for r in refs if r.key == "body")
    B, BF = body.verts, body.tris
    N = np.zeros_like(B)
    fn = np.cross(B[BF[:, 1]] - B[BF[:, 0]], B[BF[:, 2]] - B[BF[:, 0]])
    for k in range(3):
        np.add.at(N, BF[:, k], fn)
    sel = np.nonzero((np.abs(B[:, 0]) < 0.6) & (B[:, 2] > 64.5) & (B[:, 2] < 67.5) & (B[:, 1] > 0.5))[0][::4]
    D = N[knn(B, B[sel], 60)[1]].sum(1)
    D /= np.linalg.norm(D, axis=1, keepdims=True) + 1e-12
    return B[sel] + 0.05 * D, D


def _crotch_one(set_name, ref_names, O, D, ray=CROTCH_RAY):
    """Share of the vulva rays that hit the piece's own visible shapes within ray (Moller-Trumbore)."""
    ss = ET.parse(os.path.join(mp.BS, "SliderSets", mp.safe(set_name) + ".osp")).getroot().find("SliderSet")
    nif = NifFile(os.path.join(mp.BS, "ShapeData", ss.findtext("DataFolder"), ss.findtext("SourceFile")))
    zapped = {d.get("target") for sl in ss.findall("Slider") if sl.get("zap") == "true" for d in sl.findall("Data")}
    Vs, Fs, off = [], [], 0
    for s in nif.shapes:
        if s.name in ref_names or s.name in zapped or not (s.textures.get("Diffuse") or "") \
                or re.match(r"(virtual|3ba|collision)", s.name, re.I):
            continue
        Vs.append(body_points(s))
        Fs.append(np.array(s.tris, dtype=np.int64) + off)
        off += len(Vs[-1])
    if not Vs or not len(O):
        return 0.0
    V, F = np.vstack(Vs), np.vstack(Fs)
    F = F[np.linalg.norm(V[F].mean(1) - O.mean(0), axis=1) < ray + 4]
    if not len(F):
        return 0.0
    a = V[F[:, 0]]
    e1, e2 = V[F[:, 1]] - a, V[F[:, 2]] - a
    hit = 0
    for o, d in zip(O, D):
        p = np.cross(d, e2)
        det = (e1 * p).sum(1)
        ok = np.abs(det) > 1e-9
        inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
        s = o - a
        u = (s * p).sum(1) * inv
        q = np.cross(s, e1)
        v = (q * d).sum(1) * inv
        t = (e2 * q).sum(1) * inv
        hit += bool(np.any(ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t > 0) & (t < ray)))
    return hit / len(O)


def crotch_cover(sets, ray=CROTCH_RAY, key="crotch", log=None):
    """{set: share 0..1} for converted pieces: how much of the UBE vulva the piece's fabric hides when seen from
    outside (merged_patch.smart_slots: UBE and TNG hide the vulva for anything worn on slot 52 / 53, so a garter,
    a belt or crotchless panties on those slots made it vanish). Kept in the database; a new conversion clears it."""
    db = load_db()
    out, todo = {}, []
    for s in sets:
        c = db.get(s, {}).get(key)
        if c is not None:
            out[s] = c
        elif s in db and os.path.isfile(os.path.join(mp.BS, "SliderSets", mp.safe(s) + ".osp")):
            todo.append(s)
    if todo:
        if log and len(todo) > 50:
            log(f"   measuring {len(todo)} converted piece(s) once (who covers the vulva), about "
                f"{max(1, len(todo) // 600)} minute(s)...")
        refs = mp.load_refs()
        ref_names = {r.shape for r in refs}
        O, D = _crotch_rays(refs)
        for s in todo:
            try:
                db[s][key] = out[s] = round(_crotch_one(s, ref_names, O, D, ray), 3)
            except Exception:
                continue
        save_db(db)
    return out


def _bone_space(path):
    """True when a mesh has a shape that conversion method 3 treats differently from method 2: made in a bone's
    space (its skin transform is not identity) or tied to one bone (kept rigid). Unknown counts as True."""
    from nif_patch import SseNif
    try:
        if any(s["skin_xf"] is not None for s in SseNif(path).shapes):
            return True
        from nifly_env import NifFile
        return any(mp._one_bone(s) for s in NifFile(path).shapes)
    except Exception:
        return True


def _one_bone_mesh(path):
    """True when a mesh has a shape tied 100% to one bone (method 5 keeps it rigid). Unknown counts as True."""
    try:
        from nifly_env import NifFile
        return any(mp._one_bone(s) for s in NifFile(path).shapes)
    except Exception:
        return True


def _has_metal(path):
    """True when a mesh has a metal shape (method 4 makes its parts solid). Unknown counts as True."""
    try:
        from nifly_env import NifFile
        return any(mp._metal(s) for s in NifFile(path).shapes)
    except Exception:
        return True


def settle_method(log=print):
    """Method 5 brings UBE Tailor 0.9.5's mesh changes: pieces with a one-bone or a metal shape come out different,
    every other piece the very same as before. So, once, each older project whose source mesh has neither is marked
    "settled": 5, and is_outdated() then lists only what really changes (stage-1 pieces of methods 1-3 stay outdated
    for their own reasons). Returns how many projects were marked."""
    db = load_db()
    todo = [s for s, d in db.items() if isinstance(d, dict) and d.get("base") and not d.get("head") and not d.get("stage")
            and 1 <= d.get("method", 0) < mp.METHOD and "settled" not in d]
    if not todo:
        return 0
    log(f"Checking which of {len(todo)} pieces converted before need the new method (once)...")
    same = 0
    for k, s in enumerate(todo):
        base = db[s]["base"]
        src = (db[s].get("src") or [""])[0]
        files = [src] if src.lower().endswith(".nif") and os.path.isfile(src) else []
        if not files and mp.WORK:
            files = [f for f in (os.path.join(mp.WORK, "meshes", base + e) for e in mesh_files(base))
                     if os.path.isfile(f)]
        if files and not any(_has_metal(f) or _one_bone_mesh(f) for f in files):
            db[s]["settled"] = mp.METHOD
            same += 1
        else:
            db[s]["settled"] = -1                      # checked: needs the new method (not checked again)
        if k % 500 == 499:
            log(f"   {k + 1} of {len(todo)}")
    save_db(db)
    log(f"   {same} piece(s) come out the same with the new method; {len(todo) - same} need converting again")
    return same


def restore_crotch(log=print):
    """UBE Tailor repairs female projects made before its 0.9.3 here (their zap cut the vulva, partition 53, out of
    the UBE female body). The UBE male body has no such partition and this tool never cut it: nothing to repair."""
    return 0


def motion_check(set_name, refs):
    """How the outfit follows the body when it moves (walking, combat, sitting): every outfit point lying on the
    body is compared with the UBE body's bone weights under it. A point weighted to other bones separates from or
    sinks into the body as soon as those bones turn, though the outfit fits in the standing pose.
    Returns {"motion": grade or None, "motion_pct": % of on-body points that move differently, "motion_bone": ...}."""
    import ube_weights
    bones, UW, _stb, _node = ube_weights.ref_weights(refs)
    col = {b: i for i, b in enumerate(bones)}
    U = np.vstack([r.verts for r in refs])
    ss = ET.parse(os.path.join(mp.BS, "SliderSets", mp.safe(set_name) + ".osp")).getroot().find("SliderSet")
    folder, src = ss.findtext("DataFolder"), ss.findtext("SourceFile")
    nif = NifFile(os.path.join(mp.BS, "ShapeData", folder, src))
    zapped = {d.get("target") for sl in ss.findall("Slider") if sl.get("zap") == "true" for d in sl.findall("Data")}
    ref_names = {r.shape for r in refs}
    n_on, n_bad, worst = 0, 0, Counter()
    for s in nif.shapes:
        if s.name in ref_names or s.name in zapped or not s.bone_names or not (s.textures.get("Diffuse") or ""):
            continue
        if re.match(r"(virtual|collision)", s.name, re.I) or not ube_weights._is_plain(s.global_to_skin):
            continue
        P = np.array(s.verts, dtype=np.float64) - np.array(s.global_to_skin.translation[:], dtype=np.float64)
        d, I = knn(U, P, 8)
        near = d[:, 0] <= MOTION_NEAR
        if not near.any():
            continue
        w = 1.0 / (d ** 2 + 1e-4)
        w /= w.sum(1, keepdims=True)
        C = (UW[I] * w[..., None]).sum(1)
        O, other = np.zeros((len(P), len(bones))), np.zeros(len(P))
        for b, lst in s.bone_weights.items():
            c = col.get(b)
            for vi, wt in lst:
                if c is None:
                    other[vi] += wt
                else:
                    O[vi, c] += wt
        share = O.sum(1)
        if ((O.max(1) + other) >= 0.9 * np.maximum(share + other, 1e-9)).mean() >= 0.9:
            continue                                   # a rigid plate (pauldron, shield, chest plate) rides one
            #                                            bone on purpose so it does not bend; that is not a fault
        use = near & (other < 0.5) & (share > 0)       # mostly physics bones: SMP moves those, not the skeleton
        if not use.any():
            continue
        On = O[use] / share[use, None]
        diff = On - C[use]
        bad = 0.5 * np.abs(diff).sum(1) > MOTION_BAD
        n_on += int(use.sum())
        n_bad += int(bad.sum())
        for k in np.abs(diff[bad]).argmax(1):
            worst[bones[k]] += 1
    if not n_on:
        return {"motion": None, "motion_pct": 0.0, "motion_bone": ""}
    pct = 100.0 * n_bad / n_on
    g = "A" if pct <= 3 else "B" if pct <= 12 else "C"
    return {"motion": g, "motion_pct": round(pct, 1), "motion_bone": worst.most_common(1)[0][0] if worst else ""}


def grade(verts, worst_count, worst):
    pct = 100.0 * worst_count / max(verts, 1)
    if pct <= 0.2 and worst >= -0.3:
        return "A"
    if pct <= 2.0 and worst >= -1.0:
        return "B"
    return "C"


def _init_qa():
    _G["refs"] = mp.load_refs()
    _G["surf"], _G["pv"] = {}, {}


def _qa_one(args):
    set_name, preset = args
    try:
        refs = _G["refs"]
        if preset not in _G["pv"]:
            _G["pv"][preset] = preset_values(preset)
            mp.check_preset(refs, _G["pv"][preset])   # a grade against a body that is not male would mislead
        pv = _G["pv"][preset]
        res = {"preset": preset, "verts": 0, "worst": 0.0}
        for w in (0, 1):
            key = (preset, w)
            if key not in _G["surf"]:
                _G["surf"][key] = body_surface(refs, pv, w)
            P = outfit_at_preset(set_name, pv, w, {r.shape for r in refs})
            n_in, nv = 0, 0
            for p in P.values():
                sd = signed_depth(p, _G["surf"][key])
                n_in += int((sd < -0.05).sum())
                nv += len(p)
                res["worst"] = round(min(res["worst"], float(sd.min())), 3)
            res[f"in{w}"] = n_in
            res["verts"] = nv
        res["grade"] = grade(res["verts"], max(res["in0"], res["in1"]), res["worst"])
        res.update(motion_check(set_name, refs))
        return set_name, res, None
    except Exception as e:
        return set_name, None, repr(e)


def qa(set_names, preset, workers=6, on=None, stop=None):
    """Grade projects at a preset. on(i, total, set name, result or None, error or None)."""
    db = load_db()
    jobs = [(n, preset) for n in set_names]
    results = {}
    if jobs:
        with _pool(workers, _init_qa) as pool:
            for i, (name, res, err) in enumerate(_results(pool, _qa_one, jobs, stop), 1):
                if res:
                    results[name] = res
                    db.setdefault(name, {})["qa"] = res
                if on:
                    on(i, len(jobs), name, res, err)
    save_db(db)
    return results
