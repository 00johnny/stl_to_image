"""
clarity.py — Checks that the set of views, taken together, explains the shape.

The complaint examiners raise most in the cases listed in cases.csv is that a
surface can be seen, but not how deep it lies or whether it is flat or curved.
Two questions are asked of every part:

  depth     A surface seen straight on says nothing about its depth. Is it also seen
            from another direction in some other figure? Only surfaces that some
            slanted view could show are counted: nobody can draw the floor of a deep,
            narrow hole.
  shading   Does every curved surface of some size carry at least one shading line?
            Asked of the contour-shaded sheets only.

Like reference.py, this shares no code with patent_drawing.py. The limits below are
our own: the rules ask for clarity and give no figures.
"""

from __future__ import annotations

import math

import numpy as np
from embreex.mesh_construction import TriangleMesh
from embreex.rtcore_scene import EmbreeScene
from scipy import ndimage
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from .reference import HAIR, view_axes

RAY_MM = 0.4            # distance between rays on the sheet
MAX_ACROSS = 500
SLANT = 15.0            # degrees between two views before the second says anything new
AREA_MM2 = 4.0          # a surface smaller than this on the sheet is not judged
WIDTH_MM = 1.0          # nor is one narrower than this
SAME_PLANE_DEG = 5.0
SHARE = 0.25            # a surface seen this much from another direction is explained
CURVED_DEG = 30.0       # a surface that turns through more than this is curved
CURVED_WIDTH_MM = 4.0   # narrower curved surfaces, such as fillets, need no shading
OFFSET = 2e-4           # start of a sight line above the surface, in part sizes


def _toward(az, el):
    return view_axes(az, el)[2]


SLANTED = [_toward(az, el) for el in (-60, -30, 30, 60) for az in range(0, 360, 45)]


class _View:
    """What one figure shows, sampled on a grid of rays."""

    def __init__(self, ref, name, az, el, inches_per_unit, edge_deg):
        cam = ref.camera(az, el)
        self.name, self.cam, self.axes = name, cam, np.stack(view_axes(az, el), axis=1)
        self.mm = inches_per_unit * 25.4 * ref.size
        h = self.h = max(RAY_MM / self.mm, float((cam.hi - cam.lo).max()) / MAX_ACROSS)
        x = np.arange(cam.lo[0] - 1.382 * h, cam.hi[0] + 2 * h, h)
        y = np.arange(cam.lo[1] - 1.618 * h, cam.hi[1] + 2 * h, h)
        self.x0, self.y0, self.shape = x[0], y[0], (len(y), len(x))
        xy = np.column_stack([q.ravel() for q in np.meshgrid(x, y)])
        T, Z = cam.cast(xy)
        self.hit = T >= 0
        self.p = np.column_stack([xy, Z])[self.hit] @ self.axes.T       # part axes, part sizes
        self.n = cam.n[T[self.hit]] @ self.axes.T
        # Neighbouring rays that land on one smoothly joined surface get one label.
        index = np.arange(len(xy)).reshape(self.shape)
        a = np.concatenate([index[:, :-1].ravel(), index[:-1].ravel()])
        b = np.concatenate([index[:, 1:].ravel(), index[1:].ravel()])
        k = self.hit[a] & self.hit[b]
        a, b = a[k], b[k]
        angle, step, _ = cam.compare(xy[a], T[a], Z[a], xy[b], T[b], Z[b])
        # On a curved surface the slope changes between rays, which looks like a small step.
        slope = lambda t: cam.n[t, :2] / np.maximum(cam.n[t, 2:], 1e-3)
        k = (angle < edge_deg) & (step < HAIR + h * np.linalg.norm(slope(T[a]) - slope(T[b]), axis=1))
        self.surface = self._label(a[k], b[k], len(xy))[self.hit]

    @staticmethod
    def _label(a, b, n):
        return connected_components(coo_matrix((np.ones(len(a)), (a, b)), shape=(n, n)), directed=False)[1]

    def grid(self, values):
        out = np.zeros(self.shape[0] * self.shape[1], dtype=values.dtype)
        out[self.hit] = values
        return out.reshape(self.shape)

    @property
    def cell_mm2(self):
        return (self.h * self.mm) ** 2


def _scene(ref):
    scene = EmbreeScene(robust=True)
    TriangleMesh(scene, (ref.tri / ref.size).astype(np.float32))
    return scene


def _seen(scene, p, n, toward):
    """Whether each surface point can be seen from a direction. Edge-on counts:
    a level surface seen from the side is a line at the right height."""
    out = n @ toward > -0.02
    if out.any():
        org = (p[out] + OFFSET * n[out]).astype(np.float32)
        out[out] = np.asarray(scene.run(org, np.broadcast_to(toward, org.shape).astype(np.float32).copy())) < 0
    return out


def unclear_depths(ref, angles, inches_per_unit, edge_deg=25.0):
    """Surfaces whose depth no figure shows. `angles` holds (name, azimuth, elevation).
    Returns [(view name, area mm2, x mm, y mm)], largest first."""
    scene, out = _scene(ref), []
    directions = [_toward(az, el) for _, az, el in angles]
    for (name, az, el), own in zip(angles, directions):
        if np.abs(own).max() < 1 - 1e-6:
            continue                                    # slanted views show depth themselves
        v = _View(ref, name, az, el, inches_per_unit, edge_deg)
        fresh = lambda d: SLANT < math.degrees(math.acos(np.clip(own @ d, -1, 1))) < 90.01
        shown = np.zeros(len(v.p), dtype=bool)
        for d in filter(fresh, directions):
            shown[~shown] = _seen(scene, v.p[~shown], v.n[~shown], d)
        shown |= _on_a_shown_plane(v, shown)
        shown |= (np.bincount(v.surface, shown) >= SHARE * np.bincount(v.surface))[v.surface]
        possible = np.zeros(len(v.p), dtype=bool)
        for d in filter(fresh, SLANTED):
            k = ~shown & ~possible
            possible[k] = _seen(scene, v.p[k], v.n[k], d)
        # If part of a flat surface could be shown, its depth could be.
        possible |= ~shown & _on_a_shown_plane(v, possible)
        lab, count = ndimage.label(v.grid(possible & ~shown))
        inner = ndimage.distance_transform_edt(lab > 0) * v.h * v.mm * 2
        for i in range(1, count + 1):
            m = lab == i
            area = float(m.sum() * v.cell_mm2)
            if area >= AREA_MM2 and inner[m].max() >= WIDTH_MM:
                r, c = np.nonzero(m)
                out.append((name, area, (v.x0 + c.mean() * v.h) * v.mm, (v.y0 + r.mean() * v.h) * v.mm))
    return sorted(out, key=lambda q: -q[1])


def _on_a_shown_plane(v, shown):
    """Points level with a shown point of the same surface: seeing a corner of a flat
    floor settles the depth of all of it."""
    out = np.zeros(len(shown), dtype=bool)
    if not shown.any():
        return out
    order = np.argsort(v.surface, kind="stable")
    for idx in np.split(order, np.flatnonzero(np.diff(v.surface[order])) + 1):
        s, u = idx[shown[idx]], idx[~shown[idx]]
        if len(s) == 0 or len(u) == 0:
            continue
        s = s[:: max(len(s) // 60, 1)]
        level = np.abs(np.einsum("uk,suk->su", v.n[u], v.p[s][:, None] - v.p[u][None])) < 2e-3
        out[u] = (level & (v.n[s] @ v.n[u].T > math.cos(math.radians(SAME_PLANE_DEG)))).any(axis=0)
    return out


def unshaded_curves(ref, views, angles, inches_per_unit, edge_deg=25.0):
    """Curved surfaces without any shading line, in the same form as unclear_depths.
    `views` holds the drawn shading of each view, as polylines in part units."""
    out = []
    for (name, az, el), lines in zip(angles, views):
        v = _View(ref, name, az, el, inches_per_unit, edge_deg)
        ink = np.zeros(v.shape, dtype=bool)
        for line in lines:
            q = np.asarray(line, dtype=float) / ref.size
            t = np.linspace(0, 1, 1 + int(np.ceil(np.hypot(*np.diff(q, axis=0).T).max() / v.h * 2)))[:, None, None]
            q = (q[:-1] * (1 - t) + q[1:] * t).reshape(-1, 2)
            c, r = np.rint((q - [v.x0, v.y0]) / v.h).astype(int).T
            k = (r >= 0) & (c >= 0) & (r < v.shape[0]) & (c < v.shape[1])
            ink[r[k], c[k]] = True
        surface, normal = v.grid(v.surface + 1), np.zeros(v.shape + (3,))
        normal.reshape(-1, 3)[v.hit] = v.n
        for i in np.flatnonzero(np.bincount(surface.ravel()) * v.cell_mm2 >= CURVED_WIDTH_MM ** 2):
            if i == 0:
                continue
            m = surface == i
            if ink[m].any():
                continue
            n = normal[m]
            # A flat face with rounded edges is judged by its edges alone.
            sample = n[:: max(len(n) // 300, 1)]
            near = n @ sample.T > math.cos(math.radians(SAME_PLANE_DEG))
            bent = m.copy()
            bent[m] = ~near[:, near.sum(axis=0).argmax()]
            if ndimage.distance_transform_edt(np.pad(bent, 1)).max() * 2 * v.h * v.mm < CURVED_WIDTH_MM:
                continue
            mean = n.mean(axis=0) / np.linalg.norm(n.mean(axis=0))
            if np.degrees(np.arccos(np.clip(np.percentile(n @ mean, 5), -1, 1))) * 2 > CURVED_DEG:
                r, c = np.nonzero(m)
                out.append((name, float(m.sum() * v.cell_mm2), (v.x0 + c.mean() * v.h) * v.mm, (v.y0 + r.mean() * v.h) * v.mm))
    return sorted(out, key=lambda q: -q[1])
