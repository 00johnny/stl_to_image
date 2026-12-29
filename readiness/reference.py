"""
reference.py — Works out which lines a drawing should contain, and compares.

This deliberately shares no code with patent_drawing.py. The drawing engine picks
edges from the mesh and hides them with a depth buffer. Here rays are cast at the
part instead, and a line is expected wherever two neighbouring rays land on
surfaces that do not join smoothly: empty space against the part, one surface in
front of another, or a sharp change of angle. A mistake in one method is
therefore unlikely to be repeated in the other.

Every place is sorted into one of three classes:
  must   a line has to be drawn here
  may    borderline (an angle close to the limit, a hair-thin step): either is fine
  (none) smooth surface or empty paper: a line here is false
"""

from __future__ import annotations

import io
import math
from dataclasses import dataclass, field

import numpy as np
import trimesh
from embreex.mesh_construction import TriangleMesh
from embreex.rtcore_scene import EmbreeScene
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

MM_PER_PT = 25.4 / 72.0
TOLERANCE_MM = 0.27     # a line this far off still counts as in place (about its own width)
VISIBLE_MM = 1.0        # an error at least this long on the sheet can be seen by eye
STEP_MM = 0.12          # distance between rays on the sheet
MAX_RAYS_ACROSS = 1400
ANGLE_MARGIN = 3.0      # degrees either side of the edge angle that count as borderline
SLIVER_MM = 0.05        # a change of angle has to outlast this distance on either side
BUMP_MM = 1.5           # on a rough scan, the surface is averaged this far to either side
HAIR = 1e-5             # depth steps below this share of the part's size are rounding


def view_axes(azimuth_deg, elevation_deg):
    """Page right, page up and the direction towards the viewer. Front looks along +Y."""
    az, el = math.radians(azimuth_deg), math.radians(elevation_deg)
    toward = np.array([math.sin(az) * math.cos(el), -math.cos(az) * math.cos(el), math.sin(el)])
    right = np.array([math.cos(az), math.sin(az), 0.0])
    return right, np.cross(toward, right), toward


def _orientation(up_axis, rotation_deg):
    """Matrix that stands the part up: Y to Z if asked, then a turn about Z."""
    a = math.radians(rotation_deg)
    spin = np.array([[math.cos(a), -math.sin(a), 0], [math.sin(a), math.cos(a), 0], [0, 0, 1.0]])
    return spin @ np.array([[1.0, 0, 0], [0, 0, -1], [0, 1, 0]]) if up_axis == "y" else spin


class Reference:
    """The part, ready to have rays cast at it."""

    def __init__(self, stl_bytes: bytes, centre_of: bytes | None = None, up_axis="z", rotation_deg=0.0):
        """`centre_of`: another file whose middle the views are centred on.
        `up_axis` and `rotation_deg`: how the part is stood up before it is drawn."""
        turn = _orientation(up_axis, rotation_deg)
        load = lambda data: np.asarray(trimesh.load(io.BytesIO(data), file_type="stl", force="mesh", process=False).triangles,
                                       dtype=np.float64) @ turn.T
        tri = load(stl_bytes)
        n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        length = np.linalg.norm(n, axis=1)
        ok = length > 0
        self.tri = tri[ok]
        self.normal = n[ok] / length[ok, None]
        lo, hi = self.tri.min(axis=(0, 1)), self.tri.max(axis=(0, 1))
        self.size = float(np.linalg.norm(hi - lo)) / 2.0
        if centre_of is not None:
            whole = load(centre_of)
            lo, hi = whole.min(axis=(0, 1)), whole.max(axis=(0, 1))
        self.tri = self.tri - (lo + hi) / 2.0

    def camera(self, azimuth, elevation):
        return Camera(self, azimuth, elevation)


class Camera:
    def __init__(self, ref: Reference, azimuth, elevation):
        axes = np.stack(view_axes(azimuth, elevation), axis=1)
        self.tri = (ref.tri @ axes) / ref.size          # x right, y up, z towards the viewer
        n = ref.normal @ axes
        self.n = np.where(n[:, 2:] < 0, -n, n)          # as seen, whichever way it was wound
        self.size = ref.size
        self.lo, self.hi = self.tri.min(axis=(0, 1))[:2], self.tri.max(axis=(0, 1))[:2]
        self.scene = EmbreeScene(robust=True)
        TriangleMesh(self.scene, self.tri.astype(np.float32))

    def cast(self, xy):
        """Triangle hit by each ray (-1 for none) and its exact depth."""
        org = np.column_stack([xy, np.full(len(xy), 3.0)]).astype(np.float32)
        direction = np.zeros_like(org)
        direction[:, 2] = -1.0
        tri = np.asarray(self.scene.run(org, direction)).astype(np.int64)
        z = np.full(len(xy), -np.inf)
        h = tri >= 0
        t, n = self.tri[tri[h]], self.n[tri[h]]
        nz = np.maximum(n[:, 2], 1e-9)
        d = xy[h] - t[:, 0, :2]
        zz = t[:, 0, 2] - (n[:, 0] * d[:, 0] + n[:, 1] * d[:, 1]) / nz
        z[h] = np.clip(zz, t[:, :, 2].min(axis=1), t[:, :, 2].max(axis=1))
        return tri, z

    def edge_on_near(self, xy, tol):
        """Whether each point lies on a surface that is seen exactly edge-on."""
        t = self.tri[self.n[:, 2] < 1e-6][:, :, :2]
        if len(t) == 0:
            return np.zeros(len(xy), dtype=bool)
        pts, _, _ = sample_lines(t[:, [0, 1, 2, 0]], tol)
        return cKDTree(pts).query(xy)[0] <= tol

    def compare(self, a, ta, za, b, tb, zb):
        """Angle between two hits in degrees, depth step, and whether one is empty.
        Depth that either surface would cover anyway by its own slope is no step."""
        empty = (ta < 0) != (tb < 0)
        both = (ta >= 0) & (tb >= 0)
        angle, step = np.zeros(len(ta)), np.zeros(len(ta))
        na, nb, d, dz = self.n[ta[both]], self.n[tb[both]], b[both] - a[both], zb[both] - za[both]
        angle[both] = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", na, nb), -1.0, 1.0)))
        off = [np.abs(dz + np.einsum("ij,ij->i", n[:, :2], d) / np.maximum(n[:, 2], 1e-9)) for n in (na, nb)]
        step[both] = np.minimum(np.minimum(*off), np.abs(dz))
        return angle, step, empty

    def locate(self, a, ta, za, b, tb, zb, rounds=14):
        """Close in on the biggest change between each pair of points by halving."""
        a, b = a.copy(), b.copy()
        ta, za, tb, zb = ta.copy(), za.copy(), tb.copy(), zb.copy()

        def score(p0, t0, z0, p1, t1, z1):
            angle, step, empty = self.compare(p0, t0, z0, p1, t1, z1)
            return angle / 90.0 + np.minimum(step * 200.0, 5.0) + 20.0 * empty

        for _ in range(rounds):
            m = (a + b) / 2.0
            tm, zm = self.cast(m)
            left = score(a, ta, za, m, tm, zm) >= score(m, tm, zm, b, tb, zb)
            b[left], tb[left], zb[left] = m[left], tm[left], zm[left]
            r = ~left
            a[r], ta[r], za[r] = m[r], tm[r], zm[r]
        return (a + b) / 2.0, *self.compare(a, ta, za, b, tb, zb)


@dataclass
class ViewCheck:
    name: str
    expected_mm: float                  # length of line that has to be there
    drawn_mm: float
    missing_mm: float
    false_mm: float
    missing: list = field(default_factory=list)     # visible errors: (length mm, x mm, y mm)
    false: list = field(default_factory=list)
    points: dict = field(default_factory=dict)      # for pictures, page mm

    @property
    def ok(self):
        return not self.missing and not self.false


def _groups(points, reach):
    """Clusters of nearby points as (extent, centre x, centre y, indices)."""
    if len(points) == 0:
        return []
    pairs = cKDTree(points).query_pairs(reach, output_type="ndarray")
    n = len(points)
    _, label = connected_components(coo_matrix((np.ones(len(pairs)), (pairs[:, 0], pairs[:, 1])), shape=(n, n)),
                                    directed=False)
    order = np.argsort(label, kind="stable")
    out = []
    for idx in np.split(order, np.flatnonzero(np.diff(label[order])) + 1):
        p = points[idx]
        out.append((float(np.hypot(*(p.max(axis=0) - p.min(axis=0)))), *p.mean(axis=0).tolist(), idx))
    return sorted(out, key=lambda g: -g[0])


def sample_lines(lines, step):
    """Points along polylines, and the unit direction and length each stands for."""
    pts, dirs, lens = [np.zeros((0, 2))], [np.zeros((0, 2))], [np.zeros(0)]
    for line in lines:
        p = np.asarray(line, dtype=np.float64)
        d = np.diff(p, axis=0)
        length = np.hypot(d[:, 0], d[:, 1])
        keep = length > 0
        p, d, length = p[:-1][keep], d[keep], length[keep]
        n = np.maximum(np.ceil(length / step), 1).astype(np.int64)
        i = np.repeat(np.arange(len(n)), n)
        t = (np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n) + 0.5) / n[i]
        pts.append(p[i] + t[:, None] * d[i])
        dirs.append(d[i] / length[i, None])
        lens.append(length[i] / n[i])
    return np.concatenate(pts), np.concatenate(dirs), np.concatenate(lens)


def check_view(ref: Reference, name, azimuth, elevation, lines, inches_per_unit,
               edge_deg=25.0, min_step=5e-4, rough=False,
               tolerance_mm=TOLERANCE_MM) -> ViewCheck:
    """Compare drawn `lines` (polylines in part units, centred on the part) with the part.

    edge_deg  surfaces meeting at more than this angle need a line between them
    min_step  a depth step above this share of the part's size needs a line. Small for
              machined parts, larger for scans, where the smallest folds are noise.
    rough     the part is a scan. A bump needs no line, though one on it is not false: it
              needs one where the surface, averaged over BUMP_MM, turns by more than edge_deg
    tolerance_mm  how far out of place a line may be"""
    cam = ref.camera(azimuth, elevation)
    mm = inches_per_unit * 25.4 * ref.size              # sheet mm per camera unit
    span = float((cam.hi - cam.lo).max())
    h = max(STEP_MM / mm, span / MAX_RAYS_ACROSS)
    tol = tolerance_mm / mm
    borderline = edge_deg / 2.0 if rough else edge_deg - ANGLE_MARGIN

    # The odd offset keeps rays off edges that lie on round coordinates.
    x = np.arange(cam.lo[0] - 2.382 * h, cam.hi[0] + 3 * h, h)
    y = np.arange(cam.lo[1] - 2.618 * h, cam.hi[1] + 3 * h, h)
    X, Y = np.meshgrid(x, y)
    grid = np.column_stack([X.ravel(), Y.ravel()])
    T, Z = cam.cast(grid)
    index = np.arange(len(grid)).reshape(X.shape)
    pairs = np.concatenate([np.column_stack([index[:, :-1].ravel(), index[:, 1:].ravel()]),
                            np.column_stack([index[:-1].ravel(), index[1:].ravel()])])
    pairs = pairs[T[pairs[:, 0]] != T[pairs[:, 1]]]
    must_pt, may_pt = _classify(cam, grid[pairs[:, 0]], T[pairs[:, 0]], Z[pairs[:, 0]],
                                grid[pairs[:, 1]], T[pairs[:, 1]], Z[pairs[:, 1]], edge_deg, min_step,
                                SLIVER_MM / mm, BUMP_MM / mm if rough else 0.0)

    drawn, direction, length = sample_lines([np.asarray(l) / ref.size for l in lines], h / 2.0)

    # Missing: no ink near a place that needs it
    away = cKDTree(drawn).query(must_pt)[0] if len(drawn) else np.full(len(must_pt), np.inf)
    lost = must_pt[away > tol] if len(must_pt) else must_pt
    per_point = h * mm * math.pi / 4.0                  # average spacing of crossings on a line

    # False: ink with nothing to justify it. Look closer before calling it.
    known = np.concatenate([must_pt, may_pt])
    away = cKDTree(known).query(drawn)[0] if len(known) and len(drawn) else np.full(len(drawn), np.inf)
    suspect = np.flatnonzero(away > tol)
    if len(suspect):
        justified = np.zeros(len(suspect), dtype=bool)
        normal = np.column_stack([-direction[suspect, 1], direction[suspect, 0]])
        offsets = np.linspace(-tol, tol, 10)
        P = [drawn[suspect] + o * normal for o in offsets]
        hits = [cam.cast(p) for p in P]
        for i in range(len(offsets) - 1):
            differ = np.flatnonzero((hits[i][0] != hits[i + 1][0]) & ~justified)
            if len(differ) == 0:
                continue
            a, b = hits[i], hits[i + 1]
            _, angle, step, empty = cam.locate(P[i][differ], a[0][differ], a[1][differ],
                                               P[i + 1][differ], b[0][differ], b[1][differ])
            justified[differ] = empty | (step > HAIR) | (angle > borderline)
        # A surface with no thickness, seen edge-on, is a line that no ray can hit.
        blank = np.all([t < 0 for t, _ in hits], axis=0)
        if blank.any():
            justified[blank] |= cam.edge_on_near(drawn[suspect][blank], tol)
        suspect = suspect[~justified]
    bad = drawn[suspect]

    reach = max(3.0 * h, 0.4 / mm)
    big = lambda groups: [(g[0] * mm, g[1] * mm, g[2] * mm) for g in groups if g[0] * mm >= VISIBLE_MM]
    return ViewCheck(
        name, len(must_pt) * per_point, float(length.sum() * mm), len(lost) * per_point,
        float(length[suspect].sum() * mm), big(_groups(lost, reach)), big(_groups(bad, reach)),
        points={"must": must_pt * mm, "missing": lost * mm, "false": bad * mm})


def _classify(cam, a, ta, za, b, tb, zb, edge_deg, min_step, sliver, bump=0.0):
    # Only pairs that could hold a line are worth a closer look.
    angle, step, empty = cam.compare(a, ta, za, b, tb, zb)
    look = empty | (angle > edge_deg - 2 * ANGLE_MARGIN) | (step > HAIR)
    a, ta, za, b, tb, zb = (q[look] for q in (a, ta, za, b, tb, zb))
    if len(a) == 0:
        return np.zeros((0, 2)), np.zeros((0, 2))
    where, angle, step, empty = cam.locate(a, ta, za, b, tb, zb)
    sharp = angle > edge_deg + ANGLE_MARGIN
    # A stray triangle too thin to see can point anywhere. If the surface is the same
    # on both sides of it, no line is needed, though one does no harm either.
    along = (b - a) / np.linalg.norm(b - a, axis=1)[:, None]
    p, q = where[sharp] - sliver * along[sharp], where[sharp] + sliver * along[sharp]
    across, _, gap = cam.compare(p, *cam.cast(p), q, *cam.cast(q))
    sharp[sharp] = gap | (across > edge_deg / 2.0)
    if bump and sharp.any():
        sharp[sharp] = _turns_on_average(cam, where[sharp], along[sharp], bump, edge_deg + 2 * ANGLE_MARGIN)
    must = empty | (step > min_step) | sharp
    may = ~must & ((step > HAIR) | (angle > edge_deg - ANGLE_MARGIN))
    return where[must], where[may]


def _turns_on_average(cam, p, along, reach, angle_deg):
    """Whether the average surface turns sharply at each point. Averaged over patches half
    of `reach` deep, so single bumps cancel out. A tight bend, such as a thin rounded bone,
    turns as much on either side as at the point itself, and is no edge."""
    across = np.column_stack([-along[:, 1], along[:, 0]])
    mean = []
    for lo, hi in ((-1.0, -0.5), (-0.5, -0.05), (0.05, 0.5), (0.5, 1.0)):
        total = np.zeros((len(p), 3))
        for d in np.linspace(lo, hi, 5):
            for w in np.linspace(-0.5, 0.5, 7):
                t, _ = cam.cast(p + reach * (d * along + w * across))
                total[t >= 0] += cam.n[t[t >= 0]]
        mean.append(total / np.maximum(np.linalg.norm(total, axis=1), 1e-12)[:, None])
    turn = [np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", a, b), -1.0, 1.0))) for a, b in zip(mean[:-1], mean[1:])]
    return (turn[1] > angle_deg) & (turn[1] > 2.0 * np.maximum(turn[0], turn[2]))
