# UBE Male Tailor - a HIMBO -> UBE fork of UBE Tailor (Copyright (C) 2026 Desertravel). GNU GPL v3 or later.
"""Create real UBE BodySlide projects for HIMBO armor, built on UBE's MALE body sets.

usage:
  python make_projects.py <mesh path without _0/_1.nif> ...        game mesh (loose or BSA) as source
  python make_projects.py --proj "<HIMBO BodySlide SliderSet name>"  a HIMBO project's zero-slider source nif

Per armor:
  * the armor's own (HIMBO) body shapes are found by their male skin texture; for each body part they covered the
    matching UBE male reference shape is added (body, hands, feet)
  * every armor shape (incl. SMP collision bodies) is carried from HIMBO onto UBE (ube_field: HIMBO fitted onto the
    UBE male body at the user's preset, expressed on UBE's base shape), so the armor sits on the MALE body once
    BodySlide applies the preset - UBE's zero-slider base is female-shaped, so it is never used as "the body"
  * all UBE male body/hands/feet sliders (UBE's and e.g. [LDD] Male Shape Shifters) are transferred to the armor
  * anti-clip against the user's UBE male preset at weight 0 AND 100: body and armor both get the preset's sliders,
    and every armor point that ends up inside the body is pushed out (linings that sit deep inside stay)
  * UBE bone weights, HDT-SMP safety, morph files (BODYTRI) as in UBE Tailor
  * a hidden zap removes the old HIMBO body shapes and the parts of the UBE body the author had cut away
  * the project builds to meshes\\!UBEM\\<the armor's own path>; UBE Male Tailor.esp points the male model (MOD2) of
    the UBE races' armor addons at it
  * files go to <output mod>\\CalienteTools\\BodySlide (env.OUT_MOD), group "UBE Male Auto Conversions"
"""
import os
import re
import shutil
import struct
import sys
import xml.etree.ElementTree as ET
from collections import OrderedDict
from xml.sax.saxutils import escape, quoteattr

import numpy as np

import bodytri
import smp_check
import ube_field
import ube_weights
from nif_patch import SseNif
import env
from nifly_env import NifFile, knn
from resolve_mesh import Resolver
from ube_project import add_refs

MOD = env.OUT_MOD                          # the output mod: projects, the merged patch
BS = os.path.join(MOD, "CalienteTools", "BodySlide") if MOD else None
GROUP = "UBE Male Auto Conversions"
SET_PREFIX = "UBE Male Auto - "
# male skin: HIMBO (and vanilla / SOS / SAM) bodies use the textures in actors\character\male (malebody_1, ...)
BODY_RX = re.compile(r"actors[\\/]character[\\/](male|himbo|sos|sam)[\\/]", re.I)
ZAP = "UBEMAuto_HideBody"
WORK = os.path.join(env.WORK, "src") if env.WORK else None   # copies of the source meshes
K = 8
UNKNOWN = object()    # a reference body's skin transform that could not be read: armor is then read as before (raw)
NECK_HALF_W = 8.0   # half width of the neck column that is never zapped (the throat under the jaw is ~4 wide)


def neck_column(verts, neck_z):
    """Mask of body vertices in the neck column above the shoulders: the body must always reach the head seam,
    or the throat under the jaw shows a hole (the source body's neck is shaped differently, so a surface-distance
    zap wrongly takes it away)."""
    v = np.asarray(verts)
    return (v[:, 2] >= neck_z) & (np.abs(v[:, 0]) <= NECK_HALF_W)
OSD_MAGIC = b"\x00DSO"   # BodySlide writes the uint32 'OSD\0' little-endian
# anti-clip at the preset: keep armor >= PRESET_GAP outside the body; armor deeper than CLIP_BAND inside the body
# (at the preset, weight 0) is meant to be there - a lining the body hides - and stays
PRESET_GAP, CLIP_BAND = 0.2, 1.5
PRESET_ROUNDS = 2
ZAP_SURFACE = 0.5   # hands/feet: hide UBE verts farther than this from the old part's surface
BODY_ZAP = 1.2      # body: the same, a little looser (the old torso is matched less exactly than hands / feet)
HEAD_SLOTS = {30, 31, 41, 42, 43, 130, 131, 141, 142, 143}   # always head pieces: never converted
# 44 face, 45 neck, 47 back, 55 face (alt): many mods put body pieces here too (chest plates, pauldrons, leg
# armor, loincloths), so these are judged by the mesh: only a piece that stays above the neck is skipped.
NECK_Z = 108.0      # the male skeleton is a little taller than the female one
# Version of the conversion method. RAISE IT whenever a change here (or in ube_field / ube_weights / nif_patch)
# changes what a converted project looks like: projects made with an older version are listed as outdated.
#   1 = 2026-11-27: first HIMBO -> UBE male version
#   2 = 2026-11-28: armor without a HIMBO BodySlide project is moved onto HIMBO first (stage 1), then onto UBE;
#       before, its vanilla / SAM body was read as if it were HIMBO's
#   3 = 2026-11-28: stage 1 follows the HIMBO refit guide: skin transforms read (no floating meshes), _0 mesh as
#       source, pre-fit push out of the source body, Dress / Cloak refit references for robes and cloaks
#   4 = 2026-11-29: stage 1 reads the armor's ORIGINAL mesh (never one BodySlide built over it) and HIMBO's own
#       'Convert: Vanilla to HIMBO' reference (its lower-case 'sourcefile' templates were never read before)
#   5 = 2026-12-18: from UBE Tailor 0.9.5: one-bone pieces (rings, amulets) keep their author's weights, metal shapes
#       (shine map) move as solid parts with the body sliders and get steady weights, the old body loses its shader
#       (BodySlide 6's Fix Clipping fits to the UBE body), Skyrim LE meshes are ported to SE in the work folder.
#       tailor_core.settle_method() marks older projects without metal / one-bone shapes as unchanged, once.
METHOD = 5
FEMALE_BODY_RX = re.compile(r"actors[\\/]character[\\/](female|cbbe|3ba|uunp|bhunp)[\\/]", re.I)


class Target:
    """What a project is built on and where it goes. UBE = the UBE male body (stage 2, the converter's main job);
    HIMBO / CBBE = stage 1: armor made for another body (vanilla, SOS, SAM) gets a real HIMBO (CBBE) BodySlide
    project first, which builds to the armor's own mesh path, and is then converted to UBE from that project."""

    def __init__(self, family, group, set_prefix, mesh_prefix, zap, body_rx, neck_z, need_preset):
        self.family, self.group, self.set_prefix, self.mesh_prefix = family, group, set_prefix, mesh_prefix
        self.zap, self.body_rx, self.neck_z, self.need_preset = zap, body_rx, neck_z, need_preset


UBE = Target("ube", GROUP, SET_PREFIX, env.MESH_PREFIX, ZAP, BODY_RX, NECK_Z, True)
HIMBO = Target("himbo", "HIMBO Auto Conversions", "HIMBO Auto - ", "", "HIMBOAuto_HideBody", BODY_RX, NECK_Z, False)
CBBE = Target("cbbe", "CBBE Auto Conversions", "CBBE Auto - ", "", "CBBEAuto_HideBody", FEMALE_BODY_RX, 102.0,
              False)
TARGETS = {"ube": UBE, "himbo": HIMBO, "cbbe": CBBE}


def stage_label(family):
    return f"already {family.upper()}-shaped"


class HeadPiece(Exception):
    """The mesh sits on the head only (helmet, mask, hair): it needs no UBE version."""


class OldrimMesh(Exception):
    """The mod ships the mesh in the old Skyrim LE format, which this converter (and often SE itself) cannot use."""


class NativeUbe(Exception):
    """The mesh already carries the UBE body: nothing to convert."""


class NoPreset(Exception):
    """No UBE male preset picked: UBE's zero-slider base is female-shaped, so there is no male body to fit to."""


class PresetProblem(NoPreset):
    """The preset cannot give the male body: it uses sliders UBE's male sets do not have, or it moves nothing."""


MIN_PRESET_MOVE = 0.5      # a male preset moves UBE's base body by several units; less than this is no male body


def check_preset(refs, pv):
    """Can this preset give a male body to fit to? Raises PresetProblem when it cannot; returns notes (strings)
    for things that do not stop a conversion. Two failures seen in practice:
      * the preset sets [LDD] Male Shape Shifters sliders that the UBE male projects do not have (the .osd was never
        imported, or a UBE update replaced the projects): the sliders do nothing and the armor would be fitted to
        UBE's female base shape - and graded against it, so the grade looks fine;
      * the preset hardly moves UBE's base body (e.g. Zeroed Sliders picked in the converter)."""
    known = {name for r in refs for name in r.sliders}
    used = [n for n, vals in pv.items() if any(float(v or 0) for v in vals.values())]
    missing = sorted(n for n in used if n not in known)
    ldd = [n for n in missing if n.lower().startswith("[ldd]")]
    if ldd:
        raise PresetProblem(
            f"the preset uses {len(ldd)} [LDD] Male Shape Shifters slider(s) that UBE's male body does not have "
            f"({', '.join(ldd[:3])}). Import '[LDD] UBE 2.0 Male Shape Shifters.osd' into the projects "
            "'UBE SE 2.0 Release Body Male', '... Hands Male' and '... Feet Male' in Outfit Studio (Slider > Import > "
            "Import OSD, Merge Sliders, Save Project), then convert again. Converting now would fit the armor to "
            "UBE's female base shape.")
    body = next((r for r in refs if r.key == "body"), None)
    if body is not None:
        moved = max(float(np.linalg.norm(ube_field.at_preset(body, pv, size) - body.verts, axis=1).max())
                    for size in ("small", "big"))
        if moved < MIN_PRESET_MOVE:
            raise PresetProblem(
                f"the preset barely changes UBE's base body (at most {moved:.2f} units), and that base is "
                "female-shaped - there is no male body to fit to. Pick your UBE male preset here (e.g. 'UBE Male - "
                "Graves'); '-Zeroed Sliders-' is only for BodySlide's Batch Build.")
    notes = []
    if missing:
        notes.append(f"Note: the preset sets {len(missing)} slider(s) UBE's male body / hands / feet do not have "
                     f"({', '.join(missing[:3])}{'...' if len(missing) > 3 else ''}) - ignored for the fit "
                     "(e.g. sliders of UBE's separate SOS set).")
    return notes


def smp_falling(nif_path, resolver):
    """{(shape, bone)} that the armor's HDT-SMP XML would let fall (empty: no SMP / XML not found / none)."""
    try:
        r = smp_check.check_nif(nif_path, resolver)
    except Exception:
        return set()
    return set(r[1]) if r and r[1] else set()


def _one_bone(shape):
    """True when every point of a skinned shape hangs fully on one and the same bone."""
    try:
        bw = shape.bone_weights
    except Exception:
        return False
    if not bw or len(bw) != 1:
        return False
    lst = next(iter(bw.values()))
    return len({i for i, w in lst if w > 0.999}) == len(shape.verts)


# Metal and the body sliders: fully solid plates stop bending but no longer grow with the body (on 123 TEWOBA pieces
# at 4 presets the outfit points inside the body went 5,110 -> 64,086). Smoothing the motion keeps the growth and
# drops the fine relief (muscles, veins); these values took 52% of the relief off the steel after Fix clipping for
# 550 -> 746 points inside the body and 2,332 -> 3,091 skin points through it (the rest of the clipping is hidden).
RIGID_SIZE = 3.0     # a metal part up to this size moves as one solid piece with the body sliders (studs, rivets)
RIGID_SMOOTH = 4     # a bigger one follows them smoothed this many rounds: it grows with the body, without relief


def _metal(shape):
    """A shape with an environment (shine) map is metal in Skyrim: steel, iron, dwarven, ebony plate, buckles..."""
    t = shape.textures
    return bool(t.get("EnvMap") or t.get("EnvMask"))


def neighbours(nv, F):
    """Per point the points it shares a triangle with (index array padded with -1)."""
    e = np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    e = np.unique(np.vstack([e, e[:, ::-1]]), axis=0)
    counts = np.bincount(e[:, 0], minlength=nv)
    out = -np.ones((nv, max(int(counts.max()) if len(counts) else 1, 1)), dtype=np.int64)
    starts = np.cumsum(counts) - counts
    out[e[:, 0], np.arange(len(e)) - starts[e[:, 0]]] = e[:, 1]
    return out


def solid_parts(P, F):
    """The connected parts of a metal shape: [(point indices, "solid" or "smooth", local neighbours)]. Steel must
    not bend like cloth with the body sliders (a muscle preset would give plates abs and veins): a small part moves
    as one piece (rotation, shift, even scale), a big one follows a smoothed version of the motion."""
    nbr = neighbours(len(P), F) if len(F) else -np.ones((len(P), 1), dtype=np.int64)
    lab = -np.ones(len(P), dtype=np.int64)
    out = []
    for start in range(len(P)):
        if lab[start] >= 0:
            continue
        stack, comp = [start], []
        lab[start] = len(out)
        while stack:
            v = stack.pop()
            comp.append(v)
            for w in nbr[v]:
                if w >= 0 and lab[w] < 0:
                    lab[w] = len(out)
                    stack.append(w)
        idx = np.array(sorted(comp), dtype=np.int64)
        if len(idx) < 4:
            out.append((idx, "skip", None))
            continue
        size = float(np.linalg.norm(P[idx].max(0) - P[idx].min(0)))
        loc = {g: i for i, g in enumerate(idx)}
        ln = np.array([[loc.get(w, -1) if w >= 0 else -1 for w in nbr[g]] for g in idx], dtype=np.int64)
        out.append((idx, "solid" if size <= RIGID_SIZE else "smooth", ln))
    return [p for p in out if p[1] != "skip"]


def _similar(P, Q):
    """Q's best fit by P moved as one piece (rotation, shift, uniform scale)."""
    mp_, mq = P.mean(0), Q.mean(0)
    A, B = P - mp_, Q - mq
    U, S, Vt = np.linalg.svd(A.T @ B)
    D = np.diag([1.0, 1.0, np.sign(np.linalg.det(U @ Vt)) or 1.0])
    R = (U @ D @ Vt).T
    s = float((S * np.diag(D)).sum() / max((A * A).sum(), 1e-12))
    return s * A @ R.T + mq


def _smooth(D, nbr, rounds):
    for _ in range(rounds):
        m = np.where(nbr >= 0, 1.0, 0.0)
        avg = (D[np.maximum(nbr, 0)] * m[..., None]).sum(1) / np.maximum(m.sum(1), 1)[:, None]
        D = 0.5 * D + 0.5 * avg
    return D


def rigidify(P, diff, parts):
    """A metal shape's slider data (diff at rest points P) made solid per part (solid_parts)."""
    if not parts:
        return diff
    out = diff.copy()
    for idx, mode, ln in parts:
        if mode == "solid":
            out[idx] = _similar(P[idx], P[idx] + diff[idx]) - P[idx]
        else:
            out[idx] = _smooth(diff[idx], ln, RIGID_SMOOTH)
    return out


def lowest_point(nif_path, rxf=UNKNOWN):
    """Lowest z of all shapes of a nif, in the reference body's space (rxf; raw skin space when unknown)."""
    n = SseNif(nif_path)
    try:
        xfs = {s.name: skin_xf(s) for s in NifFile(nif_path).shapes}
    except Exception:
        xfs = {}
    zs = []
    for s in n.shapes:
        p = n.positions(s)
        if len(p):
            zs.append(float((to_ref(p, xfs.get(s["name"]), rxf) if s["skinned"] else n.to_global(s, p))[:, 2].min()))
    return min(zs) if zs else None


def load_refs():
    """[body_refs.Part] of UBE's male body / hands / feet."""
    return ube_field.parts()


def write_osd(path, entries):
    with open(path, "wb") as f:
        f.write(OSD_MAGIC + struct.pack("<II", 1, len(entries)))
        for name, idx, diff in entries:
            nb = name.encode("utf-8")
            f.write(struct.pack("<B", len(nb)) + nb + struct.pack("<H", len(idx)))
            rec = np.zeros(len(idx), dtype=np.dtype([("i", "<u2"), ("d", "<f4", 3)]))
            rec["i"], rec["d"] = idx, diff
            f.write(rec.tobytes())


def safe(s):
    return re.sub(r"[^A-Za-z0-9 _\-\[\]\(\)\.]", "_", s)


def set_name_of(base, target=None):
    return (target or UBE).set_prefix + base.replace("/", "\\").replace("\\", " - ")


def osp_path(base, target=None):
    """Where the project of a mesh base is written (exists once it was converted)."""
    return os.path.join(BS, "SliderSets", safe(set_name_of(base, target)) + ".osp")


def shape_nif(base, target=None):
    """The project's source nif (the armor on the target body at zero sliders)."""
    sn = set_name_of(base, target)
    return os.path.join(BS, "ShapeData", safe(sn), safe(os.path.basename(base.replace("\\", "/"))) + ".nif")


# ------------------------------------------------------------------ inputs
def find_project(set_name):
    """(source nif, output rel path without _0/_1) of a BodySlide SliderSet in an enabled mod."""
    for d in env.bodyslide_dirs("SliderSets"):
        for f in os.listdir(d):
            if not f.lower().endswith(".osp"):
                continue
            try:
                root = ET.parse(os.path.join(d, f)).getroot()
            except ET.ParseError:
                continue
            for ss in root.iter("SliderSet"):
                if ss.get("name") != set_name:
                    continue
                folder = ss.findtext("DataFolder")
                src = os.path.join(os.path.dirname(d), "ShapeData", folder, ss.findtext("SourceFile"))
                out = ss.findtext("OutputPath").strip().replace("/", "\\")
                if out.lower().startswith("meshes\\"):
                    out = out[7:]
                return src, out.rstrip("\\") + "\\" + ss.findtext("OutputFile").strip()
    raise KeyError(f"BodySlide project not found: {set_name}")


# ------------------------------------------------------------------ preset (the male body the user really builds)
def slider_value(attrs, pv, size):
    """Slider value 0..100 at the preset (BodySlide's own default when the preset does not set it), inverted
    sliders turned around the way BodySlide applies them."""
    v = pv.get(attrs.get("name"), {}).get(size, float(attrs.get(size, 0) or 0))
    return 100 - v if attrs.get("invert") == "true" else v


def surface(verts_list, tris_list):
    SV, SF, off = [], [], 0
    for v, f in zip(verts_list, tris_list):
        SV.append(v); SF.append(f + off); off += len(v)
    SV, SF = np.vstack(SV), np.vstack(SF)
    FN = np.cross(SV[SF[:, 1]] - SV[SF[:, 0]], SV[SF[:, 2]] - SV[SF[:, 0]])
    FN /= np.linalg.norm(FN, axis=1, keepdims=True) + 1e-12
    return SV, SF, FN


def body_surface(refs, pv, w):
    """UBE male body + hands + feet at the preset (weight w: 0 = small, 1 = big) as one surface with face normals."""
    size = "big" if w else "small"
    return surface([ube_field.at_preset(r, pv, size) for r in refs], [r.tris for r in refs])


def preset_values(name):
    """{slider: {small: v, big: v}} of a BodySlide preset."""
    if not name:
        raise NoPreset("pick your UBE male preset first (the male body comes from it)")
    for d in env.bodyslide_dirs("SliderPresets"):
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
    raise KeyError(f"BodySlide preset not found: {name}")


# ------------------------------------------------------------------ anti-clip
def signed_depth(P, V, F, FN):
    """(signed distance to the surface (negative = inside), closest-face normal, side clear) per point."""
    tri, bary, dist = ube_field.project(P, V, F)
    q = ube_field.interp(V, F, tri, bary)
    n = FN[tri]
    dot = ((P - q) * n).sum(1)
    clear = (np.abs(dot) >= 0.6 * dist) | (dist < 0.02)   # near openings (neck, wrists, ankles) the side is unclear
    return np.sign(dot) * dist, n, clear


def push_out(P, V, F, FN, gap=PRESET_GAP, k=8, lining=None):
    """Displacement that moves armor points lying inside (or closer than `gap` to) the body surface out to `gap`,
    spread to neighbours so no creases form. Points flagged in `lining` are left alone."""
    sd, n, clear = signed_depth(P, V, F, FN)
    skip = lining if lining is not None else np.zeros(len(P), dtype=bool)
    need = np.where((sd < gap) & ~skip & clear, gap - sd, 0.0)
    if not need.any():
        return np.zeros_like(P)
    _d, I = knn(P, P, min(k, len(P)))
    push = np.maximum(need, need[I].mean(1))
    push[skip] = 0.0
    return n * push[:, None]


def at_preset(C, n, transfers, sliders, pv, size):
    """Armor shape `n` (base positions C) with the preset's slider values applied."""
    P = C.copy()
    for name, per_shape in transfers.items():
        D = per_shape.get(n)
        if D is not None:
            val = slider_value(sliders[name], pv, size)
            if val:
                P += val / 100.0 * D
    return P


def preset_push(conformed, transfers, sliders, surfaces, pv, gap=PRESET_GAP):
    """{shape: displacement} that keeps every armor shape outside the male body AT THE PRESET, for both weights.
    Linings are judged once, at weight 0: deeper than CLIP_BAND inside there means meant to be inside; any other
    point is pushed out however deep a weight made it sink. The push found at the preset is applied to the base
    shape: BodySlide adds the same slider diffs on top of it, so the built armor keeps the gap. Of the two weights
    the larger push wins."""
    out = {}
    for n, C in conformed.items():
        sd0, _n0, clear0 = signed_depth(at_preset(C, n, transfers, sliders, pv, "small"), *surfaces[0])
        lining = (sd0 <= -CLIP_BAND) & clear0
        best = np.zeros_like(C)
        for w, (SV, SF, SN) in surfaces.items():
            P = at_preset(C, n, transfers, sliders, pv, "big" if w else "small")
            p = push_out(P, SV, SF, SN, gap=gap, lining=lining)
            bigger = (p ** 2).sum(1) > (best ** 2).sum(1)
            best[bigger] = p[bigger]
        out[n] = best
    return out


def transfer_sliders(conformed, refs, sliders, outfit):
    """{slider: {shape: dense (n,3) diff}} - every UBE male slider moved onto the armor shapes (IDW of the k nearest
    reference vertices, over body + hands + feet together)."""
    U = np.vstack([r.verts for r in refs])
    near = {}
    for n in outfit:
        d, I = knn(U, conformed[n], K)
        w = 1.0 / (d ** 2 + 1e-4)
        near[n] = (I, w / w.sum(1, keepdims=True))
    out = {}
    for name, attrs in sliders.items():
        if attrs.get("uv") == "true" or attrs.get("zap") == "true":
            continue
        parts = []
        for r in refs:
            dn = r.sliders.get(name, (None, None))[1]
            parts.append(r.osd[dn] if dn and dn in r.osd else np.zeros_like(r.verts))
        D = np.vstack(parts)
        if not np.abs(D).max() > 0:
            continue
        per = {}
        for n in outfit:
            I, w = near[n]
            diff = (D[I] * w[..., None]).sum(1)
            if np.abs(diff).max() > 1e-3:
                per[n] = diff
        if per:
            out[name] = per
    return out


# ------------------------------------------------------------------ skin space (the guide's coordinates fix)
FLOAT_GAP = 3.0       # stage 1: the armor's own body this far off every source body = suspicious (floating) mesh


def skin_xf(shape, missing=None):
    """(R 3x3, t 3, scale) of a pynifly shape's global-to-skin transform; `missing` when it has none / is
    unreadable (None = read as identity)."""
    try:
        xf = shape.global_to_skin
        R = np.array([xf.rotation[i][:] for i in range(3)], dtype=np.float64)
        t = np.array(xf.translation[:], dtype=np.float64)
        s = float(xf.scale)
    except Exception:
        return missing
    if not np.isfinite(R).all() or not np.isfinite(t).all() or not s:
        return missing
    return R, t, s


def is_identity(xf):
    if xf is None:
        return True
    R, t, s = xf
    return np.allclose(R, np.eye(3), atol=1e-5) and np.allclose(t, 0, atol=1e-4) and abs(s - 1) < 1e-5


def skin_to_global(P, xf):
    """Skin-space vertices -> skeleton (global) space. skin = s * R @ g + t  =>  g = R^T (skin - t) / s."""
    if is_identity(xf):
        return P
    R, t, s = xf
    return (P - t) @ R / s


def global_to_skin_delta(D, xf):
    """A global-space displacement expressed in the shape's skin space."""
    if is_identity(xf):
        return D
    R, _t, s = xf
    return s * (D @ R.T)


def global_to_skin(G, xf):
    if is_identity(xf):
        return G
    R, t, s = xf
    return s * (G @ R.T) + t


def same_xf(a, b):
    if a is UNKNOWN or b is UNKNOWN:
        return True
    if is_identity(a) and is_identity(b):
        return True
    if a is None or b is None:
        return False
    return np.allclose(a[0], b[0], atol=1e-5) and np.allclose(a[1], b[1], atol=1e-4) and abs(a[2] - b[2]) < 1e-5


def to_ref(P, xa, xr):
    """Armor skin-space vertices -> the reference body's skin space (through skeleton space). Unchanged when the
    armor and the reference share one skin transform (every Outfit Studio project), so armor that already
    converted well is read exactly as before - and unchanged when the reference's transform is unknown."""
    if xr is UNKNOWN or same_xf(xa, xr):
        return P
    return global_to_skin(skin_to_global(P, xa), xr)


def from_ref_delta(D, xa, xr):
    """A displacement in the reference's skin space -> the armor shape's skin space."""
    if xr is UNKNOWN or same_xf(xa, xr):
        return D
    if not is_identity(xr):
        R, _t, s = xr
        D = D @ R / s
    return global_to_skin_delta(D, xa)


def space_check(raw, moved, body):
    """(use the skin transform?, raw gap, transformed gap): the transform is used only when it brings the shapes
    clearly closer to the reference body. Some meshes carry a stale skin transform while their vertices already sit
    on the body (Outfit Studio's 'recalculate' case) - those stay exactly as they were read before."""
    if body is None or not len(raw):
        return True, None, None
    idx = np.linspace(0, len(raw) - 1, min(len(raw), 3000)).astype(np.int64)
    d_raw = float(np.median(ube_field.project(raw[idx], body.verts, body.tris)[2]))
    d_x = float(np.median(ube_field.project(moved[idx], body.verts, body.tris)[2]))
    return d_x < 0.7 * d_raw, d_raw, d_x


def body_part(refs):
    return next((r for r in refs if getattr(r, "key", "") == "body"), None)


_REF_XF = {}
_HIMBO = []


def himbo_refs():
    """HIMBO's base body parts (the space the HIMBO -> UBE field is made in), read once per process."""
    if not _HIMBO:
        try:
            _HIMBO.extend(ube_field.sources())
        except Exception:
            pass
    return _HIMBO


def ref_xf(refs):
    """Skin transform of the target body's main reference shape (None = identity, UNKNOWN = not readable)."""
    body = next((r for r in refs if r.key == "body"), refs[0] if refs else None)
    if body is None:
        return UNKNOWN
    key = (body.nif, body.shape)
    if key not in _REF_XF:
        try:
            _REF_XF[key] = skin_xf(NifFile(body.nif).shape_dict[body.shape], UNKNOWN)
        except Exception:
            _REF_XF[key] = UNKNOWN
    return _REF_XF[key]


# ------------------------------------------------------------------ stage 1: which weight to convert from
def _body_points(path, ref_names, target, xr=None):
    """(points of the armor's own body in global space, shape names) of a mesh; raises NativeTarget like
    make_project does."""
    n = NifFile(path)
    info = {s.name: ((s.textures.get("Diffuse", "") or ""), {p.id for p in s.partitions}) for s in n.shapes}
    bodies = old_bodies(info, ref_names, target)
    pts = [to_ref(np.array(s.verts, dtype=np.float64), skin_xf(s), xr)
           for s in n.shapes if s.name in bodies
           and "etc" not in info[s.name][0].lower() and len(s.verts)]
    return (np.vstack(pts) if pts else np.zeros((0, 3))), {s.name for s in n.shapes}


def pick_weight(src, sources, ref_names, target, log=print, xr=None):
    """Stage 1, armor read from a game mesh: the _0 or the _1 mesh. The HIMBO refit guide converts from _0
    ('Don't use _1 unless you know what you're doing'); _1 is kept only when its body matches a source body clearly
    better, or when no untouched _0 is there (a _0 whose shapes differ from _1's is a mesh BodySlide built)."""
    if not re.search(r"_1\.nif$", src, re.I):
        return src
    src0 = src[:-6] + "_0.nif"
    if not os.path.isfile(src0):
        return src
    import stage_field
    try:
        E1, names1 = _body_points(src, ref_names, target, xr)
        E0, names0 = _body_points(src0, ref_names, target, xr)
    except NativeUbe:
        return src
    except Exception as e:                      # unreadable _0: stay with _1
        log(f"   weight: _0 mesh unreadable ({e}), using _1")
        return src
    if names0 != names1:
        log("   weight: _0 mesh is not the original (different shapes), using _1")
        return src
    if not len(E0) or not len(E1):
        log("   weight: converting from the _0 mesh (refit guide)")
        return src0
    g0 = stage_field.best_gap(sources, E0)[0]
    g1 = stage_field.best_gap(sources, E1)[0]
    if g1 < 0.5 * g0:
        log(f"   weight: the _1 mesh matches the source body better (gap {g1:.2f} vs {g0:.2f}), using _1")
        return src
    log(f"   weight: converting from the _0 mesh (gap {g0:.2f}, _1 {g1:.2f})")
    return src0


# ------------------------------------------------------------------ stage 1: the body's Dress / Cloak refit references
# per body family: kind of piece -> (label for the log, regex on the reference template's name). HIMBO ships Dress A
# (cone), Dress B (hourglass) and Cloak refits; CBBE 3BA's skirt / loincloth / cape references are its 'Curtain' ones.
REFITS = {
    "himbo": {"cloak": ("Refit: HIMBO Cloak", r"^\s*refit\s*:\s*himbo\s+cloak"),
              "dress_a": ("Refit: HIMBO Dress A", r"^\s*refit\s*:\s*himbo\s+dress\s*a\b"),
              "dress_b": ("Refit: HIMBO Dress B", r"^\s*refit\s*:\s*himbo\s+dress\s*b\b")},
    "cbbe": {k: ("CBBE / 3BA Curtain", r"^(?!\s*convert).*(3ba|cbbe).*curtain|^(?!\s*convert).*curtain.*(3ba|cbbe)")
             for k in ("cloak", "dress_a", "dress_b")},
}
_REFIT = {}


def refit_name(kind, family="himbo"):
    return REFITS[family][kind][0]


def refit_parts(kind, family="himbo"):
    """[Part] of the body family's refit reference for a kind of piece, [] when not installed (cached; 3BA first)."""
    key = (family, kind)
    if key not in _REFIT:
        try:
            import body_refs as refs_mod
        except ImportError:                      # the female AIO keeps its stage-1 reference reader in s1_refs
            import s1_refs as refs_mod
        rx = re.compile(REFITS[family][kind][1], re.I)
        hits = [t for t in env.all_templates() if rx.search(t[0])]
        hits.sort(key=lambda t: (not re.search(r"3ba", t[0], re.I), len(t[0])))
        parts_ = []
        if hits:
            try:
                parts_ = refs_mod.template_parts(hits[0])
            except Exception:
                parts_ = []
        _REFIT[key] = [p for p in parts_ if p.key == "body"]
    return _REFIT[key]


def body_landmarks(B):
    """(crotch height, half distance between the legs' centres, hip width) of a body (vertices, skeleton space:
    x right, y forward, z up)."""
    z0, z1 = float(B[:, 2].min()), float(B[:, 2].max())
    h = z1 - z0
    crotch = z0 + 0.45 * h
    for z in np.arange(z0 + 0.6 * h, z0 + 0.2 * h, -0.5):     # top down: the first band with no body near x = 0
        band = B[np.abs(B[:, 2] - z) < 0.5]
        if len(band) and np.abs(band[:, 0]).min() > 0.5:
            crotch = float(z)
            break
    legs = B[(B[:, 2] < crotch - 4) & (B[:, 2] > crotch - 14)]
    leg_x = float(np.median(np.abs(legs[:, 0]))) if len(legs) else 0.1 * h
    hips = B[(B[:, 2] >= crotch) & (B[:, 2] <= crotch + 10)]
    hip_w = float(np.ptp(hips[:, 0])) if len(hips) else 0.3 * h
    return crotch, leg_x, hip_w


def classify_shapes(conformed, refs):
    """{shape: 'cloak' / 'dress_a' / 'dress_b' / None} of armor shapes already on the target body. A dress / robe
    covers the gap between the legs below the crotch (cone-shaped A when its hem flares wider than the hips,
    hourglass B otherwise); a cloak hangs behind the back."""
    body = [r for r in refs if r.key == "body"]
    if not body:
        return {}
    B = body[0].verts
    BV, BF = body[0].verts, body[0].tris
    crotch, leg_x, hip_w = body_landmarks(B)
    out = {}
    for n, V in conformed.items():
        out[n] = None
        if len(V) < 30 or np.ptp(V[:, 2]) < 15:
            continue
        # cloak: most of the piece behind the body, hanging past the waist
        zb = np.clip(((V[:, 2] - B[:, 2].min()) // 5).astype(int), 0, None)
        bz = np.clip(((B[:, 2] - B[:, 2].min()) // 5).astype(int), 0, None)
        back = np.full(zb.max() + 1, np.inf)
        for k in np.unique(bz):
            if k <= zb.max():
                back[k] = B[bz == k, 1].min()
        behind = V[:, 1] < back[zb] - 0.5
        if behind.mean() >= 0.55 and V[:, 2].min() < crotch - 5 and np.ptp(V[:, 2]) >= 30:   # not a quiver
            out[n] = "cloak"
            continue
        low = V[V[:, 2] < crotch - 3]
        if len(low) < 0.15 * len(V):
            continue
        dist = ube_field.project(low, BV, BF)[2]
        if (dist <= 1.0).mean() > 0.5:          # most of it hugs the legs: pants / greaves (a loincloth flap on
            continue                            # them must not turn the legs into a curtain)
        between = (np.abs(low[:, 0]) < 0.6 * leg_x) & (dist > 1.0)
        if between.mean() < 0.15:
            continue
        hem = V[V[:, 2] <= np.percentile(V[:, 2], 10)]
        out[n] = "dress_a" if np.ptp(hem[:, 0]) > 1.25 * hip_w else "dress_b"
    return out


def group_kinds(kinds):
    out = {}
    for n, k in kinds.items():
        if k:
            out.setdefault(k, []).append(n)
    return out


# ------------------------------------------------------------------ project
class NativeTarget(NativeUbe):
    """Stage 1: the mesh already carries the target body (HIMBO / CBBE) itself."""


def old_bodies(info, ref_shape_names, target=None):
    """Names of the armor's own skin shapes, by skin texture. A shape of the target body means the mesh is native."""
    target = target or UBE
    if any(n in ref_shape_names for n in info):
        if target is UBE:
            raise NativeUbe("the mesh already has the UBE body: nothing to convert")
        raise NativeTarget(f"the mesh already has the {target.family.upper()} body")
    return {n for n, (t, _p) in info.items() if target.body_rx.search(t.replace("/", "\\")) or "himbo" in n.lower()
            or (target is CBBE and re.search(r"cbbe|3ba", n, re.I))}


def make_project(base, src, ref, refs, resolver, log=print, slots=None, pv=None, target=None):
    """Write one project (see _make_project). A conversion that fails part-way would leave a new .nif next to the old
    .osd / .osp - a mismatched project that crashes BodySlide's Batch Build - so the piece's previous project files
    are kept aside and put back when it fails (a piece converted for the first time leaves nothing behind)."""
    b = base.replace("/", "\\")
    nif = shape_nif(b, target)
    keep = [nif, os.path.splitext(nif)[0] + ".osd", osp_path(b, target)] if BS else []
    saved = {}
    # a project left half-written by an older version (its .nif written well after its .osd) is no project to keep
    broken = len(keep) > 1 and os.path.isfile(keep[0]) and os.path.isfile(keep[1]) and \
        os.path.getmtime(keep[0]) - os.path.getmtime(keep[1]) > 120
    for f in keep:
        if os.path.isfile(f) and not broken:
            saved[f] = f + ".keep"
            shutil.copy2(f, saved[f])
    try:
        return _make_project(base, src, ref, refs, resolver, log=log, slots=slots, pv=pv, target=target)
    except BaseException:
        for f in keep:
            try:
                if f in saved:
                    os.replace(saved[f], f)
                elif os.path.isfile(f):
                    os.remove(f)
            except OSError:
                pass
        raise
    finally:
        for b in saved.values():
            try:
                os.remove(b)
            except OSError:
                pass


def _make_project(base, src, ref, refs, resolver, log=print, slots=None, pv=None, target=None):
    """Write the BodySlide project of one armor mesh on the target body (default: UBE male, from HIMBO armor).
    ref = ube_field.load_cache(pv) - or, for stage 1, the list stage_field.load_sources() gives: the source body
    that matches the armor's own body best is used; refs = the target body parts; pv = preset values (UBE: the
    user's UBE male preset, required; stage 1: optional, {} = the body's zero shape)."""
    target = target or UBE
    if target.need_preset and not pv:
        raise NoPreset("pick your UBE male preset first (the male body comes from it)")
    pv = pv or {}
    base = base.replace("/", "\\")
    if src is None:
        src = os.path.join(WORK, "meshes", base + "_1.nif")
        if not os.path.isfile(src):
            src = resolver.extract(base + "_1.nif", WORK)
        if not src:                                  # single-weight mesh (no _0/_1)
            src = os.path.join(WORK, "meshes", base + ".nif")
            if not os.path.isfile(src):
                src = resolver.extract(base + ".nif", WORK)
        if not src:
            raise FileNotFoundError(base)
    ported = False
    try:
        low = lowest_point(src)
    except ValueError as e:
        if "not Skyrim SE" not in str(e):
            raise
        # a Skyrim LE (Oldrim) mesh: port a copy to SE in the work folder (the mod's own file is never touched)
        import le_port
        se = os.path.join(WORK, "le_port", os.path.relpath(src, WORK) if src.startswith(WORK) else
                          os.path.basename(src))
        try:
            le_port.port(src, se)
            low = lowest_point(se)
        except Exception as e2:
            raise OldrimMesh(f"Skyrim LE (Oldrim) mesh that could not be ported to SE ({e2}) - port it with "
                             "Cathedral Assets Optimizer") from None
        src, ported = se, True
        log("   Skyrim LE mesh: ported a copy to SE in the work folder")
    head = low is not None and low >= target.neck_z      # head pieces are converted too (helms, veils, circlets)
    if head:
        log(f"   head piece (lowest point z={low:.0f}, above the neck): converting anyway")
    set_name = set_name_of(base, target)
    folder = safe(set_name)
    fname = safe(os.path.basename(base.replace("\\", "/")))
    shape_dir = os.path.join(BS, "ShapeData", folder)
    os.makedirs(shape_dir, exist_ok=True)
    nif_path = os.path.join(shape_dir, fname + ".nif")
    osd_name = fname + ".osd"

    ref_names = {r.shape for r in refs}
    if isinstance(ref, list) and target is not UBE:
        # stage 1 (HIMBO refit guide): convert from the _0 mesh - the weight HIMBO's 'Convert: Vanilla to HIMBO'
        # reference is made on - unless the _1 mesh clearly matches the reference better
        src = pick_weight(src, ref, ref_names, target, log, ref_xf(refs))
    src_nif = NifFile(src)
    info = {s.name: ((s.textures.get("Diffuse", "") or ""), {p.id for p in s.partitions}) for s in src_nif.shapes}
    g2s = {s.name: skin_xf(s) for s in src_nif.shapes}
    bodies = old_bodies(info, ref_names, target)
    covered = set().union(*[info[n][1] for n in bodies]) if bodies else set()
    use = [r for r in refs if r.partition in covered or (r.partitions & covered)]
    if bodies and not use:       # body shape without known partitions: decide by texture
        use = [r for r in refs if any(r.key[:4] in info[n][0].lower() for n in bodies)] or \
              [r for r in refs if r.key == "body"]
    add_refs(src, nif_path, use)

    nif = SseNif(nif_path)
    shapes = [s for s in nif.shapes if s["name"] not in ref_names]
    pos = {s["block"]: nif.positions(s) for s in shapes}
    # skinned shapes: vertices are stored in the shape's skin space; the skin's global-to-skin transform takes
    # them to the skeleton space the reference bodies are in (Outfit Studio's coordinates - meshes whose skin
    # transform was ignored were read off the body and "floated", which wrecked the fit)
    space_refs = refs if target is not UBE else himbo_refs()
    rxf = ref_xf(space_refs)
    moved_xf = [s["name"] for s in shapes if s["skinned"] and not same_xf(g2s.get(s["name"]), rxf)]
    if moved_xf:
        mv = [s for s in shapes if s["name"] in moved_xf]
        raw = np.vstack([pos[s["block"]] for s in mv])
        use_xf, d_raw, d_x = space_check(raw, np.vstack([to_ref(pos[s["block"]], g2s.get(s["name"]), rxf)
                                                         for s in mv]), body_part(space_refs))
        if not use_xf:
            log(f"   coordinates: skin transform of {len(moved_xf)} shape(s) ignored - the mesh already sits on the "
                f"body (gap {d_raw:.2f}, with the transform {d_x:.2f})")
            rxf, moved_xf = UNKNOWN, []
    gpos = {s["block"]: (to_ref(pos[s["block"]], g2s.get(s["name"]), rxf) if s["skinned"]
                         else nif.to_global(s, pos[s["block"]])) for s in shapes}
    if moved_xf and min(float(v[:, 2].min()) for v in gpos.values() if len(v)) >= target.neck_z:
        head = True                                       # above the neck once read through its skin transform
    skinned = {s["name"] for s in shapes if s["skinned"]}
    if moved_xf:
        log(f"   coordinates: {len(moved_xf)} shape(s) read through their skin transform, e.g. {moved_xf[0]}")
    tex_of = {n: t for n, (t, _p) in info.items()}
    parts_of = {n: p for n, (_t, p) in info.items()}
    main = [s for s in shapes if s["name"] in bodies and "etc" not in tex_of.get(s["name"], "").lower()]
    E = np.vstack([gpos[s["block"]] for s in main]) if main else np.zeros((0, 3))
    source = None
    if isinstance(ref, list):                   # stage 1: the body this armor was made on
        import stage_field
        source, ref = stage_field.choose(ref, E)
    field = ube_field.Field(ref, E, "b")
    if source is not None and field.body_fit is not None and field.body_fit.mean() > FLOAT_GAP:
        log(f"   WARNING: the armor's own body is {field.body_fit.mean():.1f} units off every source body - "
            f"check this piece in BodySlide (mesh may float)")

    # stage 1: armor that cuts into its own (source) body is pushed out of it first - what the guide does with
    # the brushes before conforming - so the conform does not carry the clipping over
    pre = {}
    if source is not None:
        SV, SF, SN = surface([ref["R"]], [ref["RF"]])
        for s in shapes:
            if s["name"] in bodies:
                continue
            P = gpos[s["block"]]
            sd, _n, clear = signed_depth(P, SV, SF, SN)
            p = push_out(P, SV, SF, SN, gap=PRESET_GAP, lining=(sd <= -CLIP_BAND) & clear)
            if np.abs(p).sum():
                pre[s["name"]] = p
        if pre:
            log(f"   pre-fit: pushed {sum(int((np.abs(p).sum(1) > 0).sum()) for p in pre.values())} point(s) "
                f"out of the source body before conforming")

    disp, conformed = {}, {}
    for s in shapes:
        P = gpos[s["block"]] + pre.get(s["name"], 0.0)
        d = field(P) + pre.get(s["name"], 0.0)
        disp[s["name"]] = d
        conformed[s["name"]] = gpos[s["block"]] + d

    # sliders: union of body, hands, feet; transferred from all parts together
    sliders = OrderedDict()
    for r in refs:
        for name, (attrs, _dn) in r.sliders.items():
            sliders.setdefault(name, attrs)
    outfit = [s["name"] for s in shapes if s["name"] not in bodies]
    transfers = transfer_sliders(conformed, refs, sliders, outfit)
    if target is not UBE and target.family in REFITS:
        # robes / dresses / cloaks take the body's sliders from its own Dress / Cloak / Curtain refit references,
        # not the plain body (a skirt following each leg on its own tears between the legs)
        kinds = classify_shapes({n: conformed[n] for n in outfit}, refs)
        for kind, names in group_kinds(kinds).items():
            parts_ = refit_parts(kind, target.family)
            if not parts_:
                log(f"   refit: {', '.join(names)} look like a {kind}, but the '{refit_name(kind, target.family)}' "
                    f"reference is not installed - used the body")
                continue
            extra = transfer_sliders(conformed, parts_, sliders, names)
            had = {k for k, v in transfers.items() if any(n in v for n in names)}
            if len(set(extra) & had) < 0.5 * max(len(had), 1):
                log(f"   refit: '{refit_name(kind, target.family)}' has too few of the body's sliders ({len(extra)} vs "
                    f"{len(had)}) - kept the body's for {', '.join(names)}")
                continue
            for sname in transfers:
                for n in names:
                    transfers[sname].pop(n, None)
            for sname, per in extra.items():
                transfers.setdefault(sname, {}).update(per)
            transfers = {k: v for k, v in transfers.items() if v}
            log(f"   refit: {', '.join(names)} -> '{refit_name(kind, target.family)}' sliders")

    # metal shapes (shine map): their parts move as solid pieces with the sliders and get steady weights - steel must
    # not take a muscle preset's abs and veins
    tris_of = {x.name: np.array(x.tris, dtype=np.int64) for x in src_nif.shapes}
    metal = {x.name for x in src_nif.shapes if _metal(x)} & set(outfit)
    solid = {n: solid_parts(conformed[n], tris_of[n]) for n in sorted(metal) if len(tris_of.get(n, ()))}
    solid = {n: p for n, p in solid.items() if p}
    if solid:
        for per in transfers.values():
            for n in list(per):
                if n in solid:
                    per[n] = rigidify(conformed[n], per[n], solid[n])
        n_s = sum(m == "solid" for p in solid.values() for _i, m, _l in p)
        n_m = sum(m == "smooth" for p in solid.values() for _i, m, _l in p)
        log(f"   metal: {len(solid)} shape(s), {n_s} solid part(s), {n_m} big smoothed part(s)")

    # anti-clip: the user's male preset at weight 0 and 100 - the body they really build and wear
    surfaces = {w: body_surface(refs, pv, w) for w in (0, 1)}
    pushed = set()
    for _round in range(PRESET_ROUNDS):
        pp = preset_push({n: conformed[n] for n in outfit}, transfers, sliders, surfaces, pv)
        moved = False
        for n, p in pp.items():
            hit = np.nonzero(np.abs(p).sum(1) > 0)[0]
            if not len(hit):
                continue
            moved = True
            pushed.update((n, int(i)) for i in hit)
            disp[n] = disp[n] + p
            conformed[n] = conformed[n] + p
        if not moved:
            break

    for s in shapes:
        d = disp[s["name"]]
        nif.set_positions(s, pos[s["block"]] + (from_ref_delta(d, g2s.get(s["name"]), rxf) if s["skinned"]
                                                else nif.to_local_delta(s, d)))
        if s["name"] in bodies:          # zapped anyway; without a shader BodySlide 6's Fix Clipping fits the armor
            nif.unshade(s)                # to the UBE body instead of this hidden old one
    nif.save(nif_path)

    # bone weights: copy the UBE body/hands/feet weights onto the conformed armor shapes
    with open(nif_path, "rb") as f:
        before_weights = f.read()
    # a shape its author tied 100% to one bone (a ring on a finger bone, an amulet on the neck...) is one solid piece:
    # it keeps that bone, or the skin weights would bend and stretch it with every finger move
    rigid = {x.name for x in src_nif.shapes if _one_bone(x)} - bodies
    if head:
        log("   weights: head piece - kept the author's bone weights (body weights would bend it with the neck)")
    else:
        if rigid:
            log(f"   weights: kept the author's one-bone weights on {', '.join(sorted(rigid))}")
        ube_weights.copy_weights(nif_path, [n for n in outfit if n not in rigid], refs, [r.verts for r in refs],
                                 log=log, solid={n: p for n, p in solid.items() if n not in rigid})
    # HDT-SMP safety net: a bone the physics XML does not declare falls to the floor and drags the skeleton with it.
    if smp_check.has_smp(nif_path):
        new = {(s, b) for s, b in smp_falling(nif_path, resolver) - smp_falling(src, resolver)
               if s not in ref_names}
        if new:
            with open(nif_path, "wb") as f:
                f.write(before_weights)
            log(f"   weights: kept the author's weights (HDT-SMP: {len(new)} bone(s) would have fallen, e.g. "
                f"{sorted(b for _s, b in new)[0]})")
    bodytri.neutralize_source(nif_path)       # the HIMBO BODYTRI would make RaceMenu / OBody read HIMBO morphs

    # zaps: the old body always; the UBE parts where the author had cut the old body away. Judged against the old
    # body's SURFACE (not its vertices), so sparse HIMBO areas never punch holes into the UBE skin.
    entries, zap_rows, hidden = [], [], {}
    for s in shapes:
        if s["name"] in bodies:
            idx = np.arange(s["nverts"])
            entries.append((s["name"] + target.zap, idx, np.tile([0.0, 1.0, 0.0], (len(idx), 1))))
            zap_rows.append((s["name"] + target.zap, s["name"]))
    for r in use:
        olds = [n for n in bodies if (parts_of.get(n, set()) & ({r.partition} | r.partitions)) and n in conformed]
        olds = olds or [s["name"] for s in main if s["name"] in conformed]
        olds = [n for n in olds if len(tris_of.get(n, ())) and len(conformed[n])]
        if olds:
            Vs, Fs, off = [], [], 0
            for n in olds:
                Vs.append(conformed[n]); Fs.append(tris_of[n] + off); off += len(conformed[n])
            _t, _b, ds = ube_field.project(r.verts, np.vstack(Vs), np.vstack(Fs))
            far = ds > (ZAP_SURFACE if r.key in ("feet", "hands") else BODY_ZAP)
            if r.key == "body":         # the neck under the jaw always stays: the head mesh ends there, a hole shows
                far &= ~neck_column(r.verts, target.neck_z)
            hide = np.nonzero(far)[0]
        else:
            hide = np.arange(len(r.verts))
        hidden[r.shape] = (len(hide), len(r.verts))
        if len(hide):
            entries.append((r.shape + target.zap, hide, np.tile([0.0, 1.0, 0.0], (len(hide), 1))))
            zap_rows.append((r.shape + target.zap, r.shape))

    data_for = {}
    for name in sliders:
        rows = []
        for r in use:
            if name in r.sliders and r.sliders[name][1] and name in r.data_text:
                rows.append((r.data_name.get(name) or r.sliders[name][1], r.shape, r.data_text[name]))
        for n, diff in transfers.get(name, {}).items():
            if n in skinned:                                # slider data lives in the shape's own skin space
                diff = from_ref_delta(diff, g2s.get(n), rxf)
            keep = np.nonzero(np.abs(diff).max(1) > 1e-5)[0]
            if len(keep):
                entries.append((n + name, keep, diff[keep]))
                rows.append((n + name, n, None))
        data_for[name] = rows
    write_osd(os.path.join(shape_dir, osd_name), entries)
    write_osp(set_name, folder, fname, osd_name, base, use, shapes, sliders, data_for, zap_rows, target)

    n_tr = sum(1 for rows in data_for.values() for r in rows if r[2] is None)
    fit = None if field.body_fit is None else round(float(field.body_fit.mean()), 3)
    log(f"== {set_name}: " + (f"made for {source}, " if source else "") +
        f"shapes {len(shapes)} (old body {sorted(bodies)}), {target.family.upper()} parts {[r.key for r in use]}, "
        f"hidden {hidden}, slider data {n_tr}, body fit {fit}, pushed out at preset {len(pushed)}"
        + (", PORTED from Skyrim LE to SE" if ported else ""))
    if source is not None:
        log(f"SOURCE: {source}")
    return set_name


def unshade_old_bodies(set_name, ref_names=None):
    """BodySlide 6's own Fix Clipping (the slider under Build) pushes the outfit out of the first skin-tinted shape
    in the built mesh, before the zaps take the hidden shapes out. In a converted piece that was the armor's old HIMBO
    body: hidden, without the body sliders, so BodySlide fitted the outfit to a body that is not there (and not in
    UBE shape). Old bodies are fully zapped and never shown, so they lose their shader here (as SMP proxies do) and
    BodySlide takes the UBE body. Returns how many shapes changed (conversions from now on do it themselves)."""
    ss = ET.parse(os.path.join(BS, "SliderSets", safe(set_name) + ".osp")).getroot().find("SliderSet")
    folder = os.path.join(BS, "ShapeData", ss.findtext("DataFolder"))
    nif_path = os.path.join(folder, ss.findtext("SourceFile"))
    osd = os.path.join(folder, ss.findtext("SourceFile")[:-4] + ".osd")
    if not (os.path.isfile(nif_path) and os.path.isfile(osd)):
        return 0
    with open(osd, "rb") as f:
        head = f.read()
    if ZAP.encode() not in head:
        return 0
    import tailor_core as tc
    zaps = {k[:-len(ZAP)]: len(v[0]) for k, v in tc._osd_sparse(osd).items() if k.endswith(ZAP)}
    refs = ref_names or {r.shape for r in load_refs()}
    nif = SseNif(nif_path)
    n = 0
    for sh in nif.shapes:
        if (sh["name"] in zaps and sh["name"] not in refs and zaps[sh["name"]] >= sh["nverts"]
                and struct.unpack_from("<2i", nif.buf, sh["props_ofs"]) != (-1, -1)):
            nif.unshade(sh)
            n += 1
    if n:
        nif.save(nif_path + ".tmp")
        os.replace(nif_path + ".tmp", nif_path)
    return n


def write_osp(set_name, folder, fname, osd_name, base, use, shapes, sliders, data_for, zap_rows, target=None):
    target = target or UBE
    out_dir, _sep, out_file = base.replace("/", "\\").rpartition("\\")
    L = ['<?xml version="1.0" encoding="UTF-8"?>', '<SliderSetInfo version="1">',
         f'    <SliderSet name={quoteattr(set_name)}>',
         f'        <DataFolder>{escape(folder)}</DataFolder>',
         f'        <SourceFile>{escape(fname)}.nif</SourceFile>',
         f'        <OutputPath>{escape(chr(92).join(x for x in ["meshes", target.mesh_prefix, out_dir] if x))}</OutputPath>',
         f'        <OutputFile GenWeights="true" PreventMorphFile="false" KeepZappedShapes="false">{escape(out_file)}</OutputFile>']
    for r in use:
        L.append(f'        <Shape target={quoteattr(r.shape)} DataFolder={quoteattr(r.folder)} SmoothSeamNormalsAngle="120">{escape(r.shape)}</Shape>')
    for s in shapes:
        L.append(f'        <Shape target={quoteattr(s["name"])}>{escape(s["name"])}</Shape>')
    for name, attrs in sliders.items():
        rows = data_for.get(name, [])
        if not rows:
            continue
        a = " ".join(f"{k}={quoteattr(v)}" for k, v in attrs.items())
        L.append(f"        <Slider {a}>")
        for dn, tgt, ext in rows:
            if ext is None:
                L.append(f'            <Data name={quoteattr(dn)} target={quoteattr(tgt)} local="true">{escape(osd_name + chr(92) + dn)}</Data>')
            else:
                L.append(f'            <Data name={quoteattr(dn)} target={quoteattr(tgt)}>{escape(ext)}</Data>')
        L.append("        </Slider>")
    if zap_rows:
        L.append(f'        <Slider name="{target.zap}" invert="false" small="100" big="100" zap="true" hidden="true">')
        for dn, tgt in zap_rows:
            L.append(f'            <Data name={quoteattr(dn)} target={quoteattr(tgt)} local="true">{escape(osd_name + chr(92) + dn)}</Data>')
        L.append("        </Slider>")
    L += ["    </SliderSet>", "</SliderSetInfo>", ""]
    os.makedirs(os.path.join(BS, "SliderSets"), exist_ok=True)
    with open(os.path.join(BS, "SliderSets", folder + ".osp"), "w", encoding="utf-8") as f:
        f.write("\n".join(L))


_GROUPS = []


def ube_male_groups():
    """BodySlide groups UBE's male body set is in (e.g. 'UBE Male'): our sets join them so UBE male presets apply."""
    if _GROUPS:
        return _GROUPS[0]
    want = {n for n, _o in env.ube_male_sets()}
    out = []
    for d in env.bodyslide_dirs("SliderGroups"):
        for fn in os.listdir(d):
            if not fn.lower().endswith(".xml"):
                continue
            try:
                root = ET.parse(os.path.join(d, fn)).getroot()
            except (ET.ParseError, OSError):
                continue
            for g in root.iter("Group"):
                if g.get("name") != GROUP and want & {m.get("name") for m in g.iter("Member")}:
                    if g.get("name") not in out:
                        out.append(g.get("name"))
    _GROUPS.append(out or ["UBE Male"])
    return _GROUPS[0]


def body_groups(target):
    """BodySlide groups the target body's own set is in (e.g. 'HIMBO', 'CBBE', 'UBE Male'): our sets join them so
    the user's presets for that body apply to them."""
    if target is UBE:
        return ube_male_groups()
    key = "_groups_" + target.family
    if key in _GROUP_CACHE:
        return _GROUP_CACHE[key]
    t = env.refit_template() if target is HIMBO else env.cbbe_body_template()
    want = {t[2]} if t else set()
    out = []
    for d in env.bodyslide_dirs("SliderGroups"):
        for fn in os.listdir(d):
            if not fn.lower().endswith(".xml"):
                continue
            try:
                root = ET.parse(os.path.join(d, fn)).getroot()
            except (ET.ParseError, OSError):
                continue
            for g in root.iter("Group"):
                if g.get("name") != target.group and want & {m.get("name") for m in g.iter("Member")}:
                    if g.get("name") not in out:
                        out.append(g.get("name"))
    _GROUP_CACHE[key] = out or [target.family.upper()]
    return _GROUP_CACHE[key]


_GROUP_CACHE = {}


def write_group(members, target=None, drop=()):
    """Add members to the target's BodySlide group (drop: names to take out)."""
    target = target or UBE
    path = os.path.join(BS, "SliderGroups", target.group + ".xml")
    old = set()
    if os.path.exists(path):
        old = {m.get("name") for m in ET.parse(path).getroot().iter("Member")}
    allm = sorted((old | set(members)) - set(drop))
    L = ['<?xml version="1.0" encoding="UTF-8"?>', "<SliderGroups>"]
    for g in [target.group] + body_groups(target):   # also join the body's own groups so its presets apply
        L.append(f"    <Group name={quoteattr(g)}>")
        L += [f"        <Member name={quoteattr(m)}/>" for m in allm]
        L.append("    </Group>")
    L += ["</SliderGroups>", ""]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(L))


def main(argv):
    jobs = []   # (base, src or None)
    mode = None
    for a in argv:
        if a == "--proj":
            mode = a
        elif mode == "--proj":
            src, base = find_project(a)
            jobs.append((base, src))
        else:
            jobs.append((a, None))
    pv = preset_values(env.preset())
    refs = load_refs()
    ref = ube_field.load_cache(pv, dst=refs)
    resolver = Resolver()
    made, failed = [], []
    for base, src in jobs:
        try:
            made.append(make_project(base, src, ref, refs, resolver, pv=pv))
        except Exception as e:  # keep going; report at the end
            failed.append((base, repr(e)))
            print(f"!! {base}: {e!r}")
        write_group(made)
    print(f"done: {len(made)} projects, {len(failed)} failed")
    for b, e in failed:
        print("   failed:", b, e)


if __name__ == "__main__":
    main(sys.argv[1:])
