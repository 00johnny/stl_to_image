"""
parts.py — The parts the drawings are tested on.

Made in code   built here on demand, so nothing has to be stored
Real models    ten openly licensed files from the Thingi10K collection, downloaded
               once and checked against a fixed hash (credits in README.md)
Your own files anything put in readiness/own_parts/ (ignored by git)
"""

from __future__ import annotations

import hashlib
import os
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np
import trimesh
from manifold3d import CrossSection, Manifold, Mesh, OpType

HERE = Path(__file__).resolve().parent
CACHE = HERE / "downloads"
OWN = HERE / "own_parts"
THINGI = ("https://huggingface.co/datasets/Thingi10K/Thingi10K/resolve/"
          "2d5d3b2f3cd3711028ad75b12788c13b25559ec6/raw_meshes/")


@dataclass
class Part:
    name: str
    kind: str                       # what it tests, as shown on the scorecard
    source: str                     # "made", "real" or "own"
    load: Callable[[], bytes]
    edge_deg: float = 25.0          # surfaces meeting at more than this need a line
    min_step: float = 5e-4          # smallest depth step that needs one (share of part size)
    truth: Callable[[], bytes] | None = None    # the same part without the scanner's faults, if known
    rough: bool = False             # a real scan: its own bumps need no line, only the shape beneath them
    tolerance_mm: float = 0.27      # how far out of place a line may be on the sheet


# ── Made in code ─────────────────────────────────────────────────────────────

def _mesh(solid: Manifold) -> trimesh.Trimesh:
    m = solid.to_mesh()
    return trimesh.Trimesh(np.asarray(m.vert_properties)[:, :3], np.asarray(m.tri_verts), process=False)


def _stl(*bodies) -> bytes:
    """STL of one or more bodies, left as separate shells."""
    meshes = [_mesh(b) if isinstance(b, Manifold) else b for b in bodies]
    return trimesh.util.concatenate(meshes).export(file_type="stl")


def _box(x, y, z, at=(0, 0, 0)):
    return Manifold.cube((x, y, z), True).translate(at)


def _rod(r, h, at=(0, 0, 0), axis="z", n=96, r2=None):
    c = Manifold.cylinder(h, r, r if r2 is None else r2, n, True)
    if axis == "x":
        c = c.rotate((0, 90, 0))
    elif axis == "y":
        c = c.rotate((90, 0, 0))
    return c.translate(at)


def _round_rect(x, y, r, n=64):
    corner = CrossSection.circle(r, n)
    return CrossSection.batch_hull([corner.translate((sx * (x / 2 - r), sy * (y / 2 - r)))
                                    for sx in (-1, 1) for sy in (-1, 1)])


def _text(s, size, depth):
    from matplotlib.font_manager import FontProperties
    from matplotlib.textpath import TextPath
    rings = TextPath((0, 0), s, size=size, prop=FontProperties(family="DejaVu Sans", weight="bold")).to_polygons()
    flat = CrossSection([np.asarray(r)[-2::-1] for r in rings])     # fonts wind the other way: unturned, nothing is left
    lo_x, lo_y, hi_x, hi_y = flat.bounds()
    return flat.translate((-(lo_x + hi_x) / 2, -(lo_y + hi_y) / 2)).extrude(depth)


def _thread(r_minor, r_major, pitch, length, n=72):
    """Real helical thread. The mesh follows the helix, as a CAD export does."""
    corners = [(0.0, r_minor), (0.12, r_minor), (0.45, r_major), (0.57, r_major)]   # height in pitches, radius
    k, rows = len(corners), (int(length / pitch) + 4) * len(corners)
    j, i = np.meshgrid(np.arange(rows + 1), np.arange(n), indexing="ij")
    height = np.array([c[0] for c in corners])[j % k] + j // k + i / n
    r, a = np.array([c[1] for c in corners])[j % k], 2 * np.pi * i / n
    V = np.column_stack([(r * np.cos(a)).ravel(), (r * np.sin(a)).ravel(), (height * pitch).ravel()])
    ids = np.arange((rows + 1) * n).reshape(rows + 1, n)
    F = []
    for c in range(n):                      # after a full turn, meet the row one pitch up
        up = 0 if c < n - 1 else k
        left, right = ids[:, c], ids[:, (c + 1) % n]
        if up:
            right = np.r_[right[up:], np.full(up, -1)]
        for q in range(rows - up):
            F += [(left[q], right[q], right[q + 1]), (left[q], right[q + 1], left[q + 1])]
    # Close both ends with a fan, then cut the untidy ends off square.
    edges = {}
    for f in F:
        for p, q in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            if edges.pop((q, p), None) is None:
                edges[(p, q)] = True
    V = np.vstack([V, [0, 0, 0], [0, 0, height.max() * pitch]])
    middle = height.max() * pitch / 2
    F += [(q, p, len(V) - 2 if V[p, 2] < middle else len(V) - 1) for p, q in edges]
    body = Manifold(Mesh(vert_properties=V.astype(np.float32), tri_verts=np.array(F, np.uint32)))
    whole = Manifold.cylinder(length, 3 * r_major).translate((0, 0, 1.6 * pitch))
    return (body ^ whole).translate((0, 0, -1.6 * pitch))


def bracket():
    plate = _round_rect(60, 40, 6).extrude(5).translate((0, 0, -2.5))
    wall = _box(5, 40, 40, (-27.5, 0, 20))
    rib = CrossSection([[(0, 0), (26, 0), (0, 26)]]).extrude(5).rotate((90, 0, 0)).translate((-25.5, 2.5, 2))
    out = plate + wall + rib
    for y in (-13, 13):
        out -= _rod(3.2, 20, (12, y, 0)) + _rod(6, 3, (12, y, 2.5))
        out -= _rod(4, 20, (-27.5, y, 26), "x")
    return _stl(out)


def bolt():
    head = CrossSection.circle(9.2, 6).extrude(7)
    cone = _rod(12.5, 7, (0, 0, 3.5), r2=7.0) ^ _box(40, 40, 7, (0, 0, 3.5))
    thread = _thread(4.1, 5.0, 1.5, 34).translate((0, 0, -34))
    return _stl((head ^ (cone + _rod(9.5, 5.5, (0, 0, 2.75)))) + thread)


def nut():
    body = CrossSection.circle(9.2, 6).extrude(8)
    return _stl(body - _thread(4.2, 5.1, 1.5, 12).translate((0, 0, -2)))


def enclosure():
    outer = _round_rect(80, 50, 5).extrude(28)
    inner = _round_rect(78.4, 48.4, 4.2).extrude(28).translate((0, 0, 0.8))
    out = outer - inner
    for x in np.arange(-24, 25, 4):
        out -= _box(1.6, 10, 14, (x, -25, 14))
    for x in (-34, 34):
        for y in (-19, 19):
            out += _rod(2.6, 20, (x, y, 10.5)) - _rod(1.2, 24, (x, y, 16))
    return _stl(out - _rod(5, 10, (40, 0, 15), "x"))


def nameplate():
    plate = _round_rect(90, 30, 3).extrude(2)
    return _stl(plate + _text("MODEL 7", 11, 0.6).translate((0, 6, 2)) - _text("SN 00418-2261 REV C", 4.2, 0.5).translate((0, -5, 1.5))
                - _text("PAT. PENDING", 2.4, 0.5).translate((0, -11, 1.5)))


def overlapping_assembly():
    """Bodies pushed into each other but never joined, as many CAD exports are."""
    return _stl(_box(40, 40, 14, (0, 0, -7)), _rod(8, 50, (0, 0, 15)), _rod(5, 60, (0, 0, 26), "x"),
                Manifold.sphere(9, 96).translate((0, 0, 42)))


def slanted_assembly():
    """Overlapping bodies that meet at odd angles and along curves."""
    pipe = _rod(7, 60, n=128)
    branch = _rod(4.5, 40, (0, 0, 20), n=128).rotate((38, 0, 25)).translate((0, 0, -4))
    ring = CrossSection.circle(2.2, 48).translate((8, 0)).revolve(128).rotate((12, 0, 0)).translate((0, 0, -16))
    cone = _rod(14, 14, (0, 0, -30), n=128, r2=8)
    return _stl(pipe, branch, ring, cone, Manifold.sphere(9, 128).translate((0, 0, 29)))


def flush_assembly():
    """Two blocks side by side with level faces, and a lid resting on them."""
    return _stl(_box(30, 40, 20, (-15, 0, 0)), _box(30, 40, 20, (15, 0, 0)), _box(50, 30, 4, (0, 0, 12)))


def gearbox():
    def gear(teeth, m, h, hole):
        r, k = teeth * m / 2, []
        for i in range(teeth):
            for a, rr in ((-.27, r - 1.2 * m), (-.17, r + m), (.17, r + m), (.27, r - 1.2 * m)):
                t = 2 * np.pi * (i + a) / teeth
                k.append((rr * np.cos(t), rr * np.sin(t)))
        return CrossSection([np.array(k)]).extrude(h) - _rod(hole, 3 * h)
    big, small = gear(32, 1.5, 8, 5), gear(14, 1.5, 8, 3).rotate((0, 0, 360 / 28)).translate((36.2, 0, 0))
    base = _round_rect(100, 60, 8).extrude(4).translate((12, 0, -6))
    return _stl(big, small, base, _rod(4.6, 20, (0, 0, 6)), _rod(2.6, 20, (36.2, 0, 6)))


def _implicit(f, size, edge):
    return Manifold.level_set(f, (-size[0], -size[1], -size[2], size[0], size[1], size[2]), edge)


def organic_blob():
    c = np.array([[0, 0, 0], [12, 4, 6], [-10, 6, 9], [3, -9, 14], [-4, 3, -12]], float)
    r = np.array([12, 7, 6.5, 6, 8], float)

    def f(x, y, z):
        d = np.sum((c - (x, y, z)) ** 2, axis=1)
        return float(np.sum(r * r / np.maximum(d, 1e-6)) - 1.35)
    return _stl(_implicit(f, (32, 32, 34), 1.0))


def ergonomic_grip():
    def f(x, y, z):
        w = 11 + 1.6 * np.cos(z * 0.42) + 0.004 * z * z
        return float(1.0 - (np.abs(x / w) ** 2.4 + np.abs((y - 0.004 * z * z) / (0.72 * w)) ** 2.4)
                     - max(0.0, abs(z) - 36) ** 2 / 60.0)
    return _stl(_implicit(f, (24, 24, 46), 1.1))


def sphere_and_torus():
    ring = CrossSection.circle(4, 48).translate((18, 0)).revolve(128)
    return _stl(ring, Manifold.sphere(11, 128))


def turned_barb():
    prof = [(0, 0), (4, 0), (4, 3), (6, 8), (5, 8), (7, 14), (5, 14), (8, 21), (5.5, 21), (5.5, 26), (12, 26),
            (12, 29), (9, 33), (9, 44), (8, 45), (0, 45)]
    return _stl(CrossSection([prof]).revolve(128) - _rod(2.5, 120))


def heat_sink():
    out = _box(60, 60, 4)
    for x in np.linspace(-29.2, 29.2, 21):
        out += _box(0.8, 60, 22, (x, 0, 12))
    return _stl(out)


def perforated_plate():
    out = _round_rect(100, 60, 5).extrude(2)
    holes = [_rod(1.8, 8, (x + (2.75 if j % 2 else 0), y, 1), n=32)
             for j, y in enumerate(np.arange(-24, 25, 4.8)) for x in np.arange(-44, 42, 5.5)]
    return _stl(out - Manifold.batch_boolean(holes, OpType.Add))


def v_grooves():
    """Grooves from narrow to wide: each has one line at the very bottom."""
    out = _box(100, 60, 20)
    for x, w in zip(np.linspace(-45.3, 44.1, 14), np.linspace(0.5, 3.0, 14)):
        out -= CrossSection([np.array([(-w, 1), (0, -6), (w, 1)])]).extrude(80).rotate((90, 0, 0)).translate((x, 40, 10))
    return _stl(out)


def shallow_steps():
    """Raised areas only 0.1 to 0.4 mm high on a 100 mm plate, and shallow engraving."""
    out = _box(100, 60, 5)
    for i, h in enumerate((0.1, 0.2, 0.4)):
        out += _box(18, 40, 1, (-34 + i * 26, 0, 2 + h))
    return _stl(out - _box(8, 40, 1, (43, 0, 2.9)))


def low_angle_facets():
    """Flat faces that meet at only 12 to 20 degrees. A person would draw every one."""
    base = [(-40, -25), (40, -25), (40, 25), (-40, 25)]
    top = [(-22, -9), (22, -9), (22, 9), (-22, 9)]
    pts = [(x, y, 0) for x, y in base] + [(x, y, 8) for x, y in base] + [(x, y, 12.5) for x, y in top]
    return _stl(Manifold.hull_points(np.array(pts, float)))


def spring():
    n, turns = 40, 7
    t = np.linspace(0, 2 * np.pi * turns, turns * 72 + 1)
    c = np.column_stack([14 * np.cos(t), 14 * np.sin(t), 7 * t / (2 * np.pi)])
    d = np.gradient(c, axis=0)
    d /= np.linalg.norm(d, axis=1)[:, None]
    u = np.column_stack([np.cos(t), np.sin(t), 0 * t])
    v = np.cross(d, u)
    a = 2 * np.pi * np.arange(n) / n
    V = (c[:, None] + 1.6 * (np.cos(a)[None, :, None] * u[:, None] + np.sin(a)[None, :, None] * v[:, None])).reshape(-1, 3)
    i, j = np.meshgrid(np.arange(len(t) - 1), np.arange(n), indexing="ij")
    p, q = i * n + j, i * n + (j + 1) % n
    F = np.concatenate([np.stack([p, q, p + n], -1).reshape(-1, 3), np.stack([q, q + n, p + n], -1).reshape(-1, 3)])
    last = (len(t) - 1) * n
    k = np.arange(1, n - 1)
    F = np.concatenate([F, np.column_stack([0 * k, k + 1, k]), np.column_stack([0 * k + last, last + k, last + k + 1])])
    mesh = trimesh.Trimesh(V, F, process=False)
    mesh.fix_normals()
    return _stl(mesh)


def long_rod():
    rod = _rod(2.5, 200, axis="x") - _box(20, 10, 2, (95, 0, 2))
    return _stl(rod - _rod(1, 20, (-94, 0, 0)))


def open_sheet():
    """A bent sheet with no thickness: open edges, seen from both sides."""
    x, y = np.meshgrid(np.linspace(-30, 30, 61), np.linspace(-20, 20, 41))
    z = np.where(x < 0, 0.0, 9 * (1 - np.cos(np.clip(x, 0, None) / 19.0)))
    V = np.column_stack([x.ravel(), y.ravel(), z.ravel()])
    i = np.arange(41 * 61).reshape(41, 61)
    a, b, c, d = i[:-1, :-1].ravel(), i[:-1, 1:].ravel(), i[1:, 1:].ravel(), i[1:, :-1].ravel()
    F = np.concatenate([np.column_stack([a, b, c]), np.column_stack([a, c, d])])
    return _stl(trimesh.Trimesh(V, F, process=False))


def _scan_block(relief):
    """A block with a hole, a round boss, and a ring and a bar cut `relief` deep."""
    out = _box(50, 30, 12) - _rod(3.5, 20, (17, -7, 0)) + _rod(5, 5, (17, 7, 8.5))
    ring = _rod(8, 10, (-12, 0, 11 - relief)) - _rod(6, 10, (-12, 0, 11 - relief))
    return out - ring - _box(2, 18, 10, (4, 0, 11 - relief))


def scanned_block(relief=1.5, noise=0.05, edge=0.45):
    """The same block as a scanner sees it: small even triangles, soft edges, rough surface."""
    def f(x, y, z):
        box = min(25 - abs(x), 15 - abs(y), 6 - abs(z))
        boss = min(5 - np.hypot(x - 17, y - 7), z, 11 - z)
        hole = np.hypot(x - 17, y + 7) - 3.5
        ring = min(8 - np.hypot(x + 12, y), np.hypot(x + 12, y) - 6, z - 6 + relief)
        bar = min(1 - abs(x - 4), 9 - abs(y), z - 6 + relief)
        return float(min(max(box, boss), hole, -ring, -bar))
    m = _mesh(_implicit(f, (26.03, 16.07, 12.11), edge))
    m.vertices += m.vertex_normals * np.random.default_rng(5).normal(0, noise, len(m.vertices))[:, None]
    return _stl(m)


def noisy_scan(clean=False):
    """A smooth part as a cheap scanner sees it: rough surface, gaps, loose specks.
    `clean` gives what a perfect scanner would see of the same areas."""
    rng = np.random.default_rng(7)
    m = trimesh.load(trimesh.util.wrap_as_stream(organic_blob()), file_type="stl")
    m = m.subdivide()
    exact = m.vertices.copy()
    m.vertices += m.vertex_normals * rng.normal(0, 0.05, len(m.vertices))[:, None]
    keep = np.ones(len(m.faces), bool)
    for p in m.triangles_center[rng.choice(len(m.faces), 7, replace=False)]:
        keep &= np.linalg.norm(m.triangles_center - p, axis=1) > rng.uniform(0.6, 2.2)
    m.update_faces(keep)
    if clean:
        m.vertices = exact
        return _stl(m)
    specks = [trimesh.creation.icosphere(1, 0.25).apply_translation(p) for p in rng.uniform(-24, 24, (12, 3))]
    return _stl(m, *specks)


MADE = [
    Part("Bracket", "Machined part, countersunk holes", "made", bracket),
    Part("Hex bolt", "Screw thread", "made", bolt),
    Part("Hex nut", "Internal thread", "made", nut),
    Part("Vented enclosure", "Thin walls", "made", enclosure),
    Part("Nameplate", "Tiny text", "made", nameplate),
    Part("Overlapping assembly", "Bodies pushed into each other", "made", overlapping_assembly),
    Part("Slanted assembly", "Bodies crossing at odd angles", "made", slanted_assembly),
    Part("Flush assembly", "Bodies resting against each other", "made", flush_assembly),
    Part("Gear pair on base", "Assembly, gear teeth", "made", gearbox),
    Part("Organic blob", "Organic shape", "made", organic_blob, min_step=5e-3),
    Part("Ergonomic grip", "Organic shape", "made", ergonomic_grip, min_step=5e-3),
    Part("Ball in ring", "Curved surfaces only", "made", sphere_and_torus, min_step=5e-3),
    Part("Hose barb", "Turned part", "made", turned_barb),
    Part("Heat sink", "Closely spaced thin walls", "made", heat_sink),
    Part("Perforated plate", "Many small holes", "made", perforated_plate),
    Part("Grooved block", "Lines at the bottom of V-grooves", "made", v_grooves),
    Part("Shallow steps", "Raised areas a hair high", "made", shallow_steps),
    Part("Low-angle facets", "Faces that meet at a shallow angle", "made", low_angle_facets, edge_deg=10.0),
    Part("Coil spring", "Curves that hide each other", "made", spring, min_step=5e-3),
    Part("Long rod", "Extreme proportions", "made", long_rod),
    Part("Bent sheet", "Surface with no thickness", "made", open_sheet),
    Part("Simulated scan", "Messy scan", "made", noisy_scan, min_step=1e-2, truth=lambda: noisy_scan(clean=True),
         tolerance_mm=0.6),
    Part("Scanned block", "Scan of a machined part", "made", scanned_block, truth=lambda: _stl(_scan_block(1.5)),
         tolerance_mm=0.8),      # corners are cut by up to one triangle, which is this size
]


# ── Real models ──────────────────────────────────────────────────────────────

def _fetch(file_id: str, sha256: str) -> bytes:
    path = CACHE / f"{file_id}.stl"
    if not path.exists():
        CACHE.mkdir(exist_ok=True)
        with urllib.request.urlopen(THINGI + f"{file_id}.stl", timeout=120) as r:
            data = r.read()
        tmp = path.with_suffix(".part")
        tmp.write_bytes(data)
        os.replace(tmp, path)
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha256:
        path.unlink()
        raise RuntimeError(f"Downloaded model {file_id} is not the expected file; it was removed. Try again.")
    return data


def _real(name, kind, file_id, sha256, **kw):
    return Part(name, kind, "real", lambda: _fetch(file_id, sha256), **kw)


REAL = [
    _real("Mouse skull", "Micro-CT scan", "63788",
          "be5b6f9f1d6f1c390ef1d4fd16fae6cf45082ec721088f6aed4ecc2c11dc1c80", min_step=0.01, rough=True),
    _real("Anatomical heart", "Organic scan", "65904",
          "1ec1d4c646bbe39c61963cca16199df11c8740b100b5621f5eb4ba08913a9212", min_step=0.01, rough=True),
    _real("Statue, rough scan", "Messy open scan, 165,000 triangles", "131487",
          "d70bd99627700f6860fd6bf641c5d344c5423fa84b809d2fddf31fa70f15943d", min_step=0.01, rough=True),
    _real("Bottle and screw cap", "Assembly, thread, 393,000 triangles", "161438",
          "9771479685abc9abe0d91acef3f853f9d3b0a07131d82c6f4a20b388b8311ab1"),
    _real("Auger screw", "Helical blade, damaged mesh", "83003",
          "026173b9e1482c877f4f0364ee20729bb87e40c92781ea16a0bb3cee4eae8bde"),
    _real("Toy gearbox", "Assembly, damaged mesh", "45137",
          "e8b38ca90f1c6c488fda1b4405b4c4af5e0b48acc3a3036d3ff3e519f534f634"),
    _real("Cat gear case", "Thin walls, damaged mesh", "71710",
          "5f670cbcd4a001d27ae400afed7511668abc3d800e4246b166b5d0a5534fa01c"),
    _real("Rose vase", "Organic shape", "124039",
          "dd5df7833ef28f9316f7f36fda697b14d65c4de2491155e57233d7bc813f6a77", min_step=0.005),
    _real("Planetary set bolts", "Several threads", "84162",
          "7f09db8345a2a454e1b4d4563627c8b7d636a1af53efb64d7b0237b7c1418a16"),
    _real("Night light cover", "Text, badly damaged mesh", "41940",
          "e7e7be6acd446f9acefc693b3217159ba863b09c90639c1ee8ba91d58800be1f"),
]


# ── Your own files ───────────────────────────────────────────────────────────

def own_parts():
    files = sorted(p for p in OWN.glob("*") if p.suffix.lower() == ".stl") if OWN.exists() else []
    return [Part(p.stem.replace("_", " "), "Your own part", "own", p.read_bytes) for p in files]


def all_parts(sources=("own", "made", "real")):
    return [p for p in own_parts() + MADE + REAL if p.source in sources]
