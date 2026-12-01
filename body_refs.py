# UBE Male Tailor - a HIMBO -> UBE fork of UBE Tailor (Copyright (C) 2026 Desertravel). GNU GPL v3 or later.
"""The two bodies' BodySlide files (HIMBO = where the armor comes from, UBE male = where it goes), read the way
Outfit Studio reads them.

A reference template (env.ref_templates) names a slider set inside an .osp file. The set lists its shapes
(<Shape target=... DataFolder=...>name</Shape>), its source nif (ShapeData\\<DataFolder>\\<SourceFile>) and its
sliders, whose <Data> entries point at slider diffs in .osd files (or old per-slider .bsd files).

  parse_set(osp, set_name)       pure XML: the set's folder, source nif, shapes and sliders (no nif reading)
  load_set(osp, set_name)        + the meshes and slider diffs: [Part]
  himbo_parts()                  HIMBO body (+ hands / feet): the body the armor was made on
  ube_male_parts()               UBE's male body / hands / feet sets: what the projects are built on
"""
import os
import struct
import xml.etree.ElementTree as ET
from collections import OrderedDict

import numpy as np

import env

PARTITION_KEY = {32: "body", 33: "hands", 37: "feet", 34: "forearms", 38: "calves"}


class MissingReference(RuntimeError):
    """A HIMBO / BodySlide reference file is not installed."""


# ------------------------------------------------------------------ slider diff files
def read_osd_sparse(path):
    """{entry name: (vertex indices (n,), diffs (n,3))} of a BodySlide .osd file."""
    with open(path, "rb") as f:
        b = f.read()
    if b[:4] not in (b"\x00DSO", b"OSD\x00"):
        raise ValueError(f"not an OSD file: {path}")
    n = struct.unpack_from("<I", b, 8)[0]
    o, out = 12, {}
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


def read_bsd(path):
    """(vertex indices, diffs) of an old single-slider .bsd file: uint32 count, then (uint16 index, 3 float)."""
    with open(path, "rb") as f:
        b = f.read()
    n = struct.unpack_from("<I", b, 0)[0]
    rec = np.frombuffer(b, dtype=np.dtype([("i", "<u2"), ("d", "<f4", 3)]), count=n, offset=4)
    return rec["i"].astype(np.int64), rec["d"].astype(np.float64)


def dense(sparse, nverts):
    idx, d = sparse
    out = np.zeros((nverts, 3), dtype=np.float32)   # the precision .osd files store; half the memory of float64
    ok = idx < nverts
    out[idx[ok]] = d[ok]
    return out


# ------------------------------------------------------------------ slider sets
def shapedata_dir(osp):
    """The ShapeData folder that belongs to an .osp: <BodySlide>\\ShapeData next to <BodySlide>\\SliderSets."""
    return os.path.join(os.path.dirname(os.path.dirname(osp)), "ShapeData")


def parse_set(osp, set_name):
    """dict(name, folder, source, out_path, out_file, shapes=[dict(shape, target, folder)],
    sliders=OrderedDict(name -> dict(attrs, data=[dict(name, target, file, local)])))."""
    root = ET.parse(osp).getroot()
    ss = next((s for s in root.iter("SliderSet") if s.get("name") == set_name), None)
    if ss is None:
        if set_name:
            raise MissingReference(f"slider set '{set_name}' not found in {osp}")
        ss = root.find("SliderSet")
    folder = (ss.findtext("DataFolder") or "").strip()
    out = {"osp": osp, "name": ss.get("name"), "folder": folder, "source": (ss.findtext("SourceFile") or "").strip(),
           "out_path": (ss.findtext("OutputPath") or "").strip(), "out_file": (ss.findtext("OutputFile") or "").strip(),
           "shapes": [], "sliders": OrderedDict()}
    for sh in ss.findall("Shape"):
        name = (sh.text or "").strip()
        out["shapes"].append({"shape": name, "target": sh.get("target") or name,
                              "folder": sh.get("DataFolder") or folder})
    for sl in ss.findall("Slider"):
        data = []
        for d in sl.findall("Data"):
            txt = (d.text or "").strip().replace("/", "\\")
            fname, _sep, entry = txt.rpartition("\\")
            data.append({"name": d.get("name") or entry, "target": d.get("target"), "file": fname, "entry": entry,
                         "text": txt, "local": d.get("local") == "true"})
        out["sliders"][sl.get("name")] = {"attrs": dict(sl.attrib), "data": data}
    return out


class Part:
    """One shape of a reference slider set (HIMBO body / hands / feet) with its sliders as dense diffs.
    key: body / hands / feet (by its body partition); shape: its name (also used as target in our projects);
    folder: its ShapeData folder name; osd_file: the .osd its non-local slider data lives in (None if .bsd)."""

    def __init__(self, info, sh, shape_obj, nif_path, sd_dir):
        self.set_name, self.nif, self.folder = info["name"], nif_path, sh["folder"]
        self.files = set([info["osp"]]) if info.get("osp") else set()
        self.shape, self.target = sh["shape"], sh["target"]
        self.verts = np.array(shape_obj.verts, dtype=np.float64)
        self.tris = np.array(shape_obj.tris, dtype=np.int64)
        parts = sorted({p.id for p in shape_obj.partitions}) if shape_obj.partitions else []
        self.partitions = set(parts)
        self.partition = next((p for p in parts if p in PARTITION_KEY), parts[0] if parts else 32)
        low = self.shape.lower()
        self.key = ("hands" if "hand" in low else "feet" if "feet" in low or "foot" in low else
                    PARTITION_KEY.get(self.partition, "body"))
        self.sliders = OrderedDict()      # slider name -> (attrs, entry name in self.osd or None)
        self.osd, self.osd_file, cache = {}, None, {}
        self.data_text = {}               # slider name -> the <Data> text to write in our projects (file\\entry)
        self.data_name = {}               # slider name -> HIMBO's own <Data name="..."> for that text
        for sname, sl in info["sliders"].items():
            hit = next((d for d in sl["data"] if d["target"] == self.target), None)
            entry = None
            if hit is not None:
                try:
                    if hit["text"].lower().endswith(".bsd"):
                        sp = read_bsd(os.path.join(sd_dir, self.folder, hit["text"]))
                        self.files.add(os.path.join(sd_dir, self.folder, hit["text"]))
                        entry = hit["name"]
                    else:
                        fpath = os.path.join(sd_dir, self.folder, hit["file"])
                        if fpath not in cache:
                            cache[fpath] = read_osd_sparse(fpath) if os.path.isfile(fpath) else {}
                        sp = cache[fpath].get(hit["entry"])
                        if cache[fpath]:
                            self.files.add(fpath)
                        entry = hit["entry"] if sp is not None else None
                        if entry and not hit["local"]:
                            self.osd_file = self.osd_file or hit["file"]
                    if entry:
                        self.osd[entry] = dense(sp, len(self.verts))
                        self.data_text[sname] = hit["text"]
                        self.data_name[sname] = hit["name"]
                except (OSError, struct.error, ValueError):
                    entry = None
            self.sliders[sname] = (sl["attrs"], entry)


def load_set(osp, set_name, want_shape=None):
    """[Part] of a slider set (only the shape `want_shape` when given)."""
    from nifly_env import NifFile
    info = parse_set(osp, set_name)
    sd = shapedata_dir(osp)
    nif_path = os.path.join(sd, info["folder"], info["source"])
    if not os.path.isfile(nif_path):
        # the set's ShapeData can come from another mod than its .osp
        nif_path = env.find_shapedata(info["source"], info["folder"]) or nif_path
        sd = os.path.dirname(os.path.dirname(nif_path))
    if not os.path.isfile(nif_path):
        raise MissingReference(f"BodySlide shape data missing for '{info['name']}': {info['folder']}\\{info['source']}")
    nif = NifFile(nif_path)
    out = []
    for sh in info["shapes"]:
        if want_shape and sh["shape"] != want_shape and sh["target"] != want_shape:
            continue
        obj = nif.shape_dict.get(sh["shape"])
        if obj is None:
            continue
        out.append(Part(info, sh, obj, nif_path, sd))
    return out


# ------------------------------------------------------------------ what the converter uses
def himbo_parts():
    """[Part] of the HIMBO base body the armor was made on (zero sliders), plus HIMBO hands / feet from another
    HIMBO template when the refit set has none."""
    t = env.refit_template()
    if not t:
        raise MissingReference("HIMBO's body BodySlide project was not found (" + env.himbo_report() + "). If HIMBO is "
                               "installed, put its body set's name in the settings as 'refit_template'.")
    name, osp, set_name, _shape = t
    parts = [p for p in load_set(osp, set_name) if p.key in ("body", "hands", "feet")]
    if not any(p.key == "body" for p in parts):
        raise MissingReference(f"'{name}' has no HIMBO body shape")
    have = {p.key for p in parts}
    for key in ("hands", "feet"):
        if key in have:
            continue
        want = "malehands" if key == "hands" else "malefeet"
        # the projects that build HIMBO's hands / feet first: until 0.3.0 the templates were never read (HIMBO writes
        # 'sourcefile' in lower case), so every conversion used these - and the template ones (ConversionSets\\HIMBO
        # Res.osp) give projects nifly cannot open again
        cands = [(n, v["osp"], n, "") for n, v in env._scan_sets().items()
                 if v["out_file"].startswith(want) and "himbo" in (n + " ".join(v["shapes"])).lower()]
        cands += [t for t in env.himbo_templates() if key[:4] in t[0].lower() and not t[0].lower().startswith("convert")]
        for tn, tosp, tset, tshape in cands:
            try:
                extra = [p for p in load_set(tosp, tset, tshape or None) if p.key == key]
            except (MissingReference, OSError, ET.ParseError):
                continue
            if extra:
                parts.append(extra[0])
                break
    return parts


def ube_male_parts():
    """[Part] of UBE's male body / hands / feet (one shape each, keyed by the set's name), e.g. the sets
    'UBE SE 2.0 Release Body Male' / '... Hands Male' / '... Feet Male'. Their zero-slider base is UBE's shared base
    shape: the male body comes from sliders (UBE's own and e.g. [LDD] Male Shape Shifters), so a user preset picks
    the male shape."""
    sets = env.ube_male_sets()
    if not any("body" in n.lower() for n, _o in sets):
        raise MissingReference("UBE 2.0's male body BodySlide set ('UBE SE 2.0 Release Body Male') was not found. "
                               "Install UBE 2.0 in MO2 and enable it.")
    out = []
    sets = sorted(sets, key=lambda t: 0 if "body" in t[0].lower() else 1)
    for name, osp in sets:
        low = name.lower()
        key = "hands" if "hand" in low else "feet" if ("feet" in low or "foot" in low) else "body"
        parts = load_set(osp, name)
        if not parts:
            continue
        p = parts[0] if len(parts) == 1 else max(parts, key=lambda x: len(x.verts))
        p.key = key                                  # the set says what it is; UBE names its shapes BaseShape...
        if any(q.shape == p.shape for q in out):     # two sets with the same shape name cannot share one project
            continue                                 # (the body is listed first, so it is the one kept)
        out.append(p)
    return out


def files_of(parts):
    """Every file a cache built from these parts depends on: their nifs, .osd files and .osp files."""
    out = set()
    for p in parts:
        out.add(p.nif)
        out.update(p.files)
    return sorted(out)


def _add_extremities(parts, cands, family):
    """Fill in hands / feet from other templates or projects of the same body family when the body set has none."""
    have = {p.key for p in parts}
    for key in ("hands", "feet"):
        if key in have:
            continue
        for tn, tosp, tset, tshape in cands(key):
            try:
                extra = [p for p in load_set(tosp, tset, tshape or None) if p.key == key]
            except (MissingReference, OSError, ET.ParseError):
                continue
            if extra:
                parts.append(extra[0])
                break
    return parts


def cbbe_parts():
    """[Part] of CBBE's (3BA's) base body + hands / feet: the body female vanilla outfits are moved onto in the first
    stage, and the body UBE Tailor (the female converter) reads 3BA outfits against."""
    t = env.cbbe_body_template()
    if not t:
        raise MissingReference("CBBE's body BodySlide files were not found. Install CBBE 3BA (or CBBE SE) with its "
                               "BodySlide files in MO2 and enable it.")
    name, osp, set_name, shape = t
    parts = [p for p in load_set(osp, set_name, shape or None) if p.key in ("body", "hands", "feet")]
    if not any(p.key == "body" for p in parts):
        raise MissingReference(f"'{name}' has no CBBE body shape")

    def cands(key):
        rx = env.FAMILY_RX["cbbe"]
        c = [t for t in env.all_templates() if rx.search(t[0]) and key[:4] in t[0].lower()
             and not env.CONVERT_RX.match(t[0])]
        return c + env.body_sets_named("femalehands" if key == "hands" else "femalefeet", "cbbe")
    return _add_extremities(parts, cands, "cbbe")


def target_parts(family):
    """Base body (+ hands / feet) of a stage-1 target family: 'himbo' or 'cbbe'."""
    return himbo_parts() if family == "himbo" else cbbe_parts()


def template_parts(t):
    """[Part] (body / hands / feet) of a conversion reference template."""
    _name, osp, set_name, shape = t
    parts = [p for p in load_set(osp, set_name) if p.key in ("body", "hands", "feet")]
    if shape and any(p.shape == shape for p in parts):
        parts.sort(key=lambda p: 0 if p.shape == shape else 1)
    return parts
