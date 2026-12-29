"""
part_numbers.py — Finds the spot on the part behind a click on a sheet, a free place for
its number, and mistakes in numbers already placed.

The rules are those of 37 CFR 1.84: numbers at least 3.2 mm high that do not cross or mingle
with the lines of the drawing (p), and lead lines that do not cross each other (q).
All lengths here are inches from the bottom left of the sheet unless a name says otherwise.
"""

from __future__ import annotations

import math

import numpy as np
from scipy import ndimage

from patent_drawing import (LEAD_GAP, MARGIN_B, MARGIN_L, MARGIN_R, MARGIN_T, NUMBER_SPACE, SHEET_H, SHEET_W,
                            _ink_box, _sheet_cell, camera_basis, lead_line, stand_up)

NEAR_MISS = 1.5 / 25.4      # a click this far beside the part still counts as on its edge
CLEAR = 1.0 / 25.4          # white space wanted around a number
HIDDEN = 0.01               # of the part's radius: a spot deeper than this under the surface is out of sight


def _depths(prep, right, up, back):
    """A function giving the height of the nearest surface at points of the view, or -inf."""
    x, y, z = (prep.vertices @ q for q in (right, up, back))
    X, Y, Z = (q[prep.faces] for q in (x, y, z))
    lo, hi = np.stack([X.min(axis=1), Y.min(axis=1)]), np.stack([X.max(axis=1), Y.max(axis=1)])

    def at(px, py):
        k = np.flatnonzero((lo[0] <= px) & (hi[0] >= px) & (lo[1] <= py) & (hi[1] >= py))
        ax, ay = X[k, 0], Y[k, 0]
        bx, by, cx, cy = X[k, 1] - ax, Y[k, 1] - ay, X[k, 2] - ax, Y[k, 2] - ay
        det = bx * cy - cx * by
        flat = np.abs(det) > 1e-12 * prep.radius ** 2       # edge-on triangles have no inside
        k, ax, ay, bx, by, cx, cy, det = (q[flat] for q in (k, ax, ay, bx, by, cx, cy, det))
        s, t = ((px - ax) * cy - cx * (py - ay)) / det, (bx * (py - ay) - (px - ax) * by) / det
        k, s, t = (q[(s >= -1e-6) & (t >= -1e-6) & (s + t <= 1 + 1e-6)] for q in (k, s, t))
        return float((Z[k, 0] + s * (Z[k, 1] - Z[k, 0]) + t * (Z[k, 2] - Z[k, 0])).max()) if len(k) else -math.inf
    return at


def _around(reach):
    yield 0.0, 0.0
    for r in (reach / 3, 2 * reach / 3, reach):
        for a in np.arange(0, 2 * math.pi, math.pi / 8):
            yield r * math.cos(a), r * math.sin(a)


def find_spot(sheets, prep, params, sheet, x, y):
    """The view under a click and the spot on the part, along the axes of the file."""
    there = [i for i in range(len(sheets.views)) if i // sheets.per_sheet == sheet]
    if not there:
        raise ValueError("There is no such sheet.")
    i = min(there, key=lambda i: abs(_sheet_cell(i, sheets.per_sheet)[1] - y))
    view, (cx, cy) = sheets.views[i], _sheet_cell(i, sheets.per_sheet)
    right, up, back = camera_basis(view.azimuth, view.elevation)
    depth = _depths(prep, right, up, back)
    for dx, dy in _around(NEAR_MISS):
        px, py = (x + dx - cx) / sheets.scale + view.centre[0], (y + dy - cy) / sheets.scale + view.centre[1]
        z = depth(px, py)
        if z > -math.inf:
            return i, stand_up(params).T @ (px * right + py * up + z * back)
    raise ValueError("Click on the part itself, where the line should end.")


def _overlap(a, b, gap=0.0):
    return (a[0] < b[0] + b[2] + gap and b[0] < a[0] + a[2] + gap and a[1] < b[1] + b[3] + gap and b[1] < a[1] + a[3] + gap)


def _cross(p, q, r, s):
    side = lambda a, b, c: (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    return side(p, q, r) * side(p, q, s) < 0 and side(r, s, p) * side(r, s, q) < 0


def _through(lead, box, gap=0.0):
    """Whether a line passes through a box."""
    if lead is None:
        return False
    x0, y0, x1, y1 = box[0] - gap, box[1] - gap, box[0] + box[2] + gap, box[1] + box[3] + gap
    t0, t1, d = 0.0, 1.0, np.subtract(lead[1], lead[0])
    for k, lo, hi in ((0, x0, x1), (1, y0, y1)):
        if abs(d[k]) < 1e-12:
            if not lo <= lead[0][k] <= hi:
                return False
            continue
        a, b = sorted(((lo - lead[0][k]) / d[k], (hi - lead[0][k]) / d[k]))
        t0, t1 = max(t0, a), min(t1, b)
    return t0 <= t1


def _lead(n):
    x, y, w, h = n["box"]
    return lead_line(n["tip"], np.array([x + w / 2, y + h / 2]), w, h)


def _inside_margins(box):
    return (box[0] >= MARGIN_L and box[0] + box[2] <= SHEET_W - MARGIN_R and box[1] >= MARGIN_B
            and box[1] + box[3] <= SHEET_H - MARGIN_T)


def _ink_in(ink, box, gap):
    """Whether a sheet, as a picture that is True where there is ink, has any in a box."""
    k = ink.shape[0] / SHEET_H
    r0, r1 = (SHEET_H - box[1] - box[3] - gap) * k, (SHEET_H - box[1] + gap) * k
    c0, c1 = (box[0] - gap) * k, (box[0] + box[2] + gap) * k
    return bool(ink[max(int(r0), 0):max(int(math.ceil(r1)), 0), max(int(c0), 0):max(int(math.ceil(c1)), 0)].any())


def place_number(sheets, params, ink, i, spot, text):
    """A good offset in mm for a new number: close by, on white paper, clear of the others."""
    view, cell = sheets.views[i], np.array(_sheet_cell(i, sheets.per_sheet))
    right, up, _ = camera_basis(view.azimuth, view.elevation)
    p = stand_up(params) @ spot
    tip = cell + (np.array([p @ right, p @ up]) - np.array(view.centre)) * sheets.scale
    w, h = _ink_box(text)[2:]
    taken = [n for n in sheets.numbers(params) if n["sheet"] == i // sheets.per_sheet]
    leads = [_lead(n) for n in taken]
    whole = ndimage.binary_fill_holes(ink)
    half = (SHEET_H - MARGIN_T - MARGIN_B - NUMBER_SPACE) / sheets.per_sheet / 2.0
    away = tip - cell
    best, choice = math.inf, None
    for angle in np.radians(np.arange(7.5, 360, 15)):
        way = np.array([math.cos(angle), math.sin(angle)])
        # Leading away from the middle of the figure keeps the lines from crossing.
        lean = 0.35 * (1 - float(way @ away) / max(float(np.hypot(*away)), 0.05))
        for far in np.arange(0.35, 6.0, 0.12):
            if far + lean >= best:
                break
            middle = tip + far * way
            if middle[1] - h < cell[1] - view.size[1] * sheets.scale / 2.0:
                continue                    # level with "FIG. 1", it would look like part of the label
            box = (middle[0] - w / 2, middle[1] - h / 2, w, h)
            if not _inside_margins(box) or abs(middle[1] - cell[1]) > half or _ink_in(whole, box, 1.5 * CLEAR):
                continue
            lead = lead_line(tip, middle, w, h)
            if any(_overlap(box, n["box"], 2 * CLEAR) or _through(lead, n["box"], CLEAR) or _through(l, box, CLEAR)
                   or (l is not None and _cross(*lead, *l)) for n, l in zip(taken, leads)):
                continue
            best, choice = far + lean, far * way
            break
    if choice is None:
        choice = np.array([0.5, 0.5])       # no free place: the check will say so, and it can be dragged
    return choice * 25.4


def find_mistakes(sheets, prep, params, inks):
    """{"clash": [...], "crossing": [...], "hidden": [...]}: numbers that touch something, whose lead
    lines cross, or that point at a spot out of sight. Entries are those of SheetSet.numbers()."""
    placed = sheets.numbers(params)
    leads = [_lead(n) for n in placed]
    out = dict(clash=[], crossing=[], hidden=[])
    for a, n in enumerate(placed):
        others = [b for b, m in enumerate(placed) if b != a and m["sheet"] == n["sheet"]]
        if (_ink_in(inks[n["sheet"]], n["box"], LEAD_GAP / 4) or not _inside_margins(n["box"])
                or any(_overlap(n["box"], placed[b]["box"]) or _through(leads[b], n["box"]) for b in others)):
            out["clash"].append(n)
        if leads[a] is not None and any(leads[b] is not None and _cross(*leads[a], *leads[b]) for b in others):
            out["crossing"].append(n)
    turn = stand_up(params)
    for i in sorted({n["view"] for n in placed}):
        view = sheets.views[i]
        right, up, back = camera_basis(view.azimuth, view.elevation)
        depth = _depths(prep, right, up, back)
        for n in (n for n in placed if n["view"] == i):
            p = turn @ np.asarray(params.part_numbers[n["index"]].at, dtype=float)
            if depth(p @ right, p @ up) > p @ back + HIDDEN * prep.radius:
                out["hidden"].append(n)
    return out
