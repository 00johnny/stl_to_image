"""
patent_drawing.py — Convert STL files to patent-style line drawings.

Pipeline (all geometry, no AI, fully deterministic):
  1. Load STL -> trimesh, build edge adjacency once. If the surface is rough, as in
     a 3D scan, smooth it within the width of a line; crisp parts are left alone
  2. For each view: project vertices (orthographic by default)
  3. Classify edges: silhouette (front/back boundary), crease (sharp angle),
     open/non-manifold boundary
  4. Rasterise every triangle into a depth buffer (vectorised numpy)
  5. Hidden-line removal: sample each candidate edge against the depth buffer
     and keep only the visible runs
  6. Chain visible pieces into polylines
  7. Optional surface shading: contour lines that follow the surface, flat
     line hatching, or stippling
  8. Render with matplotlib -> PNG, SVG or PDF (vector)

A "standard" view set produces the seven views normally filed with a design
patent (perspective, front, rear, left, right, top, bottom), all orthographic
and all at one shared scale.
"""

from __future__ import annotations

import copy
import io
import math
import os
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from functools import lru_cache

import numpy as np
import trimesh
import matplotlib

matplotlib.use("Agg")  # headless
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.collections import LineCollection
from matplotlib.font_manager import FontProperties
from matplotlib.textpath import TextPath

matplotlib.rcParams["svg.fonttype"] = "none"   # keep labels as editable text
matplotlib.rcParams["pdf.fonttype"] = 42


# ─────────────────────────────────────────────────────────────────────────────
# Parameters
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class PartNumber:
    """A number beside a figure, with a lead line to a spot on the part: 37 CFR 1.84(p) and (q)."""
    number: str
    figure: str             # name of the view, such as "front". A single view counts as "perspective"
    at: tuple               # the spot, along the axes of the file, from the middle of the part
    offset: tuple           # from the spot to the middle of the number, in mm on the sheet: right, up


class DrawingParams:
    """All user-adjustable parameters."""

    def __init__(
        self,
        # What to draw
        view_mode: str = "single",         # "single" or "standard" (every side, plus perspective views)
        output_format: str = "png",        # "png", "svg" or "pdf"
        # Camera (single view, and the perspective view of the standard set)
        view_azimuth: float = 45.0,        # 0 = front, 90 = right, 180 = rear, 270 = left
        view_elevation: float = 30.0,      # 90 = top, -90 = bottom
        projection: str = "orthographic",  # "orthographic" or "perspective"
        fov_deg: float = 35.0,             # perspective only
        view_set: str = "all",             # standard set: "all" sides, or "main" (perspective, front, right, top)
        rear_perspective: bool = True,     # all sides: add FIG. 8, seen from behind and below
        # Model orientation
        up_axis: str = "z",                # which STL axis points up: "z" or "y"
        model_rotation_deg: float = 0.0,   # spin about the up axis to choose the "front"
        smoothing: str = "auto",           # "auto": only surfaces rough like a scan; "on" or "off"
        # Lines
        line_width_outline: float = 1.2,   # pt — outside of the object
        line_width_detail: float = 0.7,    # pt — every edge inside it
        crease_angle_deg: float = 25.0,    # min angle between faces to draw an edge
        min_line_px: float = 3.0,          # drop visible fragments shorter than this
        hlr_resolution: int = 2400,        # depth-buffer size (long side, px)
        # Surface shading
        shading: str = "none",             # "none", "contour", "hatch" or "stipple"
        light_azimuth: float = 135.0,      # on the page: 0 = right, 90 = up, 135 = upper left
        light_elevation: float = 45.0,     # toward the viewer
        hatch_angle: float = 45.0,         # degrees ("hatch" only)
        hatch_spacing: float = 5.0,        # pt between the sparsest shading lines / stipple cell
        # Output
        output_dpi: int = 300,
        image_width_inches: float = 6.0,
        image_height_inches: float = 6.0,
        fit: str = "sphere",               # "sphere": same scale for every angle; "tight": fill canvas
        views_per_sheet: int = 2,          # PDF sheets of the standard set: 1 or 2
        show_figure_label: bool = True,
        figure_label: str = "FIG. 1",
        patent_type: str = "design",       # "design" or "utility": wording of the figure descriptions, and the checks
        part_numbers: list | tuple = (),   # see PartNumber; as objects or as dicts with the same fields
        sheet_title: str = "",             # PDF sheets: printed in the top margin, 37 CFR 1.84(c)
        sheet_id: str = "",                # the same: inventor's name, docket or application number
        # Legacy fields from the first version (accepted, ignored)
        hatch_spacing_dense: float = 3.0,
        hatch_spacing_sparse: float = 14.0,
        hatch_threshold: float = 0.15,
        background_white: bool = True,
    ):
        self.__dict__.update({k: v for k, v in locals().items() if k != "self"})

    @classmethod
    def from_dict(cls, d: dict) -> "DrawingParams":
        p = cls()
        for key, val in d.items():
            if hasattr(p, key):
                setattr(p, key, val)
        p.part_numbers = [n if isinstance(n, PartNumber) else PartNumber(**n) for n in p.part_numbers]
        if p.projection == "isometric":      # old name for orthographic
            p.projection = "orthographic"
        return p


# (name, azimuth, elevation). None = use the user's view angles.
STANDARD_VIEWS = [
    ("perspective", None, None),
    ("front", 0.0, 0.0),
    ("rear", 180.0, 0.0),
    ("left side", 270.0, 0.0),
    ("right side", 90.0, 0.0),
    ("top", 0.0, 90.0),
    ("bottom", 0.0, -90.0),
]

MAIN_VIEWS = ("perspective", "front", "right side", "top")

# USPTO sheet (37 CFR 1.84): US letter, margins top 1", left 1", right 5/8", bottom 3/8"
SHEET_W, SHEET_H = 8.5, 11.0
MARGIN_L, MARGIN_R, MARGIN_T, MARGIN_B = 1.0, 0.625, 1.0, 0.375
LABEL_SPACE = 0.40  # inches reserved under each view for "FIG. n"
NUMBER_SPACE = 0.35 # inches reserved at the top of each sheet for its number, "1/4"
NUMBER_ROOM = (0.5, 0.25)       # inches kept free beside and above or below each view of a utility drawing, for part numbers
LEAD_PT, LEAD_GAP = 0.5, 0.04   # width of a lead line in points, and its distance from the number in inches
LABEL_PT, NUMBER_PT = 13, 14    # digits must be at least 1/8 inch high: 37 CFR 1.84(p)(3)


# ─────────────────────────────────────────────────────────────────────────────
# Mesh preparation (done once per STL, reused for every view)
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class PreparedMesh:
    vertices: np.ndarray        # (N,3) centred on the bounding-box centre
    faces: np.ndarray           # (F,3)
    face_normals: np.ndarray    # (F,3)
    centroids: np.ndarray       # (F,3)
    radius: float               # bounding-sphere radius
    adj_faces: np.ndarray       # (A,2) faces sharing an edge
    adj_edges: np.ndarray       # (A,2) vertex indices of that edge
    adj_angles: np.ndarray      # (A,) angle between the two face normals
    odd_edges: np.ndarray       # (B,2) edges with 1 or 3+ faces (open / non-manifold)
    smooth_cache: dict = field(default_factory=dict)   # crease angle -> SmoothSurface
    smoothed: bool = False      # a rough surface was smoothed
    even_normals: np.ndarray | None = None     # its averaged face directions, free of the bumps still left in it
    notes: list = field(default_factory=list)          # what the user should know about that, in words


def prepare_mesh(stl_bytes: bytes, params: DrawingParams) -> PreparedMesh:
    try:
        mesh = trimesh.load(io.BytesIO(stl_bytes), file_type="stl", force="mesh")
        if not isinstance(mesh, trimesh.Trimesh):
            mesh = trimesh.util.concatenate(list(mesh.geometry.values()))
    except Exception as e:
        raise ValueError("The file could not be read as an STL. It may be damaged or incomplete.") from e
    if not np.isfinite(mesh.vertices).all():
        raise ValueError("The STL file contains invalid coordinates. It may be damaged.")
    mesh.merge_vertices()
    mesh.update_faces(mesh.nondegenerate_faces())
    mesh.update_faces(mesh.unique_faces())     # some exports store every surface twice
    mesh.remove_unreferenced_vertices()
    if len(mesh.faces) == 0:
        raise ValueError("The STL file contains no usable triangles.")

    # Inconsistent winding would create false outlines; repair when affordable.
    try:
        if len(mesh.faces) <= 1_500_000 and not mesh.is_winding_consistent:
            mesh.fix_normals()
    except Exception:
        pass

    V = np.asarray(mesh.vertices, dtype=np.float64)
    if str(params.up_axis).lower() == "y":
        V = np.stack([V[:, 0], -V[:, 2], V[:, 1]], axis=1)   # Y-up -> Z-up
    rot = math.radians(float(params.model_rotation_deg))
    if abs(rot) > 1e-12:
        cs, sn = math.cos(rot), math.sin(rot)
        V = np.stack([cs * V[:, 0] - sn * V[:, 1], sn * V[:, 0] + cs * V[:, 1], V[:, 2]], axis=1)
    V = V - (V.max(axis=0) + V.min(axis=0)) / 2.0

    F = np.asarray(mesh.faces)
    tri = V[F]
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    ln = np.linalg.norm(n, axis=1)
    keep = ln > 0
    if not keep.all():
        F, tri, n, ln = F[keep], tri[keep], n[keep], ln[keep]
    n = n / ln[:, None]

    # Edge -> face adjacency, fully vectorised
    E = np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    face_of = np.tile(np.arange(len(F)), 3)
    key = E[:, 0].astype(np.int64) * (int(V.shape[0]) + 1) + E[:, 1]
    order = np.argsort(key, kind="stable")
    ks = key[order]
    start = np.flatnonzero(np.r_[True, ks[1:] != ks[:-1]])
    count = np.diff(np.r_[start, len(ks)])
    two = start[count == 2]
    adj_faces = np.stack([face_of[order[two]], face_of[order[two + 1]]], axis=1)
    adj_edges = E[order[two]]
    dots = np.einsum("ij,ij->i", n[adj_faces[:, 0]], n[adj_faces[:, 1]])
    adj_angles = np.arccos(np.clip(dots, -1.0, 1.0))
    odd_edges = E[order[start[count != 2]]]

    prep = PreparedMesh(
        vertices=V, faces=F, face_normals=n, centroids=tri.mean(axis=1),
        radius=float(np.linalg.norm(V, axis=1).max()),
        adj_faces=adj_faces, adj_edges=adj_edges, adj_angles=adj_angles,
        odd_edges=odd_edges,
    )
    mode = str(params.smoothing).lower()
    if mode == "on" or (mode != "off" and is_rough(prep)):
        prep = smooth_rough_surface(prep)
    return prep


def _surface_normals(prep: PreparedMesh) -> np.ndarray:
    return prep.face_normals if prep.even_normals is None else prep.even_normals


def _towards(prep, facing, back):
    """Which faces to treat as facing the viewer when their surface normals are used."""
    return facing if prep.even_normals is None else prep.even_normals @ back > 0.0


# ─────────────────────────────────────────────────────────────────────────────
# Rough surfaces, such as 3D scans
# ─────────────────────────────────────────────────────────────────────────────

ROUGH_SHARE = 0.1       # loose edge ends per sharp edge. Test parts: scans 0.22 to 0.42, others up to 0.04
ROUGH_ENDS = 100        # and at least this many loose ends
SMOOTH_MOVE = 0.004     # of the part's radius; no point moves further. About a line's width on the sheet
SMOOTH_REACH = 0.008    # of the part's radius; bumps up to about this size are averaged out
SMOOTH_KEEP = 0.35      # change of normal beyond which two faces hardly influence each other
FAINT_DEG = 8.0         # a slope this steep against its surroundings, with no line near it, is a faint edge
FAINT_LENGTH = 0.1      # of the part's radius; shorter faint edges are not worth a warning
LOOSE_BIT = 0.03        # of the part's radius; separate bits smaller than this are scanner dust
ROUGH_MIN_MM = 1.0      # on a smoothed part, loose lines shorter than this on the sheet are left out


def is_rough(prep: PreparedMesh) -> bool:
    """Whether the surface is covered in random bumps. On a designed part sharp edges run
    on until they meet others. On a scan they start and stop anywhere. The rougher it is,
    the steeper the bumps, and at a low angle those would all run together."""
    for deg in (25.0, 40.0, 55.0):
        edges = np.concatenate([prep.adj_edges[prep.adj_angles > math.radians(deg)], prep.odd_edges])
        loose = int((np.bincount(edges.ravel(), minlength=1) == 1).sum())
        if loose >= ROUGH_ENDS and loose > ROUGH_SHARE * len(edges):
            return True
    return False


def _face_shape(V, F):
    tri = V[F]
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area = np.linalg.norm(n, axis=1)
    return n / np.maximum(area, 1e-300)[:, None], area, tri


def _without_loose_bits(prep: PreparedMesh):
    """Leaves out tiny separate bits. Returns the mesh and how many there were."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    V, F = prep.vertices, prep.faces
    a, b = np.concatenate([F[:, :2], F[:, 1:]]).T
    n, body = connected_components(coo_matrix((np.ones(len(a), dtype=np.int8), (a, b)), shape=(len(V), len(V))), directed=False)
    lo, hi = np.full((n, 3), np.inf), np.full((n, 3), -np.inf)
    np.minimum.at(lo, body, V)
    np.maximum.at(hi, body, V)
    tiny = np.linalg.norm(hi - lo, axis=1) < LOOSE_BIT * prep.radius
    drop = tiny[body[F[:, 0]]]
    area = _face_shape(V, F)[1]
    if not drop.any() or area[drop].sum() > 0.01 * area.sum():     # too much to be dust
        return prep, 0
    new = np.cumsum(~drop) - 1
    inside = ~drop[prep.adj_faces[:, 0]]
    used, small = np.unique(F[~drop], return_inverse=True)
    at = np.zeros(len(V), dtype=np.int64)
    at[used] = np.arange(len(used))
    return PreparedMesh(
        vertices=V[used], faces=small.reshape(-1, 3), face_normals=prep.face_normals[~drop], centroids=prep.centroids[~drop],
        radius=float(np.linalg.norm(V[used], axis=1).max()), adj_faces=new[prep.adj_faces[inside]],
        adj_edges=at[prep.adj_edges[inside]], adj_angles=prep.adj_angles[inside],
        odd_edges=at[prep.odd_edges[~tiny[body[prep.odd_edges[:, 0]]]]]), int(tiny[np.unique(body[F[:, 0]])].sum())


def _spread(N, area, adj_faces, weight, times):
    """Average each face's direction with that of its neighbours, `times` over."""
    from scipy.sparse import coo_matrix
    a, b = adj_faces.T
    M = coo_matrix((np.r_[weight * area[b], weight * area[a]], (np.r_[a, b], np.r_[b, a])), shape=(len(N), len(N))).tocsr()
    for _ in range(times):
        N = N * area[:, None] + M @ N
        N /= np.maximum(np.linalg.norm(N, axis=1), 1e-300)[:, None]
    return N


def _faint_edges(prep, was_sharp, edge):
    """Sides of the part with edges that show in the averaged surface and were sharp in the
    file, but are too shallow against the roughness to get a line."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree

    N, area, _ = _face_shape(prep.vertices, prep.faces)
    even = np.ones(len(prep.adj_faces))
    rounds = lambda reach: int(np.clip((reach * prep.radius / (0.6 * edge)) ** 2, 1, 200))
    fine, broad = (_spread(N, area, prep.adj_faces, even, rounds(q)) for q in (0.012, 0.04))
    sharp = np.zeros(len(N), dtype=bool)
    sharp[prep.adj_faces[was_sharp].ravel()] = True
    at = np.flatnonzero(sharp & (np.einsum("ij,ij->i", fine, broad) < math.cos(math.radians(FAINT_DEG))))
    drawn = np.concatenate([prep.adj_edges[_crease_edges(prep, 25.0)], prep.odd_edges])
    if len(drawn) and len(at):
        near = 0.04 * prep.radius
        at = at[np.isinf(cKDTree(prep.vertices[drawn].mean(axis=1)).query(prep.centroids[at], distance_upper_bound=near)[0])]
    if len(at) == 0:
        return []
    p = prep.centroids[at]
    pair = cKDTree(p).query_pairs(0.03 * prep.radius, output_type="ndarray")
    n, group = connected_components(coo_matrix((np.ones(len(pair)), (pair[:, 0], pair[:, 1])), shape=(len(at), len(at))), directed=False)
    sides = []
    for g in range(n):
        m = group == g
        if np.linalg.norm(np.ptp(p[m], axis=0)) > FAINT_LENGTH * prep.radius:
            v = broad[at[m]].mean(axis=0)
            k = int(np.argmax(np.abs(v)))
            sides.append((("left side", "right side"), ("front", "rear"), ("bottom", "top"))[k][int(v[k] > 0)])
    return sorted(set(sides), key=sides.count, reverse=True)


def smooth_rough_surface(prep: PreparedMesh) -> PreparedMesh:
    """Average out bumps while keeping edges: each face takes on the direction of its
    neighbours, except of those that clearly face another way, and the corners are then
    moved to fit. Nothing moves further than SMOOTH_MOVE, and open edges stay put."""
    prep, bits = _without_loose_bits(prep)
    F, start = prep.faces, prep.vertices
    nv, limit = len(start), SMOOTH_MOVE * prep.radius
    a, b = prep.adj_faces.T
    corner = F.ravel()
    count = np.maximum(np.bincount(corner, minlength=nv), 1)
    fixed = np.zeros(nv, dtype=bool)
    fixed[prep.odd_edges.ravel()] = True
    d = start[prep.adj_edges[:, 0]] - start[prep.adj_edges[:, 1]]
    edge = max(float(np.median(np.linalg.norm(d, axis=1))) if len(d) else 0.0, 1e-12)
    rounds = int(np.clip((SMOOTH_REACH * prep.radius / (0.6 * edge)) ** 2, 3, 60))

    V = start
    for _ in range(2):
        N, area, _ = _face_shape(V, F)
        guide = _spread(N, area, prep.adj_faces, np.ones(len(a)), max(2, rounds // 3))
        near = np.exp(-((guide[a] - guide[b]) ** 2).sum(axis=1) / (2.0 * SMOOTH_KEEP ** 2))
        N = _spread(N, area, prep.adj_faces, near, rounds)
        for _ in range(12):
            tri = V[F]
            off = np.einsum("ij,ij->i", N, tri.mean(axis=1))[:, None] - np.einsum("ijk,ik->ij", tri, N)
            pull = (off[:, :, None] * N[:, None, :]).reshape(-1, 3)
            step = np.stack([np.bincount(corner, pull[:, k], nv) for k in range(3)], axis=1) / count[:, None]
            step[fixed] = 0.0
            move = V + step - start
            far = np.linalg.norm(move, axis=1)
            V = start + move * np.minimum(1.0, limit / np.maximum(far, 1e-300))[:, None]

    dots = np.einsum("ij,ij->i", N[a], N[b])
    out = PreparedMesh(
        vertices=V, faces=F, face_normals=_face_shape(V, F)[0], even_normals=N, centroids=V[F].mean(axis=1), radius=prep.radius, adj_faces=prep.adj_faces,
        adj_edges=prep.adj_edges, adj_angles=np.arccos(np.clip(dots, -1.0, 1.0)), odd_edges=prep.odd_edges, smoothed=True)
    moved = float(np.linalg.norm(V - start, axis=1).max())
    out.notes.append("This surface is rough, like a 3D scan, so it was smoothed before drawing. "
                     f"No point moved by more than {moved:.2g} (in the units of the file), about {50 * moved / prep.radius:.1g}% of the part's size.")
    if bits:
        out.notes.append(f"{bits} loose speck{'s' if bits > 1 else ''} beside the part {'were' if bits > 1 else 'was'} left out.")
    faint = _faint_edges(out, prep.adj_angles > math.radians(25.0), edge)
    if faint:
        names = faint[0] if len(faint) == 1 else ", ".join(faint[:-1]) + " and " + faint[-1]
        out.notes.append(f"Check the {names}: there are edges there so shallow that they could not be told "
                         "from the roughness, and they may be missing from the drawing.")
    return out


def _crease_edges(prep: PreparedMesh, crease_deg: float) -> np.ndarray:
    """Which edges are sharp enough to draw. Smoothing rounds an edge a little, and by
    different amounts along its length, so there a line that starts at a sharp place runs
    on for as long as the edge is half as sharp."""
    sharp = prep.adj_angles > math.radians(crease_deg)
    if not prep.smoothed or not sharp.any():
        return sharp
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    weak = np.flatnonzero(prep.adj_angles > math.radians(crease_deg) / 2.0)
    n = len(prep.vertices)
    a, b = prep.adj_edges[weak].T
    line = connected_components(coo_matrix((np.ones(len(weak), dtype=np.int8), (a, b)), shape=(n, n)), directed=False)[1][a]
    keep = np.zeros(n, dtype=bool)
    keep[line[sharp[weak]]] = True
    out = sharp.copy()
    out[weak] = keep[line]
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Camera
# ─────────────────────────────────────────────────────────────────────────────

def camera_basis(azimuth_deg: float, elevation_deg: float):
    """Return (right, up, toward_camera) unit vectors. Z is up, front looks along +Y."""
    az, el = math.radians(azimuth_deg), math.radians(elevation_deg)
    right = np.array([math.cos(az), math.sin(az), 0.0])
    back = np.array([math.sin(az) * math.cos(el), -math.cos(az) * math.cos(el), math.sin(el)])
    up = np.cross(back, right)
    return right, up, back


def _project(prep: PreparedMesh, az: float, el: float, params: DrawingParams):
    """Screen x, y, a depth value that is linear in screen space, and per-face facing."""
    r, u, c = camera_basis(az, el)
    V = prep.vertices
    x, y, zc = V @ r, V @ u, V @ c
    if params.projection == "perspective":
        fov = math.radians(min(max(float(params.fov_deg), 5.0), 120.0))
        D = prep.radius / math.sin(fov / 2.0) * 1.05
        w = D - zc
        sx, sy, depth = x * D / w, y * D / w, -1.0 / w
        facing = np.einsum("ij,ij->i", prep.face_normals, c * D - prep.centroids) > 1e-9 * D
    else:
        sx, sy, depth = x, y, -zc
        facing = prep.face_normals @ c > 1e-9
    return sx, sy, depth, facing, (r, u, c)


# ─────────────────────────────────────────────────────────────────────────────
# Depth-buffer rasteriser (vectorised scanline spans — cost ~ pixels covered)
# ─────────────────────────────────────────────────────────────────────────────

def rasterize(px, py, depth, faces, W, H, want_ids=False, budget=3_000_000):
    zbuf = np.full(W * H, np.inf)
    ids = np.full(W * H, -1, dtype=np.int32) if want_ids else None
    tiny = 1e-6   # widen spans a hair so shared edges never leave pinholes

    X, Y, Z = px[faces], py[faces], depth[faces]
    ex1, ey1, ez1 = X[:, 1] - X[:, 0], Y[:, 1] - Y[:, 0], Z[:, 1] - Z[:, 0]
    ex2, ey2, ez2 = X[:, 2] - X[:, 0], Y[:, 2] - Y[:, 0], Z[:, 2] - Z[:, 0]
    area2 = ex1 * ey2 - ex2 * ey1
    r0 = np.maximum(np.ceil(Y.min(axis=1) - 0.5 - tiny), 0).astype(np.int64)
    r1 = np.minimum(np.floor(Y.max(axis=1) - 0.5 + tiny), H - 1).astype(np.int64)
    nrows = r1 - r0 + 1
    # Edge-on triangles project to (almost) nothing and have meaningless depth
    # gradients — skip them rather than let them poison the buffer.
    longest2 = np.maximum(ex1 ** 2 + ey1 ** 2, np.maximum(ex2 ** 2 + ey2 ** 2,
                          (ex2 - ex1) ** 2 + (ey2 - ey1) ** 2))
    tris = np.flatnonzero((np.abs(area2) > 1e-7 * longest2) & (np.abs(area2) > 1e-12) & (nrows > 0))
    zlo, zhi = Z.min(axis=1), Z.max(axis=1)
    if len(tris) == 0:
        return zbuf.reshape(H, W), (ids.reshape(H, W) if want_ids else None)
    with np.errstate(divide="ignore", invalid="ignore"):
        dzdx = (ez1 * ey2 - ez2 * ey1) / area2
        dzdy = (ez2 * ex1 - ez1 * ex2) / area2

    cost = np.cumsum(nrows[tris] + np.abs(area2[tris]) / 2.0)
    i0 = 0
    while i0 < len(tris):
        base = cost[i0 - 1] if i0 else 0.0
        i1 = max(i0 + 1, int(np.searchsorted(cost, base + budget, side="right")))
        t = tris[i0:i1]
        i0 = i1

        nr = nrows[t]
        npairs = int(nr.sum())
        T = np.repeat(np.arange(len(t)), nr)              # pair -> triangle (local)
        row = r0[t][T] + (np.arange(npairs) - np.repeat(np.cumsum(nr) - nr, nr))
        yc = row + 0.5
        tt = t[T]
        xl = np.full(npairs, np.inf)
        xr = np.full(npairs, -np.inf)
        for a, b in ((0, 1), (1, 2), (2, 0)):
            ya, yb, xa, xb = Y[tt, a], Y[tt, b], X[tt, a], X[tt, b]
            span = (np.minimum(ya, yb) - tiny <= yc) & (yc <= np.maximum(ya, yb) + tiny) & (ya != yb)
            with np.errstate(divide="ignore", invalid="ignore"):
                xc = xa + (yc - ya) * (xb - xa) / (yb - ya)
            xc = np.clip(xc, np.minimum(xa, xb), np.maximum(xa, xb))
            xl = np.where(span, np.minimum(xl, xc), xl)
            xr = np.where(span, np.maximum(xr, xc), xr)
        good = np.isfinite(xl) & np.isfinite(xr)
        c0 = np.zeros(npairs, dtype=np.int64)
        c1 = np.full(npairs, -1, dtype=np.int64)
        c0[good] = np.maximum(np.ceil(xl[good] - 0.5 - tiny), 0).astype(np.int64)
        c1[good] = np.minimum(np.floor(xr[good] - 0.5 + tiny), W - 1).astype(np.int64)
        cnt = np.clip(c1 - c0 + 1, 0, None)
        total = int(cnt.sum())
        if total == 0:
            continue
        zrow = Z[tt, 0] + dzdy[tt] * (yc - Y[tt, 0]) + dzdx[tt] * (c0 + 0.5 - X[tt, 0])

        keep = cnt > 0
        cntk = cnt[keep]
        P = np.repeat(np.flatnonzero(keep), cntk)          # pixel -> pair
        k = np.arange(total) - np.repeat(np.cumsum(cntk) - cntk, cntk)
        idx = row[P] * W + c0[P] + k
        tp = tt[P]
        zs = np.clip(zrow[P] + dzdx[tp] * k, zlo[tp], zhi[tp])
        np.minimum.at(zbuf, idx, zs)
        if want_ids:
            win = zs <= zbuf[idx]
            ids[idx[win]] = tp[win]

    return zbuf.reshape(H, W), (ids.reshape(H, W) if want_ids else None)


def _max_filter3(d: np.ndarray) -> np.ndarray:
    """3x3 maximum filter (background is +inf, so anything next to empty space passes)."""
    p = np.pad(d, 1, constant_values=np.inf)
    H, W = d.shape
    out = d.copy()
    for dy in range(3):
        for dx in range(3):
            np.maximum(out, p[dy:dy + H, dx:dx + W], out=out)
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Hidden-line removal
# ─────────────────────────────────────────────────────────────────────────────

STUB_PX = 5             # px; a visible piece this short of a mostly hidden edge is dropped
DEPTH_TOLERANCE = 2e-4  # of the depth range; how far behind a surface still counts as on it


def _visible_segments(ax, ay, az, bx, by, bz, zbuf, zdil, eps, zone, slopes, smooth, chunk=4_000_000):
    """Split each edge into ~1px pieces, test each against the depth buffer and
    return the visible runs as (S,2,2) pixel segments, their source edge index and
    whether they lie in `zone` (a boolean image). `slopes` (E,2,2) is the depth
    gradient of the two faces beside each edge, NaN where there is none to use.
    `smooth(x, y, nx, ny, edge)` tells where the picture shows no change across a line. Runs are split where that changes."""
    H, W = zdil.shape
    n = np.maximum(1, np.ceil(np.hypot(bx - ax, by - ay))).astype(np.int64)
    out_seg, out_edge, out_zone = [], [], []
    bounds = np.r_[0, np.cumsum(n)]
    e0 = 0
    while e0 < len(n):
        e1 = max(e0 + 1, int(np.searchsorted(bounds, bounds[e0] + chunk, side="right")) - 1)
        nn = n[e0:e1]
        total = int(nn.sum())
        eid = np.repeat(np.arange(e0, e1), nn)
        first = np.repeat(np.cumsum(nn) - nn, nn)
        k = np.arange(total) - first
        ne = n[eid]
        t = (k + 0.5) / ne
        x = ax[eid] + t * (bx - ax)[eid]
        y = ay[eid] + t * (by - ay)[eid]
        z = az[eid] + t * (bz - az)[eid]
        ix = np.clip(x.astype(np.int64), 0, W - 1)
        iy = np.clip(y.astype(np.int64), 0, H - 1)
        vis = z <= zdil[iy, ix] + eps
        # At the bottom of a groove every pixel centre lies nearer than the edge
        # itself. The edge shows if the pixel shows one of the faces beside it.
        rest = np.flatnonzero(~vis)
        dx, dy = ix[rest] + 0.5 - x[rest], iy[rest] + 0.5 - y[rest]
        g, seen = slopes[eid[rest]], zbuf[iy[rest], ix[rest]]
        for f in (0, 1):
            here = z[rest] + g[:, f, 0] * dx + g[:, f, 1] * dy
            vis[rest] |= np.abs(seen - here) <= eps
        shown = np.flatnonzero(vis)
        ex, ey = (bx - ax)[eid[shown]], (by - ay)[eid[shown]]
        long = np.maximum(np.hypot(ex, ey), 1e-9)
        vis[shown] &= ~smooth(x[shown], y[shown], -ey / long, ex / long, eid[shown])
        inz = zone[iy, ix]

        # The depth test is a pixel or two generous, so a hidden edge shows for a
        # moment where it meets a visible one, and a visible edge runs on slightly
        # behind whatever covers it. Bridge pinholes, drop the stubs, trim the ends.
        def runs(flag):
            new = np.ones(total, dtype=bool)
            new[1:] = (eid[1:] != eid[:-1]) | (flag[1:] != flag[:-1])
            start = np.flatnonzero(new)
            return start, np.diff(np.r_[start, total])

        rs, length = runs(vis)
        inner = (k[rs] > 0) & (k[rs] + length < ne[rs])
        vis |= np.repeat(~vis[rs] & inner & (length <= 2), length)
        rs, length = runs(vis)
        vis &= ~np.repeat(vis[rs] & (length <= STUB_PX) & (length * 3 <= ne[rs]), length)
        same = eid[1:] == eid[:-1]
        before, after = vis[:-1].copy(), vis[1:].copy()
        vis[1:] &= before | ~same
        vis[:-1] &= after | ~same
        # An inside edge that runs up to the outline is not part of it.
        rs, length = runs(inz)
        inz &= ~np.repeat(inz[rs] & (length <= STUB_PX) & (length * 3 <= ne[rs]), length)

        change = np.ones(total, dtype=bool)
        change[1:] = (eid[1:] != eid[:-1]) | (vis[1:] != vis[:-1]) | (inz[1:] != inz[:-1])
        rs = np.flatnonzero(change)
        re = np.r_[rs[1:], total] - 1
        keep = vis[rs]
        rs, re = rs[keep], re[keep]
        if len(rs):
            e = eid[rs]
            t0 = (k[rs] / n[e])[:, None]
            t1 = ((k[re] + 1) / n[e])[:, None]
            A = np.stack([ax[e], ay[e]], axis=1)
            B = np.stack([bx[e], by[e]], axis=1)
            out_seg.append(np.stack([A + t0 * (B - A), A + t1 * (B - A)], axis=1))
            out_edge.append(e)
            out_zone.append(inz[rs])
        e0 = e1
    if not out_seg:
        return np.zeros((0, 2, 2)), np.zeros(0, dtype=np.int64), np.zeros(0, dtype=bool)
    return np.concatenate(out_seg), np.concatenate(out_edge), np.concatenate(out_zone)


def _smooth_test(zbuf, ids, normals, slope, eps, max_angle_deg):
    """Returns a test for places where a line would run across an unbroken surface:
    where separate bodies sit level with each other, a mesh is torn or stitched badly,
    or a sliver of a triangle points the wrong way. The surface has to carry on
    smoothly through every pixel from one side of the line to the other. `eps` gives, for
    each edge, the step in depth that still counts as level."""
    H, W = ids.shape
    cos = math.cos(math.radians(max_angle_deg))

    def joined(a, b, eps):
        fa, fb = ids[a], ids[b]
        dx, dy = b[1] - a[1], b[0] - a[0]
        g = (slope[fa] + slope[fb]) / 2.0       # exact on a flat face, close on a curved one
        step = zbuf[b] - zbuf[a] - g[:, 0] * dx - g[:, 1] * dy
        turn = np.einsum("ij,ij->i", normals[fa], normals[fb])
        return (fa >= 0) & (fb >= 0) & (np.abs(step) <= eps) & (turn >= cos)

    def test(x, y, nx, ny, edge):
        out = np.ones(len(x), dtype=bool)
        left = np.arange(len(x))
        at = lambda i, d: (np.clip((y[i] + d * ny[i]).astype(np.int64), 0, H - 1),
                           np.clip((x[i] + d * nx[i]).astype(np.int64), 0, W - 1))
        reach = (-2.0, -1.0, -0.5, 0.0, 0.5, 1.0, 2.0)
        with np.errstate(invalid="ignore"):
            for d0, d1 in [(-2.0, 2.0)] + list(zip(reach[:-1], reach[1:])):
                ok = joined(at(left, d0), at(left, d1), eps[edge[left]])
                out[left[~ok]] = False
                left = left[ok]
        return out

    return test


def _crossings(px, py, depth, faces, normals, adj_faces, ids, max_angle_deg):
    """Lines where one surface passes through another without sharing an edge, as in
    assemblies exported without being merged. Only faces seen side by side in the
    picture are tried. Works in page space, where flat faces are flat in either
    projection. Returns (S,2,3) segments and the (S,2) faces that meet there."""
    H, W = ids.shape
    found = []
    for dy, dx in ((0, 1), (1, 0), (1, 1), (1, -1)):
        a = ids[:H - dy, max(0, -dx):W - max(0, dx)].ravel()
        b = ids[dy:, max(0, dx):W + min(0, dx)].ravel()
        k = np.flatnonzero((a != b) & (a >= 0) & (b >= 0))
        turn = np.einsum("ij,ij->i", normals[a[k]], normals[b[k]])
        k = k[turn < math.cos(math.radians(max_angle_deg))]
        pair = np.sort(np.stack([a[k], b[k]], axis=1), axis=1).astype(np.int64)
        found.append(np.unique(pair[:, 0] * len(faces) + pair[:, 1]))
    pair = _distinct(np.concatenate(found), faces)
    units = W / max(np.ptp(depth), 1e-30)               # similar units on each axis
    P = np.stack([px, py, depth * units], axis=1)
    seg, hit, near = _cut_faces(P[faces[pair]])
    out, met = [seg], [pair[hit]]

    # On finely divided surfaces the faces that really cross can be too thin to show.
    # Where two faces only just miss each other, try the ones next to them.
    miss = pair[near & ~hit]
    if len(miss):
        beside = np.full((len(faces), 4), -1, dtype=np.int64)
        beside[:, 3] = np.arange(len(faces))
        half = np.concatenate([adj_faces, adj_faces[:, ::-1]])
        half = half[np.isin(half[:, 0], miss)]
        half = half[np.argsort(half[:, 0], kind="stable")]
        nth = np.arange(len(half)) - np.searchsorted(half[:, 0], half[:, 0])
        beside[half[nth < 3, 0], nth[nth < 3]] = half[nth < 3, 1]
        more = np.stack([np.repeat(beside[miss[:, 0]], 4, axis=1).ravel(),
                         np.tile(beside[miss[:, 1]], (1, 4)).ravel()], axis=1)
        more = np.sort(more[(more >= 0).all(axis=1)], axis=1)
        more = _distinct(more[:, 0] * len(faces) + more[:, 1], faces, but=pair)
        seg, hit, _ = _cut_faces(P[faces[more]])
        out.append(seg)
        met.append(more[hit])
    seg = np.concatenate(out)
    seg[:, :, 2] /= units
    return seg, np.concatenate(met)


def _distinct(key, faces, but=None):
    """Face pairs from their keys, once each, leaving out faces that share an edge."""
    key = np.unique(key)
    if but is not None:
        key = np.setdiff1d(key, but[:, 0] * len(faces) + but[:, 1], assume_unique=True)
    pair = np.stack([key // len(faces), key % len(faces)], axis=1)
    shared = (faces[pair[:, 0]][:, :, None] == faces[pair[:, 1]][:, None, :]).sum(axis=(1, 2))
    return pair[(shared < 2) & (pair[:, 0] != pair[:, 1])]


def _cut_faces(T):
    """Segment along which each pair of triangles T (S,2,3,3) crosses. Returns the
    segments, which pairs cross, and which come within two pixels of doing so."""
    if len(T) == 0:
        return np.zeros((0, 2, 3)), np.zeros(0, dtype=bool), np.zeros(0, dtype=bool)
    N = np.cross(T[:, :, 1] - T[:, :, 0], T[:, :, 2] - T[:, :, 0])
    N /= np.maximum(np.linalg.norm(N, axis=2, keepdims=True), 1e-300)
    ends, s = [], np.arange(len(T))
    keep, near = np.ones(len(T), dtype=bool), np.ones(len(T), dtype=bool)
    for f in (0, 1):                                        # cut each face with the other's plane
        d = np.einsum("sij,sj->si", T[:, f] - T[:, 1 - f, :1], N[:, 1 - f])
        side = d >= 0
        near &= (np.abs(d).min(axis=1) < 2.0) | (side.any(axis=1) & ~side.all(axis=1))
        keep &= side.any(axis=1) & ~side.all(axis=1)
        lone = np.argmax(side == (side.sum(axis=1) == 1)[:, None], axis=1)      # the corner on its own side
        cut = []
        for step in (1, 2):
            other = (lone + step) % 3
            span = d[s, lone] - d[s, other]
            w = np.clip(d[s, lone] / np.where(span == 0, 1.0, span), 0.0, 1.0)     # used only if `keep`
            cut.append(T[s, f, lone] + w[:, None] * (T[s, f, other] - T[s, f, lone]))
        ends.append(np.stack(cut, axis=1))
    along = np.cross(N[:, 0], N[:, 1])
    pos = np.stack([np.einsum("sij,sj->si", e, along) for e in ends], axis=1)   # (S, 2 faces, 2 ends)
    order = np.argsort(pos, axis=2)
    lo_f, hi_f = np.argmax(pos.min(axis=2), axis=1), np.argmin(pos.max(axis=2), axis=1)
    keep &= pos.min(axis=2).max(axis=1) < pos.max(axis=2).min(axis=1)           # both cuts overlap
    E = np.stack(ends, axis=1)
    seg = np.stack([E[s, lo_f, order[s, lo_f, 0]], E[s, hi_f, order[s, hi_f, 1]]], axis=1)
    return seg[keep], keep, near


def _around_object(zbuf, reach=3):
    """True on and near the empty space around the object. Space seen through a
    hole does not count."""
    from scipy.ndimage import binary_dilation, label
    empty, _ = label(np.isinf(zbuf))          # the padding makes the outside one piece
    return binary_dilation(empty == empty[0, 0], iterations=reach)


CROWDED = 0.28          # ink coverage above which inner lines get thinner
CROWDED_MIN_PT = 0.3    # but never thinner than this


def _thin_when_crowded(lines, others, width, other_width, to_pt):
    """Line width for each polyline in `lines`: `width`, or less where lines are
    packed so closely that they would merge, as in small lettering."""
    if not lines:
        return np.zeros(0)
    from scipy.ndimage import uniform_filter

    def sample(path):       # points every half point along the line
        p = np.asarray(path) * to_pt
        d = np.diff(p, axis=0)
        n = np.maximum(np.ceil(np.hypot(d[:, 0], d[:, 1]) * 2.0), 1).astype(np.int64)
        i = np.repeat(np.arange(len(n)), n)
        t = (np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n) + 0.5) / n[i]
        return p[i] + t[:, None] * d[i], np.hypot(d[:, 0], d[:, 1])[i] / n[i]

    mine, rest = [sample(c) for c in lines], [sample(c) for c in others]
    pts = np.concatenate([q for q, _ in mine + rest])
    ink = np.concatenate([l * width for _, l in mine] + [l * other_width for _, l in rest])
    lo = pts.min(axis=0)
    ij = (pts - lo).astype(np.int64)
    w, h = ij.max(axis=0) + 1
    cover = np.bincount(ij[:, 1] * w + ij[:, 0], ink, w * h).reshape(h, w)      # per square point
    cover = uniform_filter(cover, size=7, mode="constant")
    at = cover[ij[:, 1], ij[:, 0]]
    ends = np.cumsum([len(q) for q, _ in mine])
    mean = np.add.reduceat(at[:ends[-1]], np.r_[0, ends[:-1]]) / np.diff(np.r_[0, ends])
    return np.maximum(width * np.minimum(1.0, CROWDED / np.maximum(mean, 1e-9)), min(width, CROWDED_MIN_PT))


def _node_keys(pts: np.ndarray) -> np.ndarray:
    q = np.round(pts.reshape(-1, 2) * 50.0).astype(np.int64)
    return q[:, 0] * 4_000_000 + q[:, 1]


def _chain(segs: np.ndarray, min_len: float, anchors: np.ndarray | None = None,
           max_chain: int = 400_000) -> list:
    """Join segments that share endpoints into polylines. Isolated specks shorter
    than min_len are dropped unless they touch a line of the other class (anchors)."""
    if len(segs) == 0:
        return []
    seglen = np.hypot(*(segs[:, 1] - segs[:, 0]).T)
    segs = segs[seglen > 1e-6]
    if len(segs) == 0:
        return []
    # Edges that land exactly on top of each other in this view (e.g. the top and
    # bottom rim of a vertical wall seen from above) are drawn once.
    k2 = np.sort(_node_keys(segs).reshape(-1, 2), axis=1)
    _, uniq = np.unique(k2, axis=0, return_index=True)
    segs = segs[np.sort(uniq)]
    key = _node_keys(segs)
    ukey, first, inv = np.unique(key, return_index=True, return_inverse=True)
    coords = segs.reshape(-1, 2)[first]
    nodes = inv.reshape(-1, 2)
    deg = np.bincount(inv, minlength=len(first))
    order = np.argsort(inv, kind="stable")
    if len(segs) > max_chain:   # too many to walk in Python — emit as-is
        return list(segs)
    ptr = np.r_[0, np.cumsum(deg)].tolist()
    seg_at = (order // 2).tolist()
    nodes_l, deg_l = nodes.tolist(), deg.tolist()
    S = len(segs)
    visited = [False] * S
    chains = []

    def walk(seg, node):
        path = [node]
        while True:
            visited[seg] = True
            a, b = nodes_l[seg]
            node = b if a == node else a
            path.append(node)
            if deg_l[node] != 2:
                break
            s1, s2 = seg_at[ptr[node]], seg_at[ptr[node] + 1]
            seg = s2 if s1 == seg else s1
            if visited[seg]:
                break
        return path

    for s in range(S):          # open chains: start at junctions / free ends
        if visited[s]:
            continue
        a, b = nodes_l[s]
        if deg_l[a] != 2:
            chains.append(walk(s, a))
        elif deg_l[b] != 2:
            chains.append(walk(s, b))
    for s in range(S):          # what is left are closed loops
        if not visited[s]:
            chains.append(walk(s, nodes_l[s][0]))

    anchored = np.isin(ukey, anchors) if anchors is not None and len(anchors) else np.zeros(len(ukey), bool)
    out = []
    for path in chains:
        pts = coords[path]
        a, b = path[0], path[-1]
        # only isolated specks are dropped; short links between junctions stay
        isolated = a == b or (deg_l[a] <= 1 and deg_l[b] <= 1 and not anchored[a] and not anchored[b])
        if not isolated or np.hypot(*np.diff(pts, axis=0).T).sum() >= min_len:
            out.append(pts)
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Image-space surface shading (optional)
# ─────────────────────────────────────────────────────────────────────────────

def _darkness_image(prep, ids, facing, basis, params):
    r, u, c = basis
    n = prep.face_normals
    ncam = np.stack([n @ r, n @ u, n @ c], axis=1)
    ncam[~facing] *= -1.0
    la, le = math.radians(params.light_azimuth), math.radians(params.light_elevation)
    light = np.array([math.cos(le) * math.cos(la), math.cos(le) * math.sin(la), math.sin(le)])
    dark_face = 1.0 - np.clip(ncam @ light, 0.0, 1.0)
    dark = np.zeros(ids.shape)
    m = ids >= 0
    dark[m] = dark_face[ids[m]]
    return dark, m


def _hatch_lines(dark, mask, spacing_px, angle_deg, min_run=4):
    """Straight parallel hatch lines; darker areas get in-between lines too."""
    H, W = dark.shape
    spacing_px = max(float(spacing_px), 2.0)
    a = math.radians(angle_deg)
    d = np.array([math.cos(a), math.sin(a)])
    nrm = np.array([-d[1], d[0]])
    centre = np.array([W / 2.0, H / 2.0])
    half = math.hypot(W, H) / 2.0
    q = spacing_px / 4.0
    offs = np.arange(-half, half, q)
    # every 4th line is the base set, then the half-way set, then the quarter sets
    level = np.where(np.arange(len(offs)) % 4 == 0, 0, np.where(np.arange(len(offs)) % 2 == 0, 1, 2))
    thresh = np.array([0.30, 0.55, 0.80])[level]
    s = np.arange(-half, half, 1.0)
    X = centre[0] + offs[:, None] * nrm[0] + s[None, :] * d[0]
    Y = centre[1] + offs[:, None] * nrm[1] + s[None, :] * d[1]
    inb = (X >= 0) & (X < W) & (Y >= 0) & (Y < H)
    ix, iy = np.clip(X.astype(np.int64), 0, W - 1), np.clip(Y.astype(np.int64), 0, H - 1)
    on = inb & mask[iy, ix] & (dark[iy, ix] > thresh[:, None])
    pad = np.zeros((on.shape[0], 1), dtype=bool)
    diff = np.diff(np.concatenate([pad, on, pad], axis=1).astype(np.int8), axis=1)
    r0, c0 = np.nonzero(diff == 1)
    r1, c1 = np.nonzero(diff == -1)
    c1 = c1 - 1
    keep = (c1 - c0) >= min_run
    r0, c0, c1 = r0[keep], c0[keep], c1[keep]
    return np.stack([np.stack([X[r0, c0], Y[r0, c0]], axis=1),
                     np.stack([X[r0, c1], Y[r0, c1]], axis=1)], axis=1)


def _stipple_dots(dark, mask, cell_px):
    """Jittered-grid stippling; dot density follows darkness. Fixed seed = repeatable."""
    H, W = dark.shape
    cell = max(float(cell_px) / 2.0, 1.5)
    rng = np.random.default_rng(12345)
    gx, gy = np.meshgrid(np.arange(0, W, cell), np.arange(0, H, cell))
    x = gx + rng.random(gx.shape) * cell
    y = gy + rng.random(gy.shape) * cell
    ix, iy = np.clip(x.astype(np.int64), 0, W - 1), np.clip(y.astype(np.int64), 0, H - 1)
    dval = np.clip((dark[iy, ix] - 0.25) / 0.75, 0.0, 1.0) ** 1.5 * 0.85
    keep = mask[iy, ix] & (rng.random(gx.shape) < dval)
    return np.stack([x[keep], y[keep]], axis=1)


# ─────────────────────────────────────────────────────────────────────────────
# Contour shading (optional)
#
# Lines run along the surface: down the length of a cylinder, around a dome.
# The gap to the next line shrinks steadily as the surface turns towards its outline.
# Tone comes from normals blended across smooth joins but never across creases.
# ─────────────────────────────────────────────────────────────────────────────

# Tuned against 321 line drawings sampled from 2018-2020 US design patents. There,
# rounded bodies are shaded near both outlines (a little more on the shadow side)
# with the middle left white, and the gaps within a group of lines are mostly
# 2 to 5.5 pt. Darkness below is 0 for a surface facing the viewer.
CONTOUR_LIGHT_BIAS = 0.28            # how far the light shifts shading to the shadow side
CONTOUR_CURVED = (0.34, 0.95)        # curved surfaces: darkness where shading starts / is closest
CONTOUR_FLAT = (0.45, 1.35)          # flat faces: the same, for 1 - n.light
CONTOUR_CURVED_GAP = (1.6, 0.6)      # widest / closest gap, as a multiple of hatch_spacing
CONTOUR_FLAT_GAP = (1.0, 0.6)
CONTOUR_MIN_TURN = 20.0              # degrees: a surface turning more than this is always shaded somewhere
CONTOUR_MIN_WIDTH_PT = 8.0          # unless it is narrower than this
CONTOUR_MIN_SHARE = 0.25             # how much of it is shaded if the normal limits would leave it blank
CONTOUR_FADE = 0.07                  # a line already under way may run this far into the white
CONTOUR_EDGE_GAP_PT = 1.3            # shading stops this far short of outlines and creases
CONTOUR_PX_PER_PT = 4.0              # sampling resolution on the page


@dataclass
class SmoothSurface:
    corner_normals: np.ndarray  # (F,3,3) float32, blended across smooth joins only
    region: np.ndarray          # (F,) faces connected without crossing a crease
    flat_dir: np.ndarray        # (F,3) line direction to use where the face is flat


def _smooth_surface(prep: PreparedMesh, crease_deg: float) -> SmoothSurface:
    cached = prep.smooth_cache.get(crease_deg)
    if cached is not None:
        return cached
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    def components(a, b, n):
        g = coo_matrix((np.ones(len(a), dtype=np.int8), (a, b)), shape=(n, n))
        return connected_components(g, directed=False)

    V, F, N = prep.vertices, prep.faces, _surface_normals(prep)
    nf = len(F)
    smooth = prep.adj_angles <= math.radians(crease_deg)
    fa, fb = prep.adj_faces[smooth].T
    _, region = components(fa, fb, nf)

    # Corners that meet at a vertex share a normal if they are joined through
    # smooth edges; corners across a crease stay separate.
    ca, cb = [], []
    for v in prep.adj_edges[smooth].T:
        ca.append(fa * 3 + np.argmax(F[fa] == v[:, None], axis=1))
        cb.append(fb * 3 + np.argmax(F[fb] == v[:, None], axis=1))
    ngroups, group = components(np.concatenate(ca), np.concatenate(cb), nf * 3)

    # Weight by corner angle, so the way a wall was split into triangles does not
    # matter, and by coplanar patch area, so a large flat stays flat up to the
    # fillet it runs into.
    tri = V[F]
    e = np.roll(tri, -1, axis=1) - tri
    e /= np.maximum(np.linalg.norm(e, axis=2, keepdims=True), 1e-300)
    angle = np.arccos(np.clip(-np.einsum("ijk,ijk->ij", e, np.roll(e, 1, axis=1)), -1.0, 1.0))
    area = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
    same = prep.adj_angles < math.radians(0.1)
    npatch, patch = components(prep.adj_faces[same, 0], prep.adj_faces[same, 1], nf)
    patch_area = np.bincount(patch, area, npatch)
    w = (angle * patch_area[patch][:, None]).ravel()
    summed = np.stack([np.bincount(group, w * np.repeat(N[:, k], 3), ngroups) for k in range(3)], axis=1)
    summed /= np.maximum(np.linalg.norm(summed, axis=1, keepdims=True), 1e-300)

    # A corner on the rim of a smooth area only has neighbours on one side, so
    # its blended normal leans inwards and the shading would hook at the rim.
    # Continue the trend across the outermost facet instead.
    rim_edges = [prep.odd_edges.ravel(), prep.adj_edges[~smooth].ravel()]
    rim_vertex = np.zeros(len(V), dtype=bool)
    rim_vertex[np.concatenate(rim_edges)] = True
    key, first = np.unique(np.repeat(patch, 3).astype(np.int64) * len(V) + F.ravel(),
                                return_index=True)
    pc, gc, rim = key // len(V), group[first], rim_vertex[key % len(V)]
    n_rim, n_all = np.bincount(pc[rim], minlength=npatch), np.bincount(pc, minlength=npatch)
    inner = np.stack([np.bincount(pc[~rim], summed[gc[~rim], k], npatch) for k in range(3)], axis=1)
    patch_n = np.stack([np.bincount(patch, N[:, k], npatch) for k in range(3)], axis=1)
    patch_n /= np.maximum(np.linalg.norm(patch_n, axis=1, keepdims=True), 1e-300)
    use = rim & (n_all[pc] > n_rim[pc])
    if use.any():
        guess = (n_all[pc[use], None] * patch_n[pc[use]] - inner[pc[use]]) / n_rim[pc[use], None]
        better = np.stack([np.bincount(gc[use], guess[:, k], ngroups) for k in range(3)], axis=1)
        length = np.linalg.norm(better, axis=1)
        ok = length > 1e-9
        better[ok] /= length[ok, None]
        ok &= np.einsum("ij,ij->i", better, summed) > math.cos(math.radians(crease_deg))
        summed[ok] = better[ok]
    corner_normals = summed[group].reshape(nf, 3, 3)

    # A flat much larger than the fillets around it is only tilted by a hair at
    # its corners. Make it exactly flat, so it is not shaded as a gentle curve.
    # The size test keeps the facets of a very fine mesh out of this.
    size = np.repeat(patch_area[patch], 3)
    smallest = np.full(ngroups, np.inf)
    np.minimum.at(smallest, group, size)
    is_flat = (np.einsum("ijk,ik->ij", corner_normals, N) > math.cos(math.radians(0.25))).all(axis=1)
    is_flat &= (size > 20.0 * smallest[group]).reshape(nf, 3).any(axis=1)
    corner_normals[is_flat] = N[is_flat, None]

    # At the tip of a cone the blend points along the axis, unlike any face
    # there. Take such corners from the other two corners of their own face.
    tip = np.einsum("ijk,ik->ij", corner_normals, N) < math.cos(math.radians(crease_deg))
    fi, ci = np.nonzero(tip & (tip.sum(axis=1) == 1)[:, None])
    corner_normals[fi, ci] = (corner_normals[fi, (ci + 1) % 3] + corner_normals[fi, (ci + 2) % 3]) / 2.0
    corner_normals = corner_normals.astype(np.float32)

    # Flat faces have no contour to follow. Walls and slopes get lines that run
    # up and down them; level faces get lines parallel to their longest edge, or
    # level on the page (left as zero here) if they are round.
    flat_dir = np.array([0.0, 0.0, 1.0]) - N[:, 2:3] * N
    level = np.abs(N[:, 2]) > 0.98
    if level.any():
        longest = np.zeros((npatch, 3))
        d = V[prep.adj_edges[~same, 1]] - V[prep.adj_edges[~same, 0]]
        order = np.argsort(np.linalg.norm(d, axis=1), kind="stable")
        for side in (0, 1):
            longest[patch[prep.adj_faces[~same, side][order]]] = d[order]   # last write = longest
        longest[np.linalg.norm(longest, axis=1) < 0.25 * np.sqrt(patch_area)] = 0.0
        flat_dir[level] = longest[patch[level]]
        flat_dir[level] -= np.einsum("ij,ij->i", flat_dir[level], N[level])[:, None] * N[level]

    out = SmoothSurface(corner_normals, region, flat_dir)
    prep.smooth_cache.clear()
    prep.smooth_cache[crease_deg] = out
    return out


def _smooth_within(fields, label, zc, reach):
    """Blur the images in `fields` without mixing across labels or depth jumps.
    Label -1 takes no part."""
    step = 1
    while step <= reach:
        for axis in (0, 1):
            if label.shape[axis] <= step:
                continue
            lo = (slice(None, -step),) if axis == 0 else (slice(None), slice(None, -step))
            hi = (slice(step, None),) if axis == 0 else (slice(None), slice(step, None))
            link = (label[lo] == label[hi]) & (label[lo] >= 0) & (np.abs(zc[lo] - zc[hi]) < 8.0 * step)
            for f in fields:
                flow = np.where(link, (f[hi] - f[lo]) * 0.25, 0.0).astype(f.dtype)
                f[lo] += flow
                f[hi] -= flow
        step *= 2


def _shade_blank_curves(tone, label, normals, clear, pt):
    """Darken, in place, every curved surface that would otherwise stay white, so that its
    darkest part gets lines. Without any, it looks flat. `normals` is (H,W,3)."""
    from scipy.ndimage import find_objects, label as pieces

    gap = CONTOUR_EDGE_GAP_PT * pt
    # Each piece that shows on the page counts by itself: a shaft on either side of a gear
    # is two. The borders in `clear` keep neighbouring surfaces apart.
    piece, _ = pieces((label >= 0) & (clear >= gap))
    for i, box in enumerate(find_objects(piece), 1):
        m = piece[box] == i
        if 2.0 * clear[box][m].max() < CONTOUR_MIN_WIDTH_PT * pt:
            continue
        t = tone[box][m]
        if (t >= 0.0).mean() > 0.1:
            continue
        n = normals[box][m]
        mean = n.mean(axis=0)
        turn = np.degrees(np.arccos(np.clip(n @ (mean / max(np.linalg.norm(mean), 1e-9)), -1.0, 1.0)))
        if 2.0 * np.percentile(turn, 95) > CONTOUR_MIN_TURN:
            view = tone[box]
            view[m] -= np.quantile(t, 1.0 - CONTOUR_MIN_SHARE)


def _contour_fields(prep, sx, sy, depth, facing, basis, params, origin, s, W, H, pt):
    """Per-pixel line spacing (0 = no line may pass), whether to shade, direction, and distance to the
    nearest outline or crease. `s` is pixels per model unit, `pt` pixels per point."""
    from scipy.ndimage import distance_transform_edt

    px, py = (sx - origin[0]) * s, (sy - origin[1]) * s
    _, ids = rasterize(px, py, depth, prep.faces, W, H, want_ids=True)
    mask = ids >= 0
    used, inv = np.unique(ids[mask], return_inverse=True)    # only faces that are seen
    surf = _smooth_surface(prep, float(params.crease_angle_deg))

    r, u, c = basis
    cam = np.stack([r, u, c], axis=1)
    F = prep.faces[used]
    sign = np.where(_towards(prep, facing, c)[used], 1.0, -1.0)
    ncorner = (surf.corner_normals[used] @ cam) * sign[:, None, None]
    la, le = math.radians(params.light_azimuth), math.radians(params.light_elevation)
    light = np.array([math.cos(le) * math.cos(la), math.cos(le) * math.sin(la), math.sin(le)])
    toward = -1.0 / depth if params.projection == "perspective" else depth
    zcorner = toward[F] * s

    # Every quantity below is linear over a triangle, so its page gradient is
    # exact and constant per face.
    X, Y = px[F], py[F]
    ex1, ey1, ex2, ey2 = X[:, 1] - X[:, 0], Y[:, 1] - Y[:, 0], X[:, 2] - X[:, 0], Y[:, 2] - Y[:, 0]
    det = ex1 * ey2 - ex2 * ey1

    def gradient(q):
        a, b = q[:, 1] - q[:, 0], q[:, 2] - q[:, 0]
        return (a * ey2 - b * ey1) / det, (b * ex1 - a * ex2) / det

    rows, cols = np.nonzero(mask)
    dx, dy = cols + 0.5 - X[inv, 0], rows + 0.5 - Y[inv, 0]

    def image(q, fill):
        gx, gy = gradient(q)
        val = q[inv, 0] + gx[inv] * dx + gy[inv] * dy
        out = np.full((H, W), fill, dtype=np.float32)
        out[mask] = np.clip(val, q.min(axis=1)[inv], q.max(axis=1)[inv])
        return out

    grads = [gradient(ncorner[:, :, k]) for k in range(3)]
    flat = np.sqrt(sum(gx * gx + gy * gy for gx, gy in grads)) * pt < 3e-4   # radius over ~45 in
    # Curved surfaces darken towards the outline, flat ones by the light alone.
    # Both are rescaled so that shading starts at 0 and is closest at 1.
    rim = 1.0 - ncorner[:, :, 2] - CONTOUR_LIGHT_BIAS * (ncorner[:, :, :2] @ light[:2])
    lit = 1.0 - ncorner @ light
    dark = np.where(flat[:, None], (lit - CONTOUR_FLAT[0]) / (CONTOUR_FLAT[1] - CONTOUR_FLAT[0]),
                    (rim - CONTOUR_CURVED[0]) / (CONTOUR_CURVED[1] - CONTOUR_CURVED[0]))
    tone = image(dark, -1.0)
    zc = image(zcorner, 0.0)

    # Direction: the way the surface normal changes least, which is along a
    # cylinder, around a ring, and parallel to the outline of a sphere.
    Jxx = sum(gx * gx for gx, _ in grads)
    Jxy = sum(gx * gy for gx, gy in grads)
    Jyy = sum(gy * gy for _, gy in grads)
    norm = np.where(flat, 1.0, Jxx + Jyy)     # equal say per pixel, however steep

    def spread(per_face):
        out = np.zeros((H, W), dtype=np.float32)
        out[mask] = np.where(flat, 0.0, per_face / norm)[inv]
        return out

    region = np.full((H, W), -1, dtype=np.int64)
    region[mask] = surf.region[used][inv]
    flat_px = np.zeros((H, W), dtype=bool)
    flat_px[mask] = flat[inv]
    Jxx, Jxy, Jyy = spread(Jxx), spread(Jxy), spread(Jyy)
    curved = np.where(flat_px, -1, region)
    _smooth_within([Jxx, Jxy, Jyy, tone], curved, zc, 8.0 * pt)   # rounds off visible facets
    theta = 0.5 * np.arctan2(2.0 * Jxy, Jxx - Jyy) + np.float32(math.pi / 2)
    ux, uy = np.cos(theta), np.sin(theta)

    # Flat faces: project the chosen direction on to the page (exact in
    # orthographic, taken at the face centre in perspective).
    if flat.any():
        d = surf.flat_dir[used] @ cam
        d[np.linalg.norm(d, axis=1) < 1e-12] = (1.0, 0.0, 0.0)
        if params.projection == "perspective":
            centre = zcorner.mean(axis=1) / s       # distance from the camera plane
            mid = np.stack([X.mean(axis=1) / s + origin[0], Y.mean(axis=1) / s + origin[1]], axis=1)
            D = prep.radius / math.sin(math.radians(min(max(float(params.fov_deg), 5.0), 120.0)) / 2.0) * 1.05
            d = np.stack([d[:, 0] * D / centre + mid[:, 0] * d[:, 2] / centre,
                          d[:, 1] * D / centre + mid[:, 1] * d[:, 2] / centre], axis=1)
        ang = np.arctan2(d[:, 1], d[:, 0])
        ux[flat_px] = np.cos(ang)[inv][flat[inv]]
        uy[flat_px] = np.sin(ang)[inv][flat[inv]]

    # Lines keep clear of creases, outlines and places where one part of a
    # surface passes in front of another.
    gx, gy = gradient(zcorner)
    slope = np.full((H, W), np.inf, dtype=np.float32)
    slope[mask] = np.hypot(gx, gy)[inv]
    border = np.zeros((H, W), dtype=bool)
    for lo, hi in (((slice(None, -1),), (slice(1, None),)),
                   ((slice(None), slice(None, -1)), (slice(None), slice(1, None)))):
        cut = (region[lo] != region[hi]) | (np.abs(zc[lo] - zc[hi]) > 4.0 + 2.0 * np.minimum(slope[lo], slope[hi]))
        border[lo] |= cut
        border[hi] |= cut
    clear = distance_transform_edt(~(border | ~mask)).astype(np.float32)
    normals = np.stack([image(ncorner[:, :, k], 0.0) for k in range(3)], axis=2)
    _shade_blank_curves(tone, curved, normals, clear, pt)

    k = np.clip(tone, 0.0, 1.0)
    base = max(float(params.hatch_spacing), 0.5) * pt
    wide = np.where(flat_px, CONTOUR_FLAT_GAP[0], CONTOUR_CURVED_GAP[0]) * base
    close = np.where(flat_px, CONTOUR_FLAT_GAP[1], CONTOUR_CURVED_GAP[1]) * base
    spacing = 1.0 / ((1.0 - k) / wide + k / close)
    spacing[~mask | (tone < -CONTOUR_FADE)] = 0.0
    return spacing, mask & (tone >= 0.0), ux, uy, clear


def _stamp(img, pts, radius):
    """Mark every pixel within radius[i] of pts[i]."""
    H, W = img.shape
    m = int(math.ceil(radius.max())) + 1
    oy, ox = np.mgrid[-m:m + 1, -m:m + 1]
    oy, ox = oy.ravel(), ox.ravel()
    ix = pts[:, :1].astype(np.int64) + ox
    iy = pts[:, 1:].astype(np.int64) + oy
    near = (ix + 0.5 - pts[:, :1]) ** 2 + (iy + 0.5 - pts[:, 1:]) ** 2 <= radius[:, None] ** 2
    near &= (ix >= 0) & (ix < W) & (iy >= 0) & (iy < H)
    img[iy[near], ix[near]] = True


def _simplify(pts, tol):
    """Drop points that lie within tol of the line through their neighbours."""
    keep = np.zeros(len(pts), dtype=bool)
    keep[[0, -1]] = True
    todo = [(0, len(pts) - 1)]
    while todo:
        a, b = todo.pop()
        if b - a < 2:
            continue
        d, q = pts[b] - pts[a], pts[a + 1:b] - pts[a]
        n = math.hypot(d[0], d[1])
        off = np.abs(d[0] * q[:, 1] - d[1] * q[:, 0]) / n if n > 1e-9 else np.hypot(q[:, 0], q[:, 1])
        i = int(np.argmax(off))
        if off[i] > tol:
            keep[a + 1 + i] = True
            todo += [(a, a + 1 + i), (a + 1 + i, b)]
    return pts[keep]


def _contour_lines(spacing, shaded, ux, uy, clear, pt):
    """Evenly spaced streamlines: grow each new line beside an existing one, at
    the spacing the tone asks for there. New lines start only where `shaded` is set. Returns a list
    of pixel polylines."""
    from collections import deque

    H, W = spacing.shape
    gap, step = CONTOUR_EDGE_GAP_PT * pt, 1.0 * pt
    inked = (spacing > 0) & (clear >= gap)
    no_seed = ~(inked & shaded)      # too close to an existing line to start one
    no_pass = ~inked                 # too close to continue one
    sp, fx, fy, blocked = spacing.item, ux.item, uy.item, no_pass.item
    max_steps = int(4 * (W + H) / step)

    def advance(x, y, dx, dy, h):
        """One midpoint step. None when the way ahead is closed."""
        for frac in (0.5, 1.0):
            i = int(y) * W + int(x)
            vx, vy = fx(i), fy(i)
            dot = vx * dx + vy * dy
            if dot < 0:
                vx, vy, dot = -vx, -vy, -dot
            if dot < 0.8:
                return None
            nx, ny = x + vx * h * frac, y + vy * h * frac
            if not (0 <= nx < W and 0 <= ny < H) or blocked(int(ny) * W + int(nx)):
                return None
            if frac == 0.5:
                mx, my, x0, y0 = nx, ny, x, y
                x, y = mx, my
                i = int(y) * W + int(x)
                vx, vy = fx(i), fy(i)
                if vx * dx + vy * dy < 0:
                    vx, vy = -vx, -vy
                if vx * dx + vy * dy < 0.8:
                    return None
                nx, ny = x0 + vx * h, y0 + vy * h
                if not (0 <= nx < W and 0 <= ny < H) or blocked(int(ny) * W + int(nx)):
                    return None
                return nx, ny, vx, vy

    def trace(x, y, dx, dy):
        path, x0, y0 = [], x, y
        near = max(0.6 * sp(int(y) * W + int(x)), 0.75 * step)
        travelled_out = False
        while len(path) < max_steps:
            nxt = advance(x, y, dx, dy, step)
            if nxt is None:                       # creep up to the edge
                h = step / 2
                while h > 0.2:
                    nxt = advance(x, y, dx, dy, h)
                    if nxt is not None:
                        x, y, dx, dy = nxt
                        path.append((x, y))
                    h /= 2
                return path, False
            x, y, dx, dy = nxt
            path.append((x, y))
            dist = math.hypot(x - x0, y - y0)
            if dist > 3 * near:
                travelled_out = True
            elif travelled_out and dist < near:   # back at the start: closed loop
                path.append((x0, y0))
                return path, True
        return path, False

    lines, queue = [], deque()
    min_len, min_loose = 3.0 * pt, 14.0 * pt

    def loose(p):
        """True if a line stops here in mid-surface rather than at an edge."""
        return clear.item(int(p[1]) * W + int(p[0])) > gap + 1.5 * pt

    # Fallback seeds, darkest first, reach every area the growth step cannot.
    g = max(int(pt), 1)
    gy, gx = np.nonzero(~no_seed[::g, ::g])
    order = np.argsort(spacing[::g, ::g][gy, gx], kind="stable")
    scan = zip(((gx[order] * g) + 0.5).tolist(), ((gy[order] * g) + 0.5).tolist())
    while True:
        if queue:
            x, y = queue.popleft()
        else:
            nxt = next(scan, None)
            if nxt is None:
                return lines
            x, y = nxt
        if not (0 <= x < W and 0 <= y < H) or no_seed.item(int(y) * W + int(x)):
            continue
        i = int(y) * W + int(x)
        dx, dy = fx(i), fy(i)
        ahead, closed = trace(x, y, dx, dy)
        behind = [] if closed else trace(x, y, -dx, -dy)[0]
        pts = np.array(behind[::-1] + [(x, y)] + ahead)
        length = np.hypot(*np.diff(pts, axis=0).T).sum()
        if length < min_len or (length < min_loose and not closed and (loose(pts[0]) or loose(pts[-1]))):
            _stamp(no_seed, pts, np.full(len(pts), pt))    # a scrap: leave it out
            continue
        lines.append(_simplify(pts, 0.03 * pt))
        ix, iy = pts[:, 0].astype(np.int64), pts[:, 1].astype(np.int64)
        d = spacing[iy, ix]
        _stamp(no_seed, pts, 0.92 * d)
        _stamp(no_pass, pts, 0.60 * d)
        nrm = np.stack([-uy[iy, ix], ux[iy, ix]], axis=1)
        for i in range(0, len(pts), 4):
            for sgn in (1.0, -1.0):
                queue.append(tuple((pts[i] + sgn * d[i] * nrm[i]).tolist()))


# ─────────────────────────────────────────────────────────────────────────────
# One view
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class ViewResult:
    name: str
    outline: list                 # polylines in view units
    detail: list
    detail_widths: np.ndarray     # pt, one per detail polyline
    hatch: list                   # polylines, or an (S,2,2) array of segments
    dots: np.ndarray              # (M,2)
    extents: tuple                # xmin, xmax, ymin, ymax
    stats: dict = field(default_factory=dict)
    azimuth: float = 0.0
    elevation: float = 0.0

    @property
    def size(self):
        return self.extents[1] - self.extents[0], self.extents[3] - self.extents[2]

    @property
    def centre(self):
        return (self.extents[0] + self.extents[1]) / 2.0, (self.extents[2] + self.extents[3]) / 2.0


def view_extents(prep, az, el, params):
    sx, sy, _, _, _ = _project(prep, az, el, params)
    return float(sx.min()), float(sx.max()), float(sy.min()), float(sy.max())


def compute_view(prep: PreparedMesh, name: str, az: float, el: float,
                 params: DrawingParams, inches_per_unit: float) -> ViewResult:
    sx, sy, depth, facing, basis = _project(prep, az, el, params)
    xmin, xmax, ymin, ymax = float(sx.min()), float(sx.max()), float(sy.min()), float(sy.max())
    res = int(min(max(int(params.hlr_resolution), 400), 6000))
    pad = 3
    s = (res - 2 * pad) / max(xmax - xmin, ymax - ymin, 1e-12)
    W = int(math.ceil((xmax - xmin) * s)) + 2 * pad
    H = int(math.ceil((ymax - ymin) * s)) + 2 * pad
    px, py = (sx - xmin) * s + pad, (sy - ymin) * s + pad

    want_shade = params.shading in ("hatch", "stipple")
    zbuf, ids = rasterize(px, py, depth, prep.faces, W, H, want_ids=True)
    zdil = _max_filter3(zbuf)
    eps = DEPTH_TOLERANCE * float(depth.max() - depth.min() + 1e-30)

    # Candidate edges. Creases are tested on both sides of the object: the
    # depth buffer, not face direction, decides what is visible.
    f0, f1 = prep.adj_faces[:, 0], prep.adj_faces[:, 1]
    sil = facing[f0] != facing[f1]
    crease = ~sil & _crease_edges(prep, float(params.crease_angle_deg))
    edges = np.concatenate([prep.adj_edges[sil], prep.odd_edges, prep.adj_edges[crease]])
    n_outline = int(sil.sum()) + len(prep.odd_edges)

    slopes = np.full((len(edges), 2, 2), np.nan)
    tri = prep.faces
    x1, y1, z1, x2, y2, z2 = (q[tri[:, i]] - q[tri[:, 0]] for i in (1, 2) for q in (px, py, depth))
    det = x1 * y2 - x2 * y1
    span2 = np.maximum(x1 ** 2 + y1 ** 2, x2 ** 2 + y2 ** 2)
    with np.errstate(divide="ignore", invalid="ignore"):
        slope = np.stack([(z1 * y2 - z2 * y1) / det, (z2 * x1 - z1 * x2) / det], axis=1)
    slope[np.abs(det) < 1e-6 * span2] = np.nan          # edge-on, so no depth to speak of
    slopes[:int(sil.sum())] = slope[prep.adj_faces[sil]]
    slopes[n_outline:] = slope[prep.adj_faces[crease]]

    normals = _surface_normals(prep)
    seen_normals = np.where(_towards(prep, facing, basis[2])[:, None], normals, -normals)    # whichever way faces are wound
    cross, meet = _crossings(px, py, depth, prep.faces, seen_normals, prep.adj_faces, ids, float(params.crease_angle_deg))
    slopes = np.concatenate([slopes, slope[meet]])
    A = np.concatenate([np.stack([px, py, depth], axis=1)[edges[:, 0]], cross[:, 0]])
    B = np.concatenate([np.stack([px, py, depth], axis=1)[edges[:, 1]], cross[:, 1]])
    # Only the outside of the object gets the heavy line. Edges inside it, even
    # where one part hides another, are drawn as detail.
    level = np.full(len(A), eps)
    if prep.smoothed:       # a fold no higher than smoothing may move things is no fold
        folds = np.ones(len(A), dtype=bool)
        folds[int(sil.sum()):n_outline] = False         # but an open edge is an edge
        level[folds] = max(eps, SMOOTH_MOVE * 0.5 * float(np.ptp(depth)))
    segs, src, outside = _visible_segments(*A.T, *B.T, zbuf, zdil, eps,
                                           _around_object(zbuf), slopes,
                                           _smooth_test(zbuf, ids, seen_normals, slope, level,
                                                        float(params.crease_angle_deg) / 2.0))
    is_outline = (src < n_outline) & outside
    min_len = float(params.min_line_px)
    if prep.smoothed:
        min_len = max(min_len, ROUGH_MIN_MM / 25.4 / inches_per_unit * s)
    to_units = lambda p: (p - pad) / s + np.array([xmin, ymin])
    so, sd = segs[is_outline], segs[~is_outline]
    outline = [to_units(c) for c in _chain(so, min_len, _node_keys(sd))]
    detail = [to_units(c) for c in _chain(sd, min_len, _node_keys(so))]
    detail_widths = _thin_when_crowded(detail, outline, float(params.line_width_detail),
                                       float(params.line_width_outline), 72.0 * inches_per_unit)

    hatch, dots = np.zeros((0, 2, 2)), np.zeros((0, 2))
    if want_shade:
        dark, mask = _darkness_image(prep, ids, facing, basis, params)
        spacing_px = float(params.hatch_spacing) / 72.0 / inches_per_unit * s
        if params.shading == "hatch":
            hatch = to_units(_hatch_lines(dark, mask, spacing_px, float(params.hatch_angle)))
        else:
            dots = to_units(_stipple_dots(dark, mask, spacing_px))
    elif params.shading == "contour":
        # Sampled at a fixed resolution on the page, whatever hlr_resolution is.
        cs = min(72.0 * inches_per_unit * CONTOUR_PX_PER_PT, s * 4000.0 / res)
        origin = (xmin - pad / cs, ymin - pad / cs)
        cw = int(math.ceil((xmax - xmin) * cs)) + 2 * pad
        ch = int(math.ceil((ymax - ymin) * cs)) + 2 * pad
        pt = cs / (72.0 * inches_per_unit)
        fields = _contour_fields(prep, sx, sy, depth, facing, basis, params, origin, cs, cw, ch, pt)
        hatch = [p / cs + np.array(origin) for p in _contour_lines(*fields, pt)]

    return ViewResult(name, outline, detail, detail_widths, hatch, dots, (xmin, xmax, ymin, ymax),
                      stats={"buffer": (W, H), "candidate_edges": int(len(A)),
                             "outline_paths": len(outline), "detail_paths": len(detail)},
                      azimuth=float(az), elevation=float(el))


# ─────────────────────────────────────────────────────────────────────────────
# Rendering
# ─────────────────────────────────────────────────────────────────────────────

def _new_page(w_in, h_in, dpi):
    fig = plt.figure(figsize=(w_in, h_in), dpi=dpi)
    fig.patch.set_facecolor("white")
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, w_in)
    ax.set_ylim(0, h_in)
    ax.axis("off")
    return fig, ax


def stand_up(params) -> np.ndarray:
    """Matrix from the axes of the file to those of the drawing, as in prepare_mesh."""
    a = math.radians(float(params.model_rotation_deg))
    spin = np.array([[math.cos(a), -math.sin(a), 0.0], [math.sin(a), math.cos(a), 0.0], [0.0, 0.0, 1.0]])
    return spin @ np.array([[1.0, 0, 0], [0, 0, -1], [0, 1, 0]]) if str(params.up_axis).lower() == "y" else spin


@lru_cache(maxsize=512)
def _ink_box(text):
    """Left, bottom, width and height of a number's ink in inches, from where the text starts."""
    b = TextPath((0, 0), text, size=LABEL_PT, prop=FontProperties(family="serif")).get_extents()
    return b.x0 / 72.0, b.y0 / 72.0, b.width / 72.0, b.height / 72.0


def numbers_on(view: ViewResult, params):
    """The part numbers of one view: (index, text, tip in view units, offset in inches)."""
    figure = "perspective" if view.name == "view" else view.name
    right, up, _ = camera_basis(view.azimuth, view.elevation)
    turn = stand_up(params)
    for k, n in enumerate(params.part_numbers):
        if n.figure == figure:
            p = turn @ np.asarray(n.at, dtype=float)
            yield k, n.number, np.array([p @ right, p @ up]), np.asarray(n.offset, dtype=float) / 25.4


def lead_line(tip, middle, width, height):
    """From just beside a number to the spot it names. None if the spot is that close already."""
    d = np.asarray(tip) - middle
    half = np.array([width, height]) / 2.0 + LEAD_GAP
    with np.errstate(divide="ignore"):
        t = float(np.min(half / np.abs(d)))
    return None if t >= 1.0 else (middle + t * d, np.asarray(tip))


def _draw_view(ax, view: ViewResult, cx, cy, scale, params, label=None):
    """Draw a view centred at (cx, cy) inches with `scale` inches per model unit."""
    vx, vy = view.centre
    off = np.array([cx - vx * scale, cy - vy * scale])
    tf = lambda p: p * scale + off
    kw = dict(colors="black", capstyle="round", joinstyle="round")
    if len(view.hatch):
        ax.add_collection(LineCollection([tf(h) for h in view.hatch], linewidths=0.35, zorder=1, **kw))
    if len(view.dots):
        d = tf(view.dots)
        ax.scatter(d[:, 0], d[:, 1], s=0.5, c="black", linewidths=0, zorder=1)
    if view.detail:
        ax.add_collection(LineCollection([tf(c) for c in view.detail],
                                         linewidths=view.detail_widths, zorder=2, **kw))
    if view.outline:
        ax.add_collection(LineCollection([tf(c) for c in view.outline],
                                         linewidths=float(params.line_width_outline), zorder=3, **kw))
    if label:
        ax.text(cx, cy - view.size[1] * scale / 2.0 - 0.12, label, ha="center", va="top",
                fontsize=LABEL_PT, fontfamily="serif", color="black")
    for _, text, spot, offset in numbers_on(view, params):
        tip = tf(spot)
        x0, y0, w, h = _ink_box(text)
        middle = tip + offset
        ax.text(middle[0] - w / 2.0 - x0, middle[1] - h / 2.0 - y0, text, ha="left", va="baseline",
                fontsize=LABEL_PT, fontfamily="serif", color="black", parse_math=False)
        lead = lead_line(tip, middle, w, h)
        if lead is not None:
            ax.add_collection(LineCollection([np.array(lead)], linewidths=LEAD_PT, zorder=4, **kw))


def _save(fig, fmt, dpi):
    buf = io.BytesIO()
    fig.savefig(buf, format=fmt, dpi=dpi, facecolor="white")
    plt.close(fig)
    return buf.getvalue()


def _render_single(view, scale, params, fmt, label):
    w, h = float(params.image_width_inches), float(params.image_height_inches)
    fig, ax = _new_page(w, h, params.output_dpi)
    lab = LABEL_SPACE if label else 0.0
    _draw_view(ax, view, w / 2.0, (h + lab) / 2.0, scale, params, label)
    return _save(fig, fmt, params.output_dpi)


def _single_scale(prep, extents, params):
    w, h = float(params.image_width_inches), float(params.image_height_inches)
    m = 0.25
    lab = LABEL_SPACE if params.show_figure_label else 0.0
    aw, ah = max(w - 2 * m, 0.1), max(h - 2 * m - lab, 0.1)
    if params.fit == "tight":
        return min(aw / max(extents[1] - extents[0], 1e-12), ah / max(extents[3] - extents[2], 1e-12))
    return min(aw, ah) / (2.0 * prep.radius)


def _standard_angles(params):
    az0, el0 = float(params.view_azimuth), float(params.view_elevation)
    out = [(n, az0 if az is None else az, el0 if el is None else el) for n, az, el in STANDARD_VIEWS]
    if params.view_set == "main":
        return [v for v in out if v[0] in MAIN_VIEWS]
    if params.rear_perspective:
        # The opposite corner: it shows how deep recesses in the rear, left and bottom
        # are, which none of the seven views does.
        out.append(("rear perspective", (az0 + 180.0) % 360.0, -el0))
    return out


def _shared_scale(extents_list, cell_w, cell_h):
    mw = max(e[1] - e[0] for e in extents_list)
    mh = max(e[3] - e[2] for e in extents_list)
    return 0.94 * min(cell_w / max(mw, 1e-12), cell_h / max(mh, 1e-12))


def _sheet_cell(i, per_sheet):
    """Middle of the space for view number i (from 0) on its sheet, in inches from the bottom left."""
    cell_h = (SHEET_H - MARGIN_T - MARGIN_B - NUMBER_SPACE) / per_sheet
    top = SHEET_H - MARGIN_T - NUMBER_SPACE - (i % per_sheet) * cell_h
    return MARGIN_L + (SHEET_W - MARGIN_L - MARGIN_R) / 2.0, top - (cell_h - LABEL_SPACE) / 2.0


def _render_sheets_pdf(views, scale, params, per_sheet, labels=None):
    if labels is None:
        labels = [f"FIG. {i + 1}" if params.show_figure_label else None for i in range(len(views))]
    buf = io.BytesIO()
    middle = _sheet_cell(0, per_sheet)[0]
    sheets = math.ceil(len(views) / per_sheet)
    header = [t for t in (str(params.sheet_title).strip(), str(params.sheet_id).strip()) if t]
    # Without a date, the same drawing always gives the same file.
    with PdfPages(buf, metadata={"CreationDate": None}) as pdf:
        for i in range(0, len(views), per_sheet):
            fig, ax = _new_page(SHEET_W, SHEET_H, 72)
            for k, text in enumerate(header):
                ax.text(middle, SHEET_H - 0.38 - 0.25 * k, text, ha="center", va="top", fontsize=LABEL_PT,
                        fontfamily="serif", color="black", parse_math=False)
            ax.text(middle, SHEET_H - MARGIN_T - 0.02, f"{i // per_sheet + 1}/{sheets}", ha="center",
                    va="top", fontsize=NUMBER_PT, fontfamily="serif", color="black")
            for j, v in enumerate(views[i:i + per_sheet]):
                _draw_view(ax, v, *_sheet_cell(i + j, per_sheet), scale, params, labels[i + j])
            pdf.savefig(fig, facecolor="white")
            plt.close(fig)
    return buf.getvalue()


@dataclass
class SheetSet:
    """Finished sheets, with what went into them."""
    pdf: bytes
    angles: list            # (name, azimuth, elevation) of each view
    views: list
    scale: float            # inches per part unit
    per_sheet: int
    labels: list
    plain_pdf: bytes        # the same sheets without part numbers

    def numbered(self, params) -> "SheetSet":
        """The same sheets with other part numbers. Nothing is drawn anew, so this is quick."""
        pdf = self.plain_pdf
        if params.part_numbers:
            pdf = _render_sheets_pdf(self.views, self.scale, params, self.per_sheet, self.labels)
        return replace(self, pdf=pdf)

    def numbers(self, params):
        """Where each part number lies: its index, view, sheet, tip (x, y) and ink box
        (left, bottom, width, height), in inches from the bottom left of the sheet."""
        out = []
        for i, v in enumerate(self.views):
            for k, text, spot, offset in numbers_on(v, params):
                tip = np.array(_sheet_cell(i, self.per_sheet)) + (spot - np.array(v.centre)) * self.scale
                w, h = _ink_box(text)[2:]
                x, y = tip + offset - np.array([w, h]) / 2.0
                out.append(dict(index=k, text=text, view=i, sheet=i // self.per_sheet, tip=tuple(tip), box=(x, y, w, h)))
        return out

    def on_sheet(self, i, x_mm, y_mm):
        """Where a point of view i, in sheet mm from the part's centre, lies:
        sheet number (from 0), and share of the sheet from the left and from the top."""
        v, (cx, cy) = self.views[i], _sheet_cell(i, self.per_sheet)
        x = cx + x_mm / 25.4 - v.centre[0] * self.scale
        y = cy + y_mm / 25.4 - v.centre[1] * self.scale
        return i // self.per_sheet, x / SHEET_W, 1.0 - y / SHEET_H


VIEW_THREADS = 4                # views worked out side by side. Each may need some 500 MB
THREADED_FACES = 1_000_000      # bigger parts are drawn one view at a time, to save memory


def _compute_views(prep, angles, params, scale):
    """Several views at once: the array work leaves Python free to run threads side by side."""
    workers = min(VIEW_THREADS, os.cpu_count() or 1, len(angles)) if len(prep.faces) <= THREADED_FACES else 1
    if params.shading == "contour":
        _smooth_surface(prep, float(params.crease_angle_deg))      # shared by all views, so work it out once
    with ThreadPoolExecutor(workers) as pool:
        return list(pool.map(lambda q: compute_view(prep, *q, params, scale), angles))


def draw_sheets(prep: PreparedMesh, params: DrawingParams) -> SheetSet:
    """The PDF sheets of the standard set, or one sheet holding a single view."""
    p = copy.copy(params)
    p.projection = "orthographic"
    if p.view_mode == "standard":
        angles, labels = _standard_angles(p), None
        per_sheet = 1 if int(p.views_per_sheet) == 1 else 2
    else:
        angles, per_sheet = [("view", float(p.view_azimuth), float(p.view_elevation))], 1
        labels = [str(p.figure_label).strip() if p.show_figure_label else None]
    uw = SHEET_W - MARGIN_L - MARGIN_R
    uh = (SHEET_H - MARGIN_T - MARGIN_B - NUMBER_SPACE) / per_sheet - LABEL_SPACE
    if p.patent_type == "utility":
        uw, uh = uw - 2 * NUMBER_ROOM[0], uh - 2 * NUMBER_ROOM[1]
    scale = _shared_scale([view_extents(prep, az, el, p) for _, az, el in angles], uw, uh)
    views = _compute_views(prep, angles, p, scale)
    numbers, p.part_numbers = p.part_numbers, ()
    plain = _render_sheets_pdf(views, scale, p, per_sheet, labels)
    p.part_numbers = numbers
    return SheetSet(plain, angles, views, scale, per_sheet, labels, plain).numbered(p)


def _numbered_pictures(sheets: SheetSet, params, fmt):
    """The figures as on the sheets, with their part numbers: a zip of SVGs, or one PNG."""
    w = SHEET_W - MARGIN_L - MARGIN_R
    h = (SHEET_H - MARGIN_T - MARGIN_B - NUMBER_SPACE) / sheets.per_sheet
    n = len(sheets.views)
    labels = sheets.labels or [f"FIG. {i + 1}" if params.show_figure_label else None for i in range(n)]
    if fmt == "png":
        cols = min(n, 4)
        rows = math.ceil(n / cols)
        fig, ax = _new_page(cols * w, rows * h, PREVIEW_DPI)
        for i, v in enumerate(sheets.views):
            _draw_view(ax, v, (i % cols + 0.5) * w, (rows - i // cols - 0.5) * h + LABEL_SPACE / 2.0, sheets.scale, params, labels[i])
        return _save(fig, "png", PREVIEW_DPI)
    files = []
    for v, label in zip(sheets.views, labels):
        fig, ax = _new_page(w, h, 72)
        _draw_view(ax, v, w / 2.0, (h + LABEL_SPACE) / 2.0, sheets.scale, params, label)
        files.append(_save(fig, "svg", 72))
    if params.view_mode != "standard":
        return files[0]
    return _zip_figures(sheets.angles, files)


def _zip_figures(angles, files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for i, ((name, _, _), data) in enumerate(zip(angles, files), 1):
            z.writestr(f"FIG_{i}_{name.replace(' ', '_')}.svg", data)
    return buf.getvalue()


def _seen_from(azimuth, elevation):
    """The sides a slanted view shows, in words: "top, front and right side"."""
    az, el = math.radians(azimuth), math.radians(elevation)
    shows = [(math.sin(el), "top", "bottom"), (math.cos(az) * math.cos(el), "front", "rear"),
             (math.sin(az) * math.cos(el), "right side", "left side")]
    sides = [pos if q > 0 else neg for q, pos, neg in shows if abs(q) > 0.02]
    return " and ".join([", ".join(sides[:-1]), sides[-1]] if len(sides) > 1 else sides)


def figure_descriptions(params: DrawingParams) -> list[str]:
    """The sentences that go with the standard set in the text of the application."""
    title = str(params.sheet_title).strip() or "[title of the article]"
    if title[1:2].islower():
        title = title[0].lower() + title[1:]        # it lands in the middle of a sentence
    if title.split()[0].lower() not in ("a", "an", "the"):
        title = ("an " if title[0].lower() in "aeiou" else "a ") + title
    usual = {"front": "front elevational", "rear": "rear elevational", "left side": "left side elevational",
             "right side": "right side elevational", "top": "top plan", "bottom": "bottom plan"}
    out = []
    if params.patent_type == "utility":
        for i, (name, az, el) in enumerate(_standard_angles(params), 1):
            kind = _seen_from(az, el) + " perspective" if name == "rear perspective" else name
            thing = title if i == 1 else "the " + title.split(" ", 1)[-1] + " of FIG. 1"
            out.append(f"FIG. {i} is a {kind} view of {thing}")
        return _as_list(out)
    for i, (name, az, el) in enumerate(_standard_angles(params), 1):
        kind = usual.get(name) or _seen_from(az, el) + " perspective"
        out.append(f"FIG. {i} is a {kind} view " + (f"of {title}, showing the new design" if i == 1 else "thereof"))
    return _as_list(out)


def _as_list(out):
    return [t + (";" if i < len(out) - 2 else "; and" if i == len(out) - 2 else ".") for i, t in enumerate(out)]


PREVIEW_CELL, PREVIEW_DPI = 5.0, 150    # inches per view, and pixels per inch


def _preview_scale(extents_list):
    return _shared_scale(extents_list, PREVIEW_CELL - 0.3, PREVIEW_CELL - 0.3)


def _render_contact_png(views, params):
    """All views on one preview image, shared scale. Drawn near the size of the PDF
    sheets, so that line weights look the same against the part as they will there."""
    cols, cw, gap = 4, PREVIEW_CELL, 0.3
    label = LABEL_SPACE + 0.3
    scale = _preview_scale([v.extents for v in views])
    rows = [views[i:i + cols] for i in range(0, len(views), cols)]
    heights = [max(v.size[1] for v in row) * scale + label + 2 * gap for row in rows]
    fig, ax = _new_page(cols * cw, sum(heights), PREVIEW_DPI)
    top, k = sum(heights), 0
    for row, h in zip(rows, heights):
        cy = top - gap - (h - label - 2 * gap) / 2.0
        for c_, v in enumerate(row):
            k += 1
            cx = (c_ + 0.5) * cw
            _draw_view(ax, v, cx, cy, scale, params, f"FIG. {k}" if params.show_figure_label else None)
            ax.text(cx, cy - v.size[1] * scale / 2.0 - 0.36, v.name, ha="center", va="top",
                    fontsize=10, color="#666666")
        top -= h
    return _save(fig, "png", PREVIEW_DPI)


# ─────────────────────────────────────────────────────────────────────────────
# Public API
# ─────────────────────────────────────────────────────────────────────────────

MIMETYPES = {"png": "image/png", "svg": "image/svg+xml", "pdf": "application/pdf",
             "zip": "application/zip"}


def generate(stl_bytes: bytes, params: DrawingParams, prep: PreparedMesh | None = None):
    """Returns (data_bytes, mimetype, filename)."""
    fmt = str(params.output_format).lower()
    if fmt not in ("png", "svg", "pdf"):
        raise ValueError("output_format must be png, svg or pdf")
    prep = prep or prepare_mesh(stl_bytes, params)

    if params.part_numbers and fmt != "pdf":
        data = _numbered_pictures(draw_sheets(prep, params), params, fmt)
        if params.view_mode != "standard":
            return data, MIMETYPES[fmt], f"patent_drawing.{fmt}"
        return (data, MIMETYPES["png"], "patent_drawings_preview.png") if fmt == "png" else \
            (data, MIMETYPES["zip"], "patent_drawings_svg.zip")

    if params.view_mode != "standard":
        ext = view_extents(prep, params.view_azimuth, params.view_elevation, params)
        scale = _single_scale(prep, ext, params)
        view = compute_view(prep, "view", params.view_azimuth, params.view_elevation, params, scale)
        label = params.figure_label if params.show_figure_label else None
        return _render_single(view, scale, params, fmt, label), MIMETYPES[fmt], f"patent_drawing.{fmt}"

    if fmt == "pdf":
        return draw_sheets(prep, params).pdf, MIMETYPES["pdf"], "patent_drawings.pdf"

    # Standard views: always orthographic, one shared scale.
    p = copy.copy(params)
    p.projection = "orthographic"
    angles = _standard_angles(p)
    extents = [view_extents(prep, az, el, p) for _, az, el in angles]

    if fmt == "svg":
        p.fit = "sphere"
        scale = _single_scale(prep, extents[0], p)
        files = [_render_single(compute_view(prep, n, az, el, p, scale), scale, p, "svg",
                                f"FIG. {i}" if p.show_figure_label else None) for i, (n, az, el) in enumerate(angles, 1)]
        return _zip_figures(angles, files), MIMETYPES["zip"], "patent_drawings_svg.zip"

    scale = _preview_scale(extents)
    views = [compute_view(prep, n, az, el, p, scale) for n, az, el in angles]
    return _render_contact_png(views, p), MIMETYPES["png"], "patent_drawings_preview.png"


def generate_patent_drawing(stl_bytes: bytes, params: DrawingParams) -> bytes:
    """Backwards-compatible entry point: returns just the output bytes."""
    return generate(stl_bytes, params)[0]


# ─────────────────────────────────────────────────────────────────────────────
# Command line:  python patent_drawing.py part.stl --views standard --format pdf
# ─────────────────────────────────────────────────────────────────────────────

def main(argv=None):
    import argparse
    import time

    ap = argparse.ArgumentParser(description="STL -> patent-style line drawings")
    ap.add_argument("stl")
    ap.add_argument("-o", "--output")
    ap.add_argument("--views", choices=["single", "standard"], default="standard")
    ap.add_argument("--format", choices=["png", "svg", "pdf"], default="pdf")
    ap.add_argument("--azimuth", type=float, default=45.0)
    ap.add_argument("--elevation", type=float, default=30.0)
    ap.add_argument("--up", choices=["z", "y"], default="z")
    ap.add_argument("--no-rear-perspective", action="store_true", help="leave out FIG. 8, seen from behind and below")
    ap.add_argument("--rotate", type=float, default=0.0, help="spin model about the up axis (deg)")
    ap.add_argument("--crease", type=float, default=25.0)
    ap.add_argument("--smoothing", choices=["auto", "on", "off"], default="auto",
                    help="auto: smooth surfaces that are rough like a 3D scan; off: draw the file exactly as it is")
    ap.add_argument("--shading", choices=["none", "contour", "hatch", "stipple"], default="none",
                    help="contour: lines that follow the surface; hatch: straight lines at one angle")
    ap.add_argument("--shading-spacing", type=float, default=5.0,
                    help="widest gap between shading lines (pt); smaller = darker")
    ap.add_argument("--resolution", type=int, default=2400)
    a = ap.parse_args(argv)

    params = DrawingParams(view_mode=a.views, output_format=a.format, view_azimuth=a.azimuth,
                           view_elevation=a.elevation, rear_perspective=not a.no_rear_perspective, up_axis=a.up, smoothing=a.smoothing, model_rotation_deg=a.rotate,
                           crease_angle_deg=a.crease, shading=a.shading,
                           hatch_spacing=a.shading_spacing, hlr_resolution=a.resolution)
    t0 = time.time()
    with open(a.stl, "rb") as f:
        stl = f.read()
    prep = prepare_mesh(stl, params)
    data, _, name = generate(stl, params, prep)
    out = a.output or name
    with open(out, "wb") as f:
        f.write(data)
    print(f"Wrote {out} ({len(data) / 1024:.0f} KB) in {time.time() - t0:.1f}s")
    for note in prep.notes:
        print("Note:", note)


if __name__ == "__main__":
    main()
