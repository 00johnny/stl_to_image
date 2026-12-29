"""
sheet_rules.py — Checks a finished PDF against the patent office's drawing rules.

The PDF is measured as filed: rendered to pixels and read back, without asking
patent_drawing.py what it meant to draw. Rule letters refer to 37 CFR 1.84.
The rules give no figure for the thinnest line, for how close lines may be or for
stray marks;
those checks, and the one for specks, use limits of our own (see README).
"""

from __future__ import annotations

import functools
import io
import re
import threading
from dataclasses import dataclass

import numpy as np
import pypdfium2 as pdfium
from pypdf import PdfReader
from scipy import ndimage

MM = 25.4
DPI = 300
SIZES = {"letter": (215.9, 279.4), "A4": (210.0, 297.0)}
# (g) states 1.0 cm (3/8 inch) for the bottom, 1.5 cm (5/8 inch) for the right and
# 2.5 cm (1 inch) for the top and left. The smaller of each pair is accepted.
MARGINS = {"top": 25.0, "left": 25.0, "right": 15.0, "bottom": 9.525}
TEXT_MM = 3.2               # (p)(3): 0.32 cm
THIN_PT = 0.24              # one pixel at 300 dpi
BLOB_PT = 3.0               # black wider than two outlines side by side: several lines run together
BLOB_MM2 = 0.5
SPECK_MM = 1.0              # a loose mark smaller than this is a speck, not a line
SPECKS = 40                 # this many in one view look like dirt

RULES = [
    ("size", "Sheet size", "(f)"),
    ("margins", "Margins", "(g)"),
    ("sheet_numbers", "Sheets numbered (1/4, 2/4 ...)", "(t)"),
    ("figures", "All views present, numbered in order", "(h)(u)"),
    ("text_height", "Lettering at least 3.2 mm high", "(p)(3)"),
    ("black", "Pure black on white", "(a)(l)"),
    ("thin", "No line too thin to reproduce", "(l)"),
    ("crowding", "Lines stay separate at two-thirds size", "(k)(m)"),
    ("specks", "No clutter of loose specks", "(l)"),
    ("separate", "Views clearly apart", "(h)(i)"),
    ("matching", "Views match each other", "1.152"),
    ("fonts", "Fonts embedded, no stray text", "filing"),
]


PDFIUM = threading.RLock()     # pdfium can only be used by one thread at a time


def _alone(f):
    @functools.wraps(f)
    def inner(*a, **kw):
        with PDFIUM:
            return f(*a, **kw)
    return inner


@dataclass
class Rule:
    key: str
    ok: bool
    detail: str


@_alone
def _render(page, dpi):
    """Pure black/white rendering: True where there is ink."""
    img = page.render(scale=dpi / 72.0, no_smoothtext=True, no_smoothpath=True, no_smoothimage=True)
    a = img.to_numpy()[:, :, :3]
    return a.min(axis=2) < 128, bool(((a > 8) & (a < 247)).any() or (np.ptp(a.astype(int), axis=2) > 8).any())


@_alone
def _words(page):
    """Runs of text on the page with their boxes in mm from the top left."""
    tp = page.get_textpage()
    h = page.get_height()
    out, cur = [], []
    for i in range(tp.count_chars()):
        ch = tp.get_text_range(i, 1)
        if ch in "\r\n" or not ch:
            if cur:
                out.append(cur)
            cur = []
        else:
            cur.append((ch, tp.get_charbox(i)))
    if cur:
        out.append(cur)
    words = []
    for run in out:
        boxes = np.array([b for c, b in run if c.strip()])
        if len(boxes) == 0:
            continue
        k = MM / 72.0
        digits = [b[3] - b[1] for c, b in run if c.isdigit()]
        words.append(dict(text="".join(c for c, _ in run).strip(), x0=boxes[:, 0].min() * k, x1=boxes[:, 2].max() * k,
                          y0=(h - boxes[:, 3].max()) * k, y1=(h - boxes[:, 1].min()) * k,
                          digit=min(digits) * k if digits else None))
    return words


@_alone
def _stroke_widths(page):
    """Widths in points of every line drawn on the page."""
    import ctypes
    raw, widths = pdfium.raw, []
    for obj in page.get_objects(max_depth=4):
        if obj.type != raw.FPDF_PAGEOBJ_PATH:
            continue
        fill, stroke = ctypes.c_int(), ctypes.c_int()
        raw.FPDFPath_GetDrawMode(obj, fill, stroke)
        if stroke.value:
            w = ctypes.c_float()
            raw.FPDFPageObj_GetStrokeWidth(obj, w)
            widths.append(w.value)
    return widths


def _bbox(mask):
    r, c = np.flatnonzero(mask.any(axis=1)), np.flatnonzero(mask.any(axis=0))
    return (c[0], r[0], c[-1] + 1, r[-1] + 1) if len(r) else None


def check_pdf(data: bytes, single=False, names=None) -> list[Rule]:
    """`single`: the file holds one view, not the standard set, so the rules about sets are left out.
    Its label may be missing: a lone view is not numbered, 1.84(u)(1).
    `names`: the views in order, if the set is another one than the standard 7 or 8."""
    with PDFIUM:
        pages = list(pdfium.PdfDocument(data))
    px = DPI / MM
    out, views = [], []
    sizes, margin_bad, sheet_bad, gaps, stray = [], [], [], [], []
    grey, blobs, heights, widths, labels = False, 0.0, [], [], []

    for i, page in enumerate(pages):
        n = i + 1
        with PDFIUM:
            w, h = page.get_width() / 72 * MM, page.get_height() / 72 * MM
        sizes.append(next((k for k, s in SIZES.items() if abs(w - s[0]) < 1 and abs(h - s[1]) < 1), f"{w:.0f}x{h:.0f} mm"))
        ink, g = _render(page, DPI)
        grey |= g
        words = _words(page)
        # Title, inventor and docket number belong in the top margin: (c).
        header = [t for t in words if t["y1"] < MARGINS["top"]]
        words = [t for t in words if t not in header]
        for t in header:
            if t["x0"] < MARGINS["left"] or w - t["x1"] < MARGINS["right"] or t["y0"] < 5.0:
                margin_bad.append(f"sheet {n}: the text at the top is too long")
            ink[max(int(t["y0"] * px) - 3, 0):int(t["y1"] * px) + 4, max(int(t["x0"] * px) - 3, 0):int(t["x1"] * px) + 4] = False
        box = _bbox(ink)
        if box:
            got = dict(left=box[0] / px, top=box[1] / px, right=w - box[2] / px, bottom=h - box[3] / px)
            margin_bad += [f"sheet {n} {k} {got[k]:.1f} mm" for k in MARGINS if got[k] < MARGINS[k] - 0.1]

        figs = [t for t in words if re.fullmatch(r"FIG\. ?\d+[A-Z]?", t["text"])]
        nums = [t for t in words if re.fullmatch(r"\d+ ?/ ?\d+", t["text"])]
        stray += [t["text"] for t in words if t not in figs and t not in nums]
        labels += [int(re.search(r"\d+", t["text"]).group()) for t in figs]
        heights += [t["digit"] for t in figs + nums]
        want = f"{n}/{len(pages)}"
        good = [t for t in nums if t["text"].replace(" ", "") == want and t["y0"] >= MARGINS["top"] - 0.1
                and t["y0"] < 45 and t["x0"] > w * 0.35]
        if not good:
            sheet_bad.append(want)
        widths += _stroke_widths(page)

        # Merged lines, at the size a two-thirds reduction would be scanned.
        small, _ = _render(page, DPI * 2 / 3)
        for t in words:
            q = DPI * 2 / 3 / MM
            small[int(t["y0"] * q) - 1:int(t["y1"] * q) + 2, int(t["x0"] * q) - 1:int(t["x1"] * q) + 2] = False
        d = int(np.ceil(BLOB_PT / 72 * DPI * 2 / 3)) + 1
        yy, xx = np.mgrid[:d, :d] - (d - 1) / 2.0
        solid = ndimage.binary_opening(small, structure=yy ** 2 + xx ** 2 <= (d / 2.0) ** 2)
        lab, count = ndimage.label(solid)
        if count:
            area = np.bincount(lab.ravel())[1:] / (DPI * 2 / 3 / MM) ** 2
            blobs += float(area[area >= BLOB_MM2].sum())

        # Cut the page into views: each one ends at its label.
        art = ink.copy()
        for t in words:
            art[int(t["y0"] * px) - 2:int(t["y1"] * px) + 3, int(t["x0"] * px) - 2:int(t["x1"] * px) + 3] = False
        start = 0
        for t in sorted(figs, key=lambda t: t["y0"]):
            stop = int(t["y1"] * px) + 3
            box = _bbox(art[start:stop])
            if box:
                x0, y0, x1, y1 = box
                gap_label = t["y0"] - (y1 + start) / px
                gap_above = (y0 + start) / px - (start / px if start else -99)
                if gap_label < 1.0 or gap_above < 3.0:
                    gaps.append(t["text"])
                views.append((int(re.search(r"\d+", t["text"]).group()), art[start:stop][y0:y1, x0:x1]))
            start = stop
        if single and not figs and _bbox(art):
            x0, y0, x1, y1 = _bbox(art)
            views.append((1, art[y0:y1, x0:x1]))

    r = lambda key, ok, detail="": out.append(Rule(key, bool(ok), detail))
    r("size", len(set(sizes)) == 1 and sizes[0] in SIZES, ", ".join(sorted(set(sizes))))
    r("margins", not margin_bad, "; ".join(margin_bad))
    r("sheet_numbers", not sheet_bad, "no sheet number on " + ", ".join(sheet_bad) if sheet_bad else "")
    if not single:
        r("figures", labels in ([list(range(1, len(names) + 1))] if names else [list(range(1, 8)), list(range(1, 9))]), f"found {labels}")
    dirty = [(n, k) for n, k in ((n, _specks(a, px)) for n, a in views) if k > SPECKS]
    r("specks", not dirty, ", ".join(f"FIG. {n}: {k} specks" for n, k in dirty))
    low = min(heights) if heights else 0.0
    r("text_height", low >= TEXT_MM, f"numbers are {low:.1f} mm high")
    r("black", not grey, "grey or coloured ink" if grey else "")
    thin = min(widths) if widths else 0.0
    r("thin", thin >= THIN_PT - 1e-3, f"thinnest line {thin:.2f} pt")
    r("crowding", blobs == 0, f"{blobs:.1f} mm² runs together" if blobs else "")
    r("separate", not gaps, "too close: " + ", ".join(gaps) if gaps else "")
    if not single:
        bad = _mismatches(dict(views), px, names)
        r("matching", not bad, "; ".join(bad))
    loose = _loose_fonts(data)
    r("fonts", not loose and not stray, "; ".join([f"font not embedded: {f}" for f in loose] + [f"text: {s}" for s in stray]))
    return out


def small_numbers(data: bytes, numbers) -> str:
    """Reads the part numbers back from the finished sheets. Says what is wrong, if anything:
    each has to be there, as text, with digits of at least 3.2 mm (p)(3)."""
    with PDFIUM:
        words = [t for page in pdfium.PdfDocument(data) for t in _words(page)]
    left = list(numbers)
    low = []
    for t in words:
        # What stands on the same level, such as two numbers or a number and a label, is read as one text.
        for one in re.sub(r"FIG\. ?\d+[A-Z]?|\d+ ?/ ?\d+", " ", t["text"]).split():
            if one in left:
                left.remove(one)
                low.append(t["digit"])
    if left:
        return "Not found on the sheets: " + ", ".join(left)
    return "" if min(low, default=TEXT_MM) >= TEXT_MM else f"Digits are {min(low):.1f} mm high, and 3.2 mm is the least allowed."


def _specks(ink, px):
    lab, _ = ndimage.label(ink, structure=np.ones((3, 3)))
    return sum(1 for s in ndimage.find_objects(lab) if max(q.stop - q.start for q in s) < SPECK_MM * px)


def _mismatches(v, px, names=None, tol_mm=0.6):
    """Compare sizes and outlines between the views (order of the standard set:
    1 perspective, 2 front, 3 rear, 4 left, 5 right, 6 top, 7 bottom, and 8 rear perspective if there is one)."""
    known = {"front": 2, "rear": 3, "left side": 4, "right side": 5, "top": 6, "bottom": 7}
    if sorted(v) not in ([list(range(1, len(names) + 1))] if names else [list(range(1, 8)), list(range(1, 9))]):
        return ["views could not be told apart"]
    if names:
        v = {known[n]: v[i] for i, n in enumerate(names, 1) if n in known}
    size = {k: (a.shape[1] / px, a.shape[0] / px) for k, a in v.items()}
    names = {2: "front", 3: "rear", 4: "left", 5: "right", 6: "top", 7: "bottom"}
    out = []
    for a, i, b, j in ((2, 0, 3, 0), (2, 0, 6, 0), (2, 0, 7, 0), (2, 1, 3, 1), (2, 1, 4, 1), (2, 1, 5, 1),
                       (4, 0, 5, 0), (4, 0, 6, 1), (4, 0, 7, 1), (5, 0, 6, 1)):
        if a in size and b in size and abs(size[a][i] - size[b][j]) > tol_mm:
            out.append(f"{names[a]} {'wh'[i]} {size[a][i]:.1f} mm, {names[b]} {'wh'[j]} {size[b][j]:.1f} mm")
    for a, b, flip in ((2, 3, 1), (4, 5, 1), (6, 7, 0)):
        if a not in v or b not in v:
            continue
        A = ndimage.binary_fill_holes(v[a])
        B = np.flip(ndimage.binary_fill_holes(v[b]), axis=flip)
        h, w = max(A.shape[0], B.shape[0]), max(A.shape[1], B.shape[1])
        A, B = (np.pad(q, ((1, h - q.shape[0] + 1), (1, w - q.shape[1] + 1))) for q in (A, B))
        k = int(np.ceil(tol_mm * px))
        far = (A & (ndimage.distance_transform_edt(~B) > k)) | (B & (ndimage.distance_transform_edt(~A) > k))
        if far.sum() / px ** 2 > 1.0:
            out.append(f"{names[a]} and {names[b]} outlines differ")
    return out


def _loose_fonts(data):
    bad = set()
    for page in PdfReader(io.BytesIO(data)).pages:
        fonts = (page.get("/Resources") or {}).get("/Font") or {}
        for f in fonts.values():
            f = f.get_object()
            for d in [f] + [x.get_object() for x in f.get("/DescendantFonts", [])]:
                desc = d.get("/FontDescriptor")
                if f.get("/Subtype") != "/Type3" and "/DescendantFonts" not in d and not (
                        desc and any(k in desc.get_object() for k in ("/FontFile", "/FontFile2", "/FontFile3"))):
                    bad.add(str(f.get("/BaseFont")))
    return sorted(bad)
