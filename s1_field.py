# UBE Tailor - Copyright (C) 2026 Desertravel. Licensed under the GNU GPL v3 or later (see LICENSE).
# Stage 1 (vanilla -> CBBE 3BA), ported from the HIMBO -> UBE male fork's generic project writer.
"""Stage 1 references: the body an armor was made on (vanilla, SOS, SAM, ...) -> HIMBO, or female vanilla -> CBBE.

Every source is a displacement reference in the same form ube_field uses (R, RF, Rtb, T3, T3tb), so the project
writer carries an armor onto the target body exactly like it carries HIMBO armor onto UBE:
  * conversion references the body's own mod ships ('Convert: Vanilla to HIMBO', '... SOS to HIMBO', '... SAM to
    HIMBO', 'Convert: Vanilla to CBBE' ...): the reference shape at 0 % is the source body, at 100 % the target -
    the same thing Outfit Studio does with Load Reference > Conform > slider 100 % > Set Base Shape. Which end is
    which is checked against the target body (some references are made the other way round), and the end that
    should be the target is settled onto the target's real surface (a reference made for a slightly different
    variant of the body, e.g. 'Convert: Vanilla to CBBE' used for 3BA, lands exactly on it).
  * no 'Convert: Vanilla to ...' installed: the game's own vanilla body (malebody_1 / femalebody_1 + hands / feet,
    loose or in the game's BSA) is fitted onto the target body (ube_field's smoothed non-rigid fit).
  * the target body itself (identity): armor that is already shaped for the target but has no BodySlide project.
Per armor the source whose body matches the armor's own body best is used (make_projects picks it).
Cached per source as s1_<family>_<label>_<hash>.npz next to the HIMBO -> UBE cache.
"""
import hashlib
import json
import os
import re
from types import SimpleNamespace

import numpy as np

import env
import s1_geom as ube_field
from s1_refs import MissingReference

CACHE_VERSION = 1
SNAP = 0.35            # mean gap above which the target end of a reference is fitted onto the target surface
IDENTITY = "already {}-shaped"
VANILLA_FIT = "Vanilla (fitted)"
VANILLA_MESHES = {"himbo": ("malebody_1.nif", "malehands_1.nif", "malefeet_1.nif"),
                  "cbbe": ("femalebody_1.nif", "femalehands_1.nif", "femalefeet_1.nif")}
FAMILY_NAME = {"himbo": "HIMBO", "cbbe": "CBBE"}


def _stack(parts):
    return ube_field.stack(parts)


def pick_slider(p, family):
    """The conversion slider of a reference part: its name names the target ('... to HIMBO') or, failing that,
    the slider that moves the shape the most. Returns the dense diff or None."""
    rx = env.FAMILY_RX[family]
    best, best_named = None, None
    for name, (attrs, dn) in p.sliders.items():
        if not dn or dn not in p.osd or attrs.get("zap") == "true" or attrs.get("uv") == "true":
            continue
        d = p.osd[dn].astype(np.float64)
        size = float(np.linalg.norm(d, axis=1).sum())
        if size <= 0:
            continue
        if rx.search(name) or re.search(r"\bto\b|->", name, re.I):
            if best_named is None or size > best_named[0]:
                best_named = (size, d)
        if best is None or size > best[0]:
            best = (size, d)
    hit = best_named or best
    return None if hit is None else hit[1]


def _settle(B, BF, T, TF, log):
    """B moved onto the target surface (T, TF): plain closest points when B is already on it, a smoothed fit
    otherwise. Returns (settled B, distance per point after settling)."""
    tri, bary, dist = ube_field.project(B, T, TF)
    if dist.mean() > SNAP:
        tri, bary, dist = ube_field.register(B, BF, T, TF, log=log)
    return ube_field.interp(T, TF, tri, bary), dist


def _finish(label, R, RF, Rtb, fit):
    ok = fit <= ube_field.MAX_REF_DIST
    return {"label": np.array(label), "R": R, "RF": RF, "Rtb": Rtb, "fit": fit, "T3": R[ok], "T3tb": Rtb[ok]}


def conversion(label, ref_parts, tgt_parts, family, log=print):
    """Reference from a 'Convert: X to <family>' template's parts. Body parts the template lacks (usually hands and
    feet) come from the target itself, unchanged (vanilla hands / feet are close to every body's)."""
    T, TF = _stack(tgt_parts)
    Rs, Fs, Bs, fits, off = [], [], [], [], 0
    keys = set()
    for p in ref_parts:
        d = pick_slider(p, family)
        if d is None:
            continue
        A, Bv = p.verts.astype(np.float64), p.verts.astype(np.float64) + d
        da = ube_field.project(A, T, TF)[2].mean()
        db = ube_field.project(Bv, T, TF)[2].mean()
        if da < db:                                  # the reference was made target -> source: turn it around
            A, Bv = Bv, A
        Bs_, fit = _settle(Bv, p.tris, T, TF, log)
        log(f"   {label} ({p.key}): source -> {FAMILY_NAME[family]} gap {min(da, db):.3f}, settled mean {fit.mean():.3f}")
        Rs.append(A); Fs.append(p.tris + off); Bs.append(Bs_); fits.append(fit); off += len(A)
        keys.add(p.key)
    if not Rs:
        raise MissingReference(f"the conversion reference '{label}' has no slider data")
    for q in tgt_parts:
        if q.key not in keys:
            Rs.append(q.verts); Fs.append(q.tris + off); Bs.append(q.verts); fits.append(np.zeros(len(q.verts)))
            off += len(q.verts)
    return _finish(label, np.vstack(Rs), np.vstack(Fs), np.vstack(Bs), np.concatenate(fits))


def fitted(label, src_parts, tgt_parts, log=print):
    """Reference from a source body without any conversion slider: fitted onto the target (smoothed fit)."""
    R, RF = _stack(src_parts)
    T, TF = _stack(tgt_parts)
    tri, bary, dist = ube_field.register(R, RF, T, TF, log=log)
    log(f"   {label}: fitted onto the target body, mean gap {dist.mean():.3f}")
    return _finish(label, R, RF, ube_field.interp(T, TF, tri, bary), dist)


def identity(label, tgt_parts):
    T, TF = _stack(tgt_parts)
    return _finish(label, T, TF, T.copy(), np.zeros(len(T)))


# ------------------------------------------------------------------ the game's own vanilla body
GAME_BSAS = ("Skyrim - Meshes0.bsa", "Skyrim - Meshes1.bsa")


def vanilla_parts(family, resolver=None):
    """The game's own vanilla body (+ hands / feet) for a family's sex, as Part-like objects (verts, tris, key), or
    []. Read from the game's BSA, never from loose files: in a HIMBO / CBBE modpack the loose malebody_1.nif /
    femalebody_1.nif is the BUILT replacer body, not the vanilla one."""
    from nifly_env import NifFile
    from resolve_mesh import read_from_bsa
    out = []
    work = os.path.join(env.WORK, "vanilla", family)
    os.makedirs(work, exist_ok=True)
    for fn, key in zip(VANILLA_MESHES[family], ("body", "hands", "feet")):
        rel = "meshes\\actors\\character\\character assets\\" + fn
        path, data, bp = os.path.join(work, fn), None, ""
        for b in GAME_BSAS:
            bp = os.path.join(env.DATA, b) if env.DATA else ""
            if bp and os.path.isfile(bp):
                data = read_from_bsa(bp, rel)
                if data:
                    break
        if not data:
            continue
        with open(path, "wb") as f:
            f.write(data)
        try:
            nif = NifFile(path)
        except Exception:
            continue
        shapes = [s for s in nif.shapes if len(s.verts) and len(s.tris)]
        if not shapes:
            continue
        s = max(shapes, key=lambda x: len(x.verts))
        # raw shape positions, the same space make_projects reads skinned armor shapes in
        out.append(SimpleNamespace(key=key, verts=np.array(s.verts, dtype=np.float64),
                                   tris=np.array(s.tris, dtype=np.int64), nif=bp, files={bp}, shape=s.name))
    return out


# ------------------------------------------------------------------ all sources of a family, cached
def _sig(files, extra):
    sig = [str(CACHE_VERSION)] + list(extra)
    for f in sorted(set(files)):
        try:
            st = os.stat(f)
            sig.append(f"{os.path.normcase(f)}|{int(st.st_mtime)}|{st.st_size}")
        except OSError:
            sig.append(f)
    return hashlib.sha1("\n".join(sig).encode("utf-8")).hexdigest()[:16]


def _files(parts):
    out = set()
    for p in parts:
        out.add(p.nif)
        out.update(getattr(p, "files", ()) or ())
    return out


def _cached(path, make):
    if os.path.exists(path):
        try:
            with np.load(path) as z:
                d = {k: z[k] for k in z.files}
            d["label"] = str(d["label"])
            return d
        except (OSError, ValueError):
            pass
    d = make()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    np.savez_compressed(path, **d)
    d["label"] = str(d["label"])
    return d


def safe(s):
    return re.sub(r"[^A-Za-z0-9_\-]", "_", s)[:40]


def load_sources(family, tgt=None, log=print, resolver=None):
    """[(label, reference dict)] of every source body a family's armor may have been made on, plus the target itself.
    Raises MissingReference when the target body is not installed."""
    import s1_refs as body_refs
    tgt = tgt if tgt is not None else body_refs.target_parts(family)
    tsig = _files(tgt)
    out = []
    convs = env.convert_templates(family)
    for label, t in convs:
        try:
            parts = body_refs.template_parts(t)
        except (MissingReference, OSError) as e:
            log(f"   skipped '{t[0]}': {e}")
            continue
        if not parts:
            continue
        path = os.path.join(env.WORK, f"s1_{family}_{safe(label)}_{_sig(tsig | _files(parts), [t[0]])}.npz")
        try:
            out.append((label, _cached(path, lambda: conversion(label, parts, tgt, family, log))))
        except MissingReference as e:
            log(f"   skipped '{t[0]}': {e}")
    if not any(re.search(r"vanilla", lb, re.I) for lb, _d in out):
        van = vanilla_parts(family, resolver)
        if any(p.key == "body" for p in van):
            path = os.path.join(env.WORK, f"s1_{family}_vanillafit_{_sig(tsig | _files(van), ['fit'])}.npz")
            out.append((VANILLA_FIT, _cached(path, lambda: fitted(VANILLA_FIT, van, tgt, log))))
    out.append((IDENTITY.format(FAMILY_NAME[family]), identity(IDENTITY.format(FAMILY_NAME[family]), tgt)))
    return out


def report(family):
    """Short text for the requirements screen: which source bodies the first stage knows."""
    labels = [lb for lb, _t in env.convert_templates(family)]
    return ", ".join(labels) if labels else "none (the vanilla body is fitted instead)"


# ------------------------------------------------------------------ per armor
def best_gap(sources, E, sample=3000):
    """(mean gap, label, ref) of the source body closest to the armor body points E."""
    if len(E) > sample:
        E = E[np.linspace(0, len(E) - 1, sample).astype(np.int64)]
    best = None
    for lb, d in sources:
        gap = float(ube_field.project(E, d["R"], d["RF"])[2].mean())
        if best is None or gap < best[0] - 1e-6:
            best = (gap, lb, d)
    return best


def choose(sources, E, sample=3000):
    """(label, ref) of the source whose body is closest to the armor's own body points E. Without a body (a cloak,
    a pauldron set) the vanilla source is used: almost all armor without its own body is made for vanilla."""
    if not len(E):
        for lb, d in sources:
            if re.search(r"vanilla", lb, re.I):
                return lb, d
        return sources[0]
    _gap, lb, d = best_gap(sources, E, sample)
    return lb, d


def describe(sources):
    return json.dumps([lb for lb, _d in sources])
