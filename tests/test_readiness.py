"""
Two things are tested: that the checks themselves catch planted mistakes, and that
no part made in code draws worse than it did when readiness/baseline.json was saved.

    pip install -r requirements-dev.txt
    python -m pytest
"""

import io
import json

import numpy as np
import pytest
import trimesh

import patent_drawing as pd
from readiness import clarity, parts, run, sheet_rules
from readiness.reference import Reference, check_view

SCALE = 0.05        # inches per part unit
PART = {p.name: p for p in parts.MADE}


def draw(stl, az=45.0, el=30.0, **kw):
    params = pd.DrawingParams(**kw)
    v = pd.compute_view(pd.prepare_mesh(stl, params), "view", az, el, params, SCALE)
    return v.outline + v.detail


def verdict(stl, lines, az=45.0, el=30.0, **kw):
    return check_view(Reference(stl), "view", az, el, lines, SCALE, **kw)


@pytest.fixture(scope="module")
def bracket():
    stl = PART["Bracket"].load()
    return stl, draw(stl)


# ── The line check ───────────────────────────────────────────────────────────

def test_correct_drawing_passes(bracket):
    c = verdict(*bracket)
    assert c.ok and c.expected_mm > 100


def test_erased_line_is_found(bracket):
    stl, lines = bracket
    cut = max(range(len(lines)), key=lambda i: np.hypot(*np.diff(lines[i], axis=0).T).sum())
    c = verdict(stl, lines[:cut] + lines[cut + 1:])
    assert c.missing and not c.false


def test_small_gap_is_found():
    """2 mm rubbed out of one straight edge of a cube."""
    stl = trimesh.creation.box((20, 20, 20)).export(file_type="stl")
    whole = [np.array(p, float) for p in ([(-10, -10), (10, -10)], [(10, -10), (10, 10)], [(10, 10), (-10, 10)], [(-10, 10), (-10, -10)])]
    assert verdict(stl, whole, 0, 0).ok
    g = 1.0 / (SCALE * 25.4)
    broken = [np.array([(-10, -10), (-g, -10)]), np.array([(g, -10), (10, -10)])] + whole[1:]
    c = verdict(stl, broken, 0, 0)
    assert len(c.missing) == 1 and not c.false
    assert 1.0 < c.missing[0][0] < 2.5


def test_false_line_is_found(bracket):
    stl, lines = bracket
    c = verdict(stl, lines + [np.array([(4.0, -8.0), (14.0, -1.0)])])
    assert c.false and not c.missing


def test_shifted_line_is_both_missing_and_false(bracket):
    stl, lines = bracket
    c = verdict(stl, [l + 0.6 for l in lines])
    assert c.missing and c.false


def test_hidden_line_shown_is_false():
    """A wire-frame drawing of a cube shows three edges that are really hidden."""
    m = trimesh.creation.box((20, 20, 20))
    stl = m.export(file_type="stl")
    r, u = pd.camera_basis(45, 30)[:2]
    wire = [np.column_stack([m.vertices[e] @ r, m.vertices[e] @ u])
            for e, a in zip(m.face_adjacency_edges, m.face_adjacency_angles) if a > 0.1]
    assert len(wire) == 12
    c = verdict(stl, wire)
    assert len(c.false) == 3 and not c.missing


def test_edge_beside_a_steep_surface_counts():
    """Seen almost edge-on, a surface changes depth fast. That must not hide its edge."""
    stl = PART["Hex nut"].load()
    assert not verdict(stl, draw(stl)).false


def ridge(x, turn_deg):
    """A cube whose top is split by a strip 0.004 wide that is tilted by turn_deg."""
    m = trimesh.creation.box((20, 20, 20))
    top = m.triangles_center[:, 2] > 9.99
    w, d = 0.002, 0.002 * np.tan(np.radians(turn_deg))
    q = lambda a, za, b, zb: [[(a, -10, za), (b, -10, zb), (b, 10, zb)], [(a, -10, za), (b, 10, zb), (a, 10, za)]]
    tri = np.concatenate([m.triangles[~top], q(-10, 10, x - w, 10), q(x - w, 10, x + w, 10 + d), q(x + w, 10 + d, 10, 10 + d)])
    return trimesh.Trimesh(**trimesh.triangles.to_kwargs(tri)).export(file_type="stl")


def test_sliver_in_a_smooth_face_needs_no_line():
    """Neither method may see an edge in a stray triangle a few microns wide."""
    stl = ridge(3.1, 60)
    lines = draw(stl, 0, 90)
    assert verdict(stl, lines, 0, 90).ok
    assert not any((np.abs(l[:, 0] - 3.1) < 0.1).all() for l in lines)


def test_level_bodies_show_no_seam():
    stl = PART["Flush assembly"].load()
    assert verdict(stl, draw(stl, 0, 0), 0, 0).ok


@pytest.mark.parametrize("name", ["Overlapping assembly", "Slanted assembly"])
def test_crossing_bodies_show_where_they_meet(name):
    stl = PART[name].load()
    assert verdict(stl, draw(stl, 30, 20), 30, 20).ok


def test_crossing_line_is_exact_in_perspective():
    """A rod through a plate meets it in a circle of the rod's radius."""
    stl = parts._stl(parts._box(40, 40, 4), parts._rod(8, 30, n=64))
    params = pd.DrawingParams(projection="perspective")
    prep = pd.prepare_mesh(stl, params)
    D = prep.radius / np.sin(np.radians(params.fov_deg / 2)) * 1.05
    v = pd.compute_view(prep, "view", 0, 60, params, SCALE)
    r, u, c = pd.camera_basis(0, 60)
    t = np.radians(np.arange(200, 341, 5))  # the near side, clear of the rod
    p = np.column_stack([8 * np.cos(t), 8 * np.sin(t), np.full(len(t), 2.0)])
    want = np.column_stack([p @ r, p @ u]) * (D / (D - p @ c))[:, None]
    from readiness.reference import sample_lines
    drawn = sample_lines(v.outline + v.detail, 0.02)[0]
    gap = np.min(np.hypot(*(want[:, None] - drawn[None]).transpose(2, 0, 1)), axis=1)
    assert gap.max() < 0.05


def test_doubled_surfaces_draw_like_single_ones(bracket):
    m = trimesh.load(io.BytesIO(bracket[0]), file_type="stl")
    twice = trimesh.util.concatenate([m, m]).export(file_type="stl")
    assert verdict(twice, draw(twice)).ok


def test_both_methods_look_from_the_same_side():
    """An L-shape has no symmetry to hide a mirrored or upside-down view."""
    stl = trimesh.util.concatenate([trimesh.creation.box((30, 20, 6)),
                                    trimesh.creation.box((6, 20, 20)).apply_translation((12, 0, 13)),
                                    trimesh.creation.box((4, 6, 4)).apply_translation((-10, -5, 5))]).export(file_type="stl")
    for _, az, el in pd._standard_angles(pd.DrawingParams()):
        assert not verdict(stl, draw(stl, az, el), az, el).missing


# ── The sheet check ──────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def nut_views():
    stl = PART["Flush assembly"].load()
    p = pd.DrawingParams(view_mode="standard", output_format="pdf")
    prep = pd.prepare_mesh(stl, p)
    return p, [pd.compute_view(prep, n, az, el, p, 0.05) for n, az, el in pd._standard_angles(p)]


def broken(views, scale=0.05, **kw):
    p, v = views
    params = pd.DrawingParams(**{**vars(p), **kw})
    return {r.key for r in sheet_rules.check_pdf(pd._render_sheets_pdf(v, scale, params, params.views_per_sheet)) if not r.ok}


def test_good_sheets_break_no_rule(nut_views):
    assert broken(nut_views) == set()


def test_missing_labels_are_found(nut_views):
    assert "figures" in broken(nut_views, show_figure_label=False)


def test_ink_in_the_margin_is_found(nut_views):
    assert "margins" in broken(nut_views, scale=0.14)


def test_hairlines_are_found(nut_views):
    assert "thin" in broken(nut_views, line_width_outline=0.1)


def test_wrong_view_is_found(nut_views):
    p, v = nut_views
    assert "matching" in broken((p, [v[0], v[1], v[2], v[3], v[1], v[5], v[6]]))


def test_solid_black_is_found(nut_views):
    p, v = nut_views
    import copy
    w = copy.copy(v[1])
    w.detail = [np.array([(-10, y), (10, y)]) for y in np.arange(-5, 5, 0.1)]
    w.detail_widths = np.full(len(w.detail), 0.7)
    assert "crowding" in broken((p, [v[0], w] + v[2:]))


def test_specks_are_found(nut_views):
    p, v = nut_views
    import copy
    w = copy.copy(v[1])
    w.detail = [np.array([(x, y), (x + 0.2, y)]) for x in range(-9, 9, 2) for y in range(-8, 9, 2)]
    w.detail_widths = np.full(len(w.detail), 0.5)
    assert "specks" in broken((p, [v[0], w] + v[2:]))


def test_grey_ink_is_found(monkeypatch, nut_views):
    real = pd.LineCollection
    monkeypatch.setattr(pd, "LineCollection", lambda *a, **k: real(*a, **{**k, "colors": "#777777"}))
    assert "black" in broken(nut_views)


# ── The clarity check ────────────────────────────────────────────────────────

def block_with_pocket(at, size):
    return parts._stl(parts._box(40, 40, 20) - parts._box(*size, at))


def unclear(stl, **kw):
    return clarity.unclear_depths(Reference(stl), pd._standard_angles(pd.DrawingParams(**kw)), SCALE)


@pytest.mark.parametrize("at,size,view", [((0, 0, -9), (16, 16, 6), "bottom"), ((0, 19, 0), (16, 6, 10), "rear"),
                                          ((-19, 0, 0), (6, 16, 10), "left side")])
def test_pocket_facing_away_needs_the_rear_perspective(at, size, view):
    """The pocket is a plain square in one view, and hidden in the other six."""
    stl = block_with_pocket(at, size)
    assert [q[0] for q in unclear(stl, rear_perspective=False)] == [view]
    assert unclear(stl) == []


def test_pocket_facing_the_perspective_view_is_clear():
    assert unclear(block_with_pocket((0, 0, 9), (16, 16, 6)), rear_perspective=False) == []


def test_raised_block_is_clear():
    """Its height shows in the side views."""
    stl = parts._stl(parts._box(40, 40, 20), parts._box(16, 16, 6, (0, 0, -12)))
    assert unclear(stl, rear_perspective=False) == []


def test_deep_narrow_hole_is_not_held_against_the_drawing():
    assert unclear(block_with_pocket((0, 0, -3), (4, 4, 18)), rear_perspective=False) == []


def test_curved_surface_without_shading_is_found():
    stl = parts._stl(parts._rod(12, 30))
    front = [("front", 0.0, 0.0)]
    look = lambda lines: clarity.unshaded_curves(Reference(stl), [lines], front, SCALE)
    assert [q[0] for q in look([])] == ["front"]
    assert look([np.array([(9.0, -12.0), (9.0, 12.0)])]) == []


def test_flat_faces_need_no_shading():
    stl = parts._stl(parts._box(20, 20, 20))
    assert clarity.unshaded_curves(Reference(stl), [[]], [("perspective", 45.0, 30.0)], SCALE) == []


def test_gentle_curve_facing_the_viewer_gets_shading():
    """Seen from above, a bent sheet is a plain rectangle unless the bend is shaded."""
    params = pd.DrawingParams(shading="contour")
    shade = lambda stl: pd.compute_view(pd.prepare_mesh(stl, params), "top", 0, 90, params, SCALE).hatch
    lines = shade(PART["Bent sheet"].load())
    assert lines and all(l[:, 0].min() > 0 for l in lines)     # the left half is flat
    assert len(shade(parts._stl(parts._box(60, 40, 2)))) == 0


# ── Rough scans ──────────────────────────────────────────────────────────────

def load(stl, **kw):
    return pd.prepare_mesh(stl, pd.DrawingParams(**kw))


SCANS = {"Simulated scan", "Scanned block"}


@pytest.mark.parametrize("name", list(PART))
def test_only_scans_are_smoothed(name):
    prep = load(PART[name].load())
    assert prep.smoothed == bool(prep.notes) == (name in SCANS)


def test_smoothing_can_be_turned_off_and_on():
    stl = PART["Scanned block"].load()
    assert not load(stl, smoothing="off").smoothed
    assert load(PART["Bracket"].load(), smoothing="on").smoothed


def test_smoothing_moves_nothing_further_than_a_line_is_wide():
    stl = PART["Scanned block"].load()
    a, b = load(stl, smoothing="off"), load(stl)
    assert np.linalg.norm(a.vertices - b.vertices, axis=1).max() <= pd.SMOOTH_MOVE * a.radius * 1.0001


def test_loose_specks_are_left_out_and_reported():
    prep = load(PART["Simulated scan"].load())
    assert any(n.startswith("12 loose specks") for n in prep.notes)


@pytest.mark.parametrize("relief,warned", [(1.5, False), (0.3, True), (1e-4, False)])
def test_shallow_detail_lost_in_the_roughness_is_reported(relief, warned):
    """Cuts 0.3 deep in a surface with bumps of 0.05: too faint to draw, so say so."""
    notes = load(parts.scanned_block(relief)).notes
    assert any(n.startswith("Check the top:") for n in notes) == warned


# ── The drawings ─────────────────────────────────────────────────────────────

BASE = json.loads(run.BASELINE.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", list(PART))
def test_drawing_is_no_worse_than_before(name):
    result = run.check_part(PART[name])
    assert name in BASE, "new part: run  python -m readiness.run --update-baseline"
    assert run.worse_than(result, BASE[name]) == []
