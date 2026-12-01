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
from nifly_env import NifFile, knn
from plugin_lib import enabled_plugins, plugin_locations, read_plugin, subrecords, zstr
from resolve_mesh import Resolver

DB = os.path.join(env.WORK, "tailor_db.json") if env.WORK else None
NORD = 0x00013746                      # NordRace: an armor addon that Nords can wear is one UBE races can wear
UBE_PLUGIN = env.UBE_PLUGIN
UBE_RACE_RX = re.compile(r"^00UBE_(Breton|Imperial|Nord|Redguard|DarkElf|HighElf|WoodElf|Orc)Race(Vampire)?$", re.I)
GRADES = {"A": "Excellent", "B": "OK", "C": "Needs review"}
HIMBO_STATES = {"mod": "HIMBO project (from its mod)", "made": "HIMBO made here", "": "Will be made here"}
STATES = {"pending": "Not converted", "built": "Project ready (needs patch)", "done": "Done",
          "native": "Native UBE", "nosupport": "Not supported", "head": "Head piece (skipped)",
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


def set_name_of(base):
    return mp.set_name_of(base)


def osp_of(base):
    return os.path.join(mp.BS, "SliderSets", mp.safe(set_name_of(base)) + ".osp")


def running(exe):
    try:
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {exe}", "/NH"], capture_output=True, text=True,
                             creationflags=0x08000000).stdout
    except OSError:
        return False
    return exe.lower() in out.lower()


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


def arma_info(data):
    flags, m3, edid, rnam, races = 0, None, "", None, []   # m3: here the MALE model (MOD2)
    for t, x in subrecords(data):
        if t in (b"BOD2", b"BODT"):
            flags = struct.unpack_from("<I", x)[0]
        elif t == b"MOD2":
            m3 = zstr(x)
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


def mesh_exists(base):
    """True if the game can find the outfit mesh (_1 or _0, loose or in a loaded BSA). One resolver per scan."""
    r = _RES.get("r")
    if r is None:
        r = _RES["r"] = Resolver()
    return any(r.resolve(base + s)[0] for s in ("_1.nif", "_0.nif", ".nif"))


def is_outdated(rec):
    """A project made with an older conversion method. Projects that were read from a HIMBO BodySlide project are
    still right (methods 2 and 3 only changed armor WITHOUT one: stage 1, vanilla / SOS / SAM -> HIMBO)."""
    m = rec.get("method", 0)
    if m >= mp.METHOD:
        return False
    src = (rec.get("src") or [""])[0] or ""
    return not (m >= 1 and "\\shapedata\\" in src.lower())


def outdated(items):
    """Converted pieces whose project was made with an older conversion method (make_projects.METHOD)."""
    return [i for i in items if i.get("outdated")]


def outfit_mates(chosen, items):
    """Not-yet-converted pieces of the same outfits (mesh folders) as the chosen ones, so a conversion always
    covers the whole outfit: a HIMBO piece worn over the UBE body sinks in or floats."""
    folders = {os.path.dirname(i["base"]).lower() for i in chosen}
    have = {i["base"].lower() for i in chosen}
    return [i for i in items if i["state"] == "pending" and i["base"].lower() not in have
            and os.path.dirname(i["base"]).lower() in folders]


def to_fix(items):
    """Everything the Tailor should fix on its own: pieces left out of converted outfits + outdated projects."""
    return left_out(items) + outdated(items)


def left_out(items):
    """Pieces not converted although another piece of the same outfit (same mesh folder) is: worn together, the
    HIMBO one no longer fits the UBE body under it (it sinks in or floats). Returns the items."""
    folder = lambda i: os.path.dirname(i["base"]).lower()
    started = {folder(i) for i in items if i["state"] in ("built", "done")}
    return [i for i in items if i["state"] == "pending" and folder(i) in started]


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
        for a, src in src_of.items():
            d, fl = armas[a]
            _e, m3, _slots, rnam, races = arma_info(d)
            if not m3 or rnam is None or rnam >> 24 != ui:
                continue                                  # not an armor addon for the UBE races
            out.append(dict(patch=names.get(low, os.path.basename(path)), path=path, ms=ms, src=src, fid=a,
                            data=d, flags=fl))
    return out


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


def _patch_armas():
    for label, data, _file, _foreign in _all_armas():
        yield label, data


def scan():
    """Every outfit mesh UBE races should wear -> list of items (one per mesh base), with its state.
    item["file"] = the outfit plugin when it is not in the merged patch yet (repoint() adds it once converted);
    item["foreign"] = the other UBE patch whose armor addon UBE races use for it."""
    items = {}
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
    for it in items.values():
        it["set"] = set_name_of(it["base"])
        proj = os.path.exists(osp_of(it["base"]))
        if proj:
            it["state"] = "done" if it["ube_all"] else "built"
        elif it["ube_any"] or it["native"] or db.get(it["set"], {}).get("native"):
            it["state"] = "native"       # a male UBE mesh from another mod (installed by the user): never touched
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


def patchable(path, name, cov):
    """[(armo object id, [arma object ids])] of this plugin's own playable armors that no UBE patch covers."""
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
            if d is None:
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
    return struct.pack("<4sIIIIHH", sig, len(data), flags & ~0x40000, fid, 0, 44, 0) + data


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
    add = sorted({i["file"] for i in items if i.get("file") and i["state"] == "built"}, key=str.lower)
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
    if not placed:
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
    for w in ("_1.nif", "_0.nif", ".nif"):      # .nif: single-weight mesh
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
    for w in ("_1.nif", "_0.nif", ".nif"):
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


def prepare_sources(bases, log=None, family="himbo"):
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
    for base in bases:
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
    """Results of pool.imap_unordered, checking the stop flag twice a second (terminates the pool on stop)."""
    it = pool.imap_unordered(fn, jobs)
    got = 0
    while got < len(jobs):
        try:
            res = it.next(timeout=0.5)
        except multiprocessing.TimeoutError:
            if stop and stop():
                pool.terminate()
                return
            continue
        got += 1
        yield res


def _pool(workers, init, args=()):
    for v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[v] = "2"               # workers run side by side; keep each one's math library small
    return multiprocessing.get_context("spawn").Pool(workers, initializer=init, initargs=args)


def convert(bases, workers=6, on=None, stop=None, preset=None):
    """Make UBE male projects for the mesh bases, fitted to and anti-clipped at the UBE male `preset` (default:
    the saved one). on(i, total, base, set name or None, error or None, log lines)."""
    preset = env.preset() if preset is None else preset
    pv = mp.preset_values(preset)        # raises NoPreset at once: there is no male body without a preset
    notes = mp.check_preset(mp.load_refs(), pv)   # raises PresetProblem before anything is written
    db = load_db()
    total = len(bases)
    for n in notes:
        if on:
            on(0, total, n, None, None, [])
    srcs = prepare_sources(bases, log=(lambda s: on(0, total, s, None, None, [])) if on else None)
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
        with _pool(max(1, min(workers, len(jobs))), _init, (preset, need_s1)) as pool:
            for base, name, lines, err in _results(pool, _convert_one, jobs, stop):
                i += 1
                if err and err.startswith("HEAD: "):
                    db[set_name_of(base)] = {"base": base, "head": True}     # listed as a head piece from now on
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
                            if not shared:
                                made_s1.append(s1name)
                if on:
                    on(i, total, base, name, err, lines)
                if i % 25 == 0:
                    mp.write_group(made)
                    if made_s1:
                        mp.write_group(made_s1, mp.HIMBO)
                    save_db(db)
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


def body_surface(refs, pv, w):
    """UBE male body + feet + hands at the preset (weight w), as one triangle surface with face normals."""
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
    P = {}
    for s in nif.shapes:
        if s.name in ref_names or s.name in zapped or re.match(r"(virtual|collision)", s.name, re.I):
            continue
        if not (s.textures.get("Diffuse") or ""):
            continue                       # untextured helper (physics collision body)
        P[s.name] = np.array(s.verts, dtype=np.float64)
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
    return P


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
        with _pool(max(1, min(workers, len(jobs))), _init_qa) as pool:
            for i, (name, res, err) in enumerate(_results(pool, _qa_one, jobs, stop), 1):
                if res:
                    results[name] = res
                    db.setdefault(name, {})["qa"] = res
                if on:
                    on(i, len(jobs), name, res, err)
    save_db(db)
    return results
