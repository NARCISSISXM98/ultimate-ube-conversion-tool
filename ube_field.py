# UBE Male Tailor - a HIMBO -> UBE fork of UBE Tailor (Copyright (C) 2026 Desertravel). GNU GPL v3 or later.
"""Geometry for the HIMBO -> UBE male displacement field.

There is no official 'HIMBO to UBE' conversion reference, and UBE's male sets share UBE's base shape (the male body
comes from sliders), so the reference is made here, once per modpack and preset (cached as field_<hash>.npz):
  R      = HIMBO base body (+ hands / feet), zero sliders: the body the HIMBO armor was made on
  Ubase  = UBE male body / hands / feet at zero sliders (what BodySlide projects are built on)
  Umale  = the same at the user's UBE male preset (the body the character really has)
  R is fitted onto Umale (smoothed non-rigid closest-point fit: coarse first, then fine), each HIMBO point then
  sits on a UBE triangle with barycentric weights; the same triangle and weights on Ubase give Rtb. So an armor
  point carried to Rtb lands, once BodySlide applies the preset's sliders, exactly where the male body is.
  T3 / T3tb = R / Rtb where the fit is good: fills body regions an armor author trimmed away.
Per armor: points on its embedded old body (or T3) carry a displacement; every armor vertex gets the
inverse-distance-weighted displacement of its k nearest such points.
"""
import hashlib
import json
import os

import numpy as np

import env
from body_refs import MissingReference  # noqa: F401  (re-exported)

CACHE_VERSION = 1
MAX_REF_DIST = 1.5          # HIMBO points the fit leaves farther than this from UBE are not used as fill
ROUNDS = (40, 20, 10, 5, 2, 0)   # smoothing passes per fit round: stiff (whole-body) first, then local


def knn(points, queries, k=1):
    from nifly_env import knn as _knn
    return _knn(points, queries, k)


def sources():
    import body_refs
    return body_refs.himbo_parts()


def parts():
    import body_refs
    return body_refs.ube_male_parts()


# ------------------------------------------------------------------ closest point on a triangle mesh
def tri_adjacency(nv, F):
    flat = F.ravel()
    counts = np.bincount(flat, minlength=nv)
    adj = -np.ones((nv, max(int(counts.max()), 1)), dtype=np.int64)
    order = np.argsort(flat, kind="stable")
    vs = flat[order]
    starts = np.cumsum(counts) - counts
    adj[vs, np.arange(len(order)) - starts[vs]] = order // 3
    return adj


def _closest_bary(p, a, b, c):
    """Barycentric coords of the closest point on triangle abc to p (Ericson). Arrays (...,3)."""
    ab, ac, ap = b - a, c - a, p - a
    bp, cp = p - b, p - c
    d1, d2 = (ab * ap).sum(-1), (ac * ap).sum(-1)
    d3, d4 = (ab * bp).sum(-1), (ac * bp).sum(-1)
    d5, d6 = (ab * cp).sum(-1), (ac * cp).sum(-1)
    va, vb, vc = d3 * d6 - d5 * d4, d5 * d2 - d1 * d6, d1 * d4 - d3 * d2
    den = va + vb + vc
    den = np.where(np.abs(den) < 1e-12, 1e-12, den)
    v, w = vb / den, vc / den
    out = np.stack([1 - v - w, v, w], -1)

    def put(mask, bary):
        out[mask] = bary[mask] if bary.ndim == out.ndim else bary

    with np.errstate(divide="ignore", invalid="ignore"):
        e = (d4 - d3) + (d5 - d6)
        t = np.where(np.abs(e) < 1e-12, 0, (d4 - d3) / e)
        put((va <= 0) & (d4 - d3 >= 0) & (d5 - d6 >= 0), np.stack([0 * t, 1 - t, t], -1))       # edge BC
        t = np.where(np.abs(d2 - d6) < 1e-12, 0, d2 / (d2 - d6))
        put((vb <= 0) & (d2 >= 0) & (d6 <= 0), np.stack([1 - t, 0 * t, t], -1))                 # edge AC
        put((d6 >= 0) & (d5 <= d6), np.array([0.0, 0.0, 1.0]))                                  # vertex C
        t = np.where(np.abs(d1 - d3) < 1e-12, 0, d1 / (d1 - d3))
        put((vc <= 0) & (d1 >= 0) & (d3 <= 0), np.stack([1 - t, t, 0 * t], -1))                 # edge AB
        put((d3 >= 0) & (d4 <= d3), np.array([0.0, 1.0, 0.0]))                                  # vertex B
        put((d1 <= 0) & (d2 <= 0), np.array([1.0, 0.0, 0.0]))                                   # vertex A
    return out


def project(P, V, F, adj=None, k=4, chunk=2048, idx=None):
    """Closest point on mesh (V,F) for each P. Returns (tri index, barycentric (N,3), distance).
    idx: the nearest mesh points of each P when the caller found them already (fix_clip keeps search trees)."""
    if adj is None:
        adj = tri_adjacency(len(V), F)
    I = knn(V, P, k)[1] if idx is None else idx
    tri = np.empty(len(P), dtype=np.int64)
    bary = np.empty((len(P), 3))
    dist = np.empty(len(P))
    for s in range(0, len(P), chunk):
        cand = adj[I[s:s + chunk]].reshape(len(I[s:s + chunk]), -1)
        valid = cand >= 0
        cc = np.where(valid, cand, 0)
        a, b, c = V[F[cc, 0]], V[F[cc, 1]], V[F[cc, 2]]
        p = P[s:s + chunk][:, None, :]
        bc = _closest_bary(np.broadcast_to(p, a.shape), a, b, c)
        q = bc[..., 0:1] * a + bc[..., 1:2] * b + bc[..., 2:3] * c
        d2 = ((q - p) ** 2).sum(-1)
        d2[~valid] = np.inf
        # equally close triangles (a point nearest to an edge, or to a seam with doubled points): always take the
        # lowest triangle number, so the answer never depends on the search order (the side of the body - in or
        # out - is read from that triangle)
        tie = d2 <= d2.min(1, keepdims=True) * (1 + 1e-9) + 1e-12
        j = np.where(tie, cc, np.iinfo(np.int64).max).argmin(1)
        r = np.arange(len(j))
        tri[s:s + chunk] = cc[r, j]
        bary[s:s + chunk] = bc[r, j]
        dist[s:s + chunk] = np.sqrt(d2[r, j])
    return tri, bary, dist


def interp(values, F, tri, bary):
    f = F[tri]
    return (values[f[:, 0]] * bary[:, 0:1] + values[f[:, 1]] * bary[:, 1:2] + values[f[:, 2]] * bary[:, 2:3])


# ------------------------------------------------------------------ the HIMBO -> UBE male fit
def stack(parts_):
    Vs, Fs, off = [], [], 0
    for p in parts_:
        Vs.append(p.verts); Fs.append(p.tris + off); off += len(p.verts)
    return np.vstack(Vs), np.vstack(Fs)


def at_preset(p, pv, size="small"):
    """Vertices of a reference part with a preset applied (BodySlide's slider rule, inverted sliders included)."""
    v = p.verts.copy()
    for name, (attrs, dn) in p.sliders.items():
        if attrs.get("zap") == "true" or attrs.get("uv") == "true" or not dn or dn not in p.osd:
            continue
        val = pv.get(name, {}).get(size, float(attrs.get(size, 0) or 0))
        if attrs.get("invert") == "true":
            val = 100 - val
        if val:
            v += val / 100.0 * p.osd[dn]
    return v


def register(R, RF, U, UF, rounds=ROUNDS, log=None):
    """Smoothed non-rigid fit of mesh (R, RF) onto surface (U, UF). Returns (tri, bary, dist) of the fitted points
    on U. Each round moves every point to its closest point on U, with the moves averaged over mesh neighbours
    `s` times, so the body moves as a whole first and only then settles locally (no folding into gaps)."""
    n = len(R)
    e = RF[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2)
    e = np.unique(np.sort(np.vstack([e, e[:, ::-1]]), axis=1), axis=0)     # each mesh edge once
    loop = e[:, 0] == e[:, 1]                                              # a degenerate triangle: once
    src = np.concatenate([e[~loop, 0], e[~loop, 1], e[loop, 0]])           # both directions
    dst = np.concatenate([e[~loop, 1], e[~loop, 0], e[loop, 0]])
    deg = np.bincount(src, minlength=n).astype(np.float64)
    deg[deg == 0] = 1.0

    def neighbour_sum(d):                       # A @ d with A the mesh adjacency (plain numpy, no scipy)
        out = np.zeros_like(d)
        np.add.at(out, src, d[dst])
        return out
    X = R.copy()
    for s in rounds:
        tri, bary, dist = project(X, U, UF)
        d = interp(U, UF, tri, bary) - X
        for _ in range(s):
            d = 0.5 * d + 0.5 * neighbour_sum(d) / deg[:, None]
        X = X + d
        if log:
            log(f"   fit round (smoothing {s}): mean distance {dist.mean():.3f}")
    return project(X, U, UF)


def build(R, RF, Ubase, Umale, UF, log=print):
    """The cache dict from raw arrays (kept apart from file reading so it can be tested on its own)."""
    _t, _b, d0 = project(R, Umale, UF)
    tri, bary, dist = register(R, RF, Umale, UF)
    log(f"HIMBO -> UBE male fit: start mean gap {d0.mean():.3f}, after fit mean {dist.mean():.4f} "
        f"p99 {np.percentile(dist, 99):.3f}")
    out = {"R": R, "RF": RF, "fit": dist}
    out["Rtb"] = interp(Ubase, UF, tri, bary)
    ok = dist <= MAX_REF_DIST
    out["T3"], out["T3tb"] = R[ok], out["Rtb"][ok]
    return out


def _key(src, dst, pv):
    import body_refs
    files = body_refs.files_of(src) + body_refs.files_of(dst)
    sig = [str(CACHE_VERSION), json.dumps(pv, sort_keys=True)]
    for f in files:
        st = os.stat(f)
        sig.append(f"{os.path.normcase(f)}|{int(st.st_mtime)}|{st.st_size}")
    return hashlib.sha1("\n".join(sig).encode("utf-8")).hexdigest()[:16]


def load_cache(pv=None, src=None, dst=None, log=print):
    """The HIMBO -> UBE male reference for preset values pv ({} = UBE's slider defaults); built when missing or when
    a HIMBO / UBE file or the preset changed."""
    pv = pv or {}
    src = src if src is not None else sources()
    dst = dst if dst is not None else parts()
    path = os.path.join(env.WORK, f"field_{_key(src, dst, pv)}.npz")
    if os.path.exists(path):
        try:
            with np.load(path) as z:
                return {k: z[k] for k in z.files}
        except (OSError, ValueError):
            pass
    R, RF = stack(src)
    Ubase, UF = stack(dst)
    Umale = np.vstack([at_preset(p, pv) for p in dst])
    out = build(R, RF, Ubase, Umale, UF, log=log)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    np.savez_compressed(path, **out)
    return out


# ------------------------------------------------------------------ per-outfit field
class Field:
    def __init__(self, ref, body_points, w, extra_radius=1.5, max_body_dev=5.0, fixed=None, t3_exclude=None):
        """fixed = (points, displacements) supplied by the caller (e.g. high-heel feet);
        t3_exclude = boolean mask over ref["T3"] of fill points never to use."""
        R, RF = ref["R"], ref["RF"]
        pts, disp = [], []
        if fixed is not None and len(fixed[0]):
            pts.append(fixed[0])
            disp.append(fixed[1])
        all_body = np.vstack([body_points] + ([fixed[0]] if fixed is not None and len(fixed[0]) else []))
        self.body_fit = None
        if len(body_points):
            tri, bary, dist = project(body_points, R, RF)
            self.body_fit = dist
            good = dist <= max_body_dev           # ignore body bits the reference cannot match
            body_points, tri, bary = body_points[good], tri[good], bary[good]
            pts.append(body_points)
            disp.append(interp(ref[f"Rt{w}"], RF, tri, bary) - body_points)
        if len(all_body):
            d, _ = knn(all_body, ref["T3"])
            keep = d[:, 0] > extra_radius        # body regions the outfit author trimmed away
        else:
            keep = np.ones(len(ref["T3"]), dtype=bool)
        if t3_exclude is not None:
            keep &= ~t3_exclude
        pts.append(ref["T3"][keep])
        disp.append(ref[f"T3t{w}"][keep] - ref["T3"][keep])
        self.points = np.vstack(pts)
        self.disp = np.vstack(disp)
        self.n_body, self.n_extra = len(all_body), int(keep.sum())

    def __call__(self, P, k=8):
        d, I = knn(self.points, P, k)
        wgt = 1.0 / (d ** 2 + 1e-4)
        return (self.disp[I] * wgt[..., None]).sum(1) / wgt.sum(1, keepdims=True)
