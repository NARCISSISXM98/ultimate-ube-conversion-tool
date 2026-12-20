# UBE Male Tailor - a HIMBO -> UBE fork of UBE Tailor (Copyright (C) 2026 Desertravel). GNU GPL v3 or later.
"""Shared helpers for the 3BA -> UBE outfit converter.

- Loads PyNifly without Blender (env.find_pynifly(): bundled next to the tool, a folder picked in the settings,
  or PyNifly installed in Blender): its package __init__ files import bpy, so we register empty stub packages
  before importing the pure-python modules.
- read_osd(): BodySlide .osd slider diffs -> {entry_name: dense (N,3) numpy array}
- knn(): k-nearest-neighbour search (scipy's cKDTree; plain numpy when scipy is missing).
"""
import os
import struct
import sys
import types

import numpy as np

import env

PYNIFLY = env.find_pynifly()
HERE = env.TOOL
if PYNIFLY is None:
    raise ImportError("PyNifly was not found. Get it from https://github.com/BadDogSkyrim/PyNifly/releases and put "
                      "its 'io_scene_nifly' folder into a folder named 'pynifly' next to UBE Tailor, or install it "
                      "in Blender.")

if "io_scene_nifly" not in sys.modules:
    sys.path.insert(0, PYNIFLY)
    _pkg = types.ModuleType("io_scene_nifly")
    _pkg.__path__ = [os.path.join(PYNIFLY, "io_scene_nifly")]
    sys.modules["io_scene_nifly"] = _pkg
    for _sub in ("osd", "tri"):
        _m = types.ModuleType("io_scene_nifly." + _sub)
        _m.__path__ = [os.path.join(_pkg.__path__[0], _sub)]
        sys.modules["io_scene_nifly." + _sub] = _m

from io_scene_nifly.pyn.pynifly import NifFile  # noqa: E402,F401


def read_osd(path, nverts):
    """Return {entry_name: (nverts,3) float64 diffs} from a BodySlide .osd file."""
    out = {}
    with open(path, "rb") as f:
        magic = f.read(4)
        if magic not in (b"\x00DSO", b"OSD\x00"):
            raise ValueError(f"not an OSD file: {path}")
        _ver, count = struct.unpack("<II", f.read(8))
        for _ in range(count):
            nlen = f.read(1)[0]
            name = f.read(nlen).decode("utf-8", "replace")
            (nd,) = struct.unpack("<H", f.read(2))
            raw = np.frombuffer(f.read(14 * nd), dtype=np.dtype([("i", "<u2"), ("d", "<f4", 3)]))
            d = np.zeros((nverts, 3))
            d[raw["i"]] = raw["d"]
            out[name] = d
    return out


def _load_kdtree():
    """scipy's cKDTree without the rest of scipy.spatial: the bundled scipy is cut down to what cKDTree needs (its
    sparse matrices and helpers - no linear algebra, so no 20 MB BLAS library), and scipy.spatial's own __init__
    would import all of it. Any other scipy (a full install) works the normal way. None: knn_grid() is used."""
    try:
        import importlib
        import scipy
        if "scipy.spatial" not in sys.modules:
            pkg = types.ModuleType("scipy.spatial")
            pkg.__path__ = [os.path.join(os.path.dirname(scipy.__file__), "spatial")]
            sys.modules["scipy.spatial"] = pkg
            try:
                return importlib.import_module("scipy.spatial._ckdtree").cKDTree
            finally:
                if sys.modules.get("scipy.spatial") is pkg:
                    del sys.modules["scipy.spatial"]
        return importlib.import_module("scipy.spatial._ckdtree").cKDTree
    except Exception:
        return None


_KDTree = _load_kdtree()


def knn(points, queries, k=1, chunk=2048):
    """k nearest `points` for each of `queries`. Returns (dist (Q,k), idx (Q,k))."""
    points = np.asarray(points, dtype=np.float64)
    queries = np.asarray(queries, dtype=np.float64)
    if len(points) <= k or not len(queries):
        return knn_brute(points, queries, k, chunk)
    if _KDTree is None:
        return knn_grid(points, queries, k, chunk)
    # worker processes set OMP_NUM_THREADS so several conversions can run side by side
    threads = int(os.environ.get("OMP_NUM_THREADS") or -1)
    d, i = _KDTree(points).query(queries, k=k, workers=threads)
    if k == 1:
        d, i = d[:, None], i[:, None]
    return d, i.astype(np.int64)


def knn_brute(points, queries, k=1, chunk=2048):
    """Exact k nearest neighbours with plain numpy (O(Q*P)); the fallback when scipy is missing."""
    points = np.asarray(points, dtype=np.float64)
    queries = np.asarray(queries, dtype=np.float64)
    k = max(1, min(k, len(points)))      # a tiny piece can have fewer points than neighbours asked for
    pn = (points ** 2).sum(1)
    D = np.empty((len(queries), k))
    I = np.empty((len(queries), k), dtype=np.int64)
    for s in range(0, len(queries), chunk):
        q = queries[s:s + chunk]
        d2 = (q ** 2).sum(1)[:, None] + pn[None, :] - 2.0 * q @ points.T
        np.maximum(d2, 0, out=d2)
        if k == 1:
            idx = d2.argmin(1)[:, None]
        else:
            idx = np.argpartition(d2, k - 1, axis=1)[:, :k]
        dd = np.take_along_axis(d2, idx, 1)
        order = dd.argsort(1)
        I[s:s + chunk] = np.take_along_axis(idx, order, 1)
        D[s:s + chunk] = np.sqrt(np.take_along_axis(dd, order, 1))
    return D, I


def verts(nif_path, shape_index=0):
    n = NifFile(nif_path)
    return np.array(n.shapes[shape_index].verts, dtype=np.float64)


def knn_grid(points, queries, k=1, chunk=2048):
    """Exact k nearest neighbours with plain numpy, fast on body / armor meshes: points are binned into a uniform
    grid; each query searches the 27 cells around its own, and that is exact whenever its k-th neighbour is
    closer than one cell size (anything nearer lies in those cells). The few queries where that does not hold
    (far from every point, or too few points around) are searched exhaustively. Returns (dist (Q,k), idx (Q,k))."""
    P = np.asarray(points, dtype=np.float64)
    Q = np.asarray(queries, dtype=np.float64)
    k = max(1, min(k, len(P)))
    if len(P) * len(Q) <= 4_000_000 or len(P) < 64:
        return knn_brute(P, Q, k, chunk)
    # cell size from the points' own spacing, so a cell holds a few times k points on a surface
    rng = np.random.default_rng(0)
    probe = P[rng.choice(len(P), min(256, len(P)), replace=False)]
    sd, _si = knn_brute(P, probe, 2, chunk)
    spacing = float(np.median(sd[:, 1])) or 1e-3
    h = spacing * max(3.0, 2.0 * np.sqrt(k))
    lo = np.minimum(P.min(0), Q.min(0)) - h
    dims = (np.floor((np.maximum(P.max(0), Q.max(0)) + h - lo) / h).astype(np.int64) + 3)

    def cell_key(c):
        return (c[:, 0] * dims[1] + c[:, 1]) * dims[2] + c[:, 2]

    pc = np.floor((P - lo) / h).astype(np.int64)
    pkey = cell_key(pc)
    order = np.argsort(pkey, kind="stable")
    skey = pkey[order]
    ukeys, starts = np.unique(skey, return_index=True)
    ends = np.append(starts[1:], len(skey))
    qc = np.floor((Q - lo) / h).astype(np.int64)
    qkey = cell_key(qc)
    uq, inv = np.unique(qkey, return_inverse=True)
    inv = inv.ravel()
    qorder = np.argsort(inv, kind="stable")
    qstart = np.searchsorted(inv[qorder], np.arange(len(uq)))
    qend = np.append(qstart[1:], len(Q))
    offs = np.array([(dx * dims[1] + dy) * dims[2] + dz
                     for dx in (-1, 0, 1) for dy in (-1, 0, 1) for dz in (-1, 0, 1)], dtype=np.int64)
    # all 27 neighbour cells of every query cell, located at once in the sorted point keys
    nb = uq[:, None] + offs[None, :]
    pos = np.searchsorted(ukeys, nb)
    pos_c = np.minimum(pos, len(ukeys) - 1)
    hit = ukeys[pos_c] == nb
    D = np.full((len(Q), k), np.inf)
    I = np.zeros((len(Q), k), dtype=np.int64)
    redo = []
    for c in range(len(uq)):
        cells = pos_c[c][hit[c]]
        qi = qorder[qstart[c]:qend[c]]
        if not len(cells):
            redo.append(qi)
            continue
        cand = order[np.concatenate([np.arange(starts[j], ends[j]) for j in cells])]
        if len(cand) < k:
            redo.append(qi)
            continue
        q = Q[qi]
        d2 = ((q[:, None, :] - P[cand][None, :, :]) ** 2).sum(-1)
        if k == 1:
            idx = d2.argmin(1)[:, None]
        else:
            idx = np.argpartition(d2, k - 1, axis=1)[:, :k]
        dd = np.take_along_axis(d2, idx, 1)
        o = dd.argsort(1)
        idx = np.take_along_axis(idx, o, 1)
        dd = np.sqrt(np.take_along_axis(dd, o, 1))
        ok = dd[:, -1] <= h
        D[qi[ok]] = dd[ok]
        I[qi[ok]] = cand[idx[ok]]
        if not ok.all():
            redo.append(qi[~ok])
    if redo:
        r = np.concatenate(redo)
        if len(r):
            D[r], I[r] = knn_brute(P, Q[r], k, chunk)
    return D, I
def _skin_xf(shape):
    """(t, R, scale) of a skinned shape's global-to-skin transform (skin = scale * R @ global + t), or None when it
    has none or it is identity. The stored points and their slider data are in skin space."""
    try:
        if not shape.bone_names:
            return None
        g = shape.global_to_skin
    except Exception:
        return None
    if g is None:
        return None
    R = np.array([g.rotation[i][:] for i in range(3)], dtype=np.float64)
    t = np.array(g.translation[:], dtype=np.float64)
    s = float(g.scale or 1.0)
    from nif_patch import near_identity
    if near_identity(t, R, s):
        return None
    return t, R, s


def body_points(shape, P=None):
    """A shape's points (its stored ones, or P in the same space) where the game shows them at rest, in the space of
    the UBE body: a ring made in the space of its finger bone is stored around 0,0,0."""
    P = np.array(shape.verts if P is None else P, dtype=np.float64)
    x = _skin_xf(shape)
    return P if x is None else ((P - x[0]) / x[2]) @ x[1]


def body_delta(shape, D):
    """Stored slider data (skin space) as moves in body space."""
    x = _skin_xf(shape)
    return D if x is None else (D / x[2]) @ x[1]


def skin_delta(shape, D):
    """Moves in body space as slider data for the stored points."""
    x = _skin_xf(shape)
    return D if x is None else x[2] * D @ x[1].T
