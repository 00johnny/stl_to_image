"""
drawing_checks.py — Checks one finished drawing and says what it found in plain words.

The checking itself is done by the readiness package, which shares no code with
patent_drawing.py: the PDF is read back and measured, and rays are cast at the STL
to work out which lines each figure should hold. This module picks the checks that
apply, runs them in steps (so a page can show progress) and words the results.

Every result is a dict:
  key, title  what was checked
  status      "pass", "look" (worth a look, may be fine), "fail" or "skip" (could not be judged)
  detail      what was found, in a sentence; empty when it passed
  marks       places on the sheets: [sheet from 0, share from the left, share from the top]
"""

from __future__ import annotations

import copy
import io
import pickle
import re
import threading

import numpy as np
import pypdfium2 as pdfium
from PIL import Image

import part_numbers
from patent_drawing import SHEET_H, SHEET_W
from readiness import sheet_rules

try:
    from readiness import clarity
    from readiness.reference import Reference, check_view
except ImportError:         # no ready-made embreex package for this computer
    clarity = None

PICTURE_DPI = 150

SHEET_TITLES = {
    "size": "US letter sheets", "margins": "Margins are wide enough", "sheet_numbers": "Sheets are numbered",
    "figures": "Every figure is there and in order", "text_height": "Lettering is large enough",
    "black": "Pure black on white", "thin": "No line too thin to reproduce",
    "crowding": "Lines stay separate when reduced", "specks": "No loose specks",
    "separate": "Figures are clearly apart", "matching": "Figures agree with each other",
    "fonts": "Fonts are embedded",
}


def _figure_list(names):
    names = sorted(set(names))
    if not names:
        return ""
    if len(names) == 1:
        return f"FIG. {names[0]}"
    return "FIGS. " + ", ".join(map(str, names[:-1])) + f" and {names[-1]}"


def _result(key, title, status, detail="", marks=()):
    return dict(key=key, title=title, status=status, detail=detail, marks=[list(m) for m in marks])


def _pictures(pdf):
    with sheet_rules.PDFIUM:
        doc = pdfium.PdfDocument(pdf)
        out = [page.render(scale=PICTURE_DPI / 72.0).to_pil().convert("L") for page in doc]
        doc.close()
    return out


class Drawing:
    """A set of finished sheets and everything needed to check them."""

    def __init__(self, stl_bytes, params, prep, sheets):
        self.stl, self.params, self.prep, self.sheets = stl_bytes, params, prep, sheets
        self._known = {}            # results that part numbers cannot change
        self.rough, self.single = prep.smoothed, params.view_mode != "standard"
        self.edge_deg = float(params.crease_angle_deg)
        self._reference, self._lock = None, threading.Lock()
        plain = _pictures(sheets.plain_pdf)
        self.inks = [np.asarray(q) < 160 for q in plain]        # the sheets without part numbers
        self._show(plain if sheets.pdf is sheets.plain_pdf else _pictures(sheets.pdf))

    def packed(self):
        """This drawing as bytes, for another process: without the file and what is worked out from it."""
        bare = copy.copy(self)
        bare.stl = bare.prep = bare.pictures = bare._reference = bare._lock = None
        return pickle.dumps(bare, pickle.HIGHEST_PROTOCOL)

    @staticmethod
    def unpacked(data, stl_bytes, prepare):
        """The reverse. Only for bytes from packed(). prepare(stl_bytes, params) gives the mesh."""
        drawing = pickle.loads(data)
        drawing.stl, drawing.prep, drawing._lock = stl_bytes, prepare(stl_bytes, drawing.params), threading.Lock()
        return drawing

    def _show(self, pictures):
        self.pictures = []
        for picture in pictures:
            buf = io.BytesIO()
            picture.save(buf, "PNG")
            self.pictures.append(buf.getvalue())

    def numbered(self, params):
        """The same drawing with the part numbers in `params`."""
        out = copy.copy(self)
        out.params = params
        out.sheets = self.sheets.numbered(params)
        out._show(_pictures(out.sheets.pdf))
        return out

    def numbers(self):
        """Where each part number is, as shares of the sheet from the left and from the top."""
        w, h = SHEET_W, SHEET_H
        return [dict(index=n["index"], sheet=n["sheet"], tip=[n["tip"][0] / w, 1 - n["tip"][1] / h],
                     box=[n["box"][0] / w, 1 - (n["box"][1] + n["box"][3]) / h, n["box"][2] / w, n["box"][3] / h])
                for n in self.sheets.numbers(self.params)]

    def new_number(self, sheet, x, y, text):
        """The spot behind a click, given as shares of the sheet, and a free place for the number."""
        i, spot = part_numbers.find_spot(self.sheets, self.prep, self.params, sheet, x * SHEET_W, (1 - y) * SHEET_H)
        offset = part_numbers.place_number(self.sheets, self.params, self.inks[sheet], i, spot, text)
        name = self.sheets.views[i].name
        return dict(figure="perspective" if name == "view" else name, at=spot.tolist(), offset=offset.tolist())

    def steps(self):
        """What to pass to check(), quickest and most telling first."""
        numbers = ["numbers"] if self.sheets.numbers(self.params) else []
        if clarity is None:
            return [*numbers, "sheets", "unavailable"]
        figures = [] if self.rough else [f"figure-{i + 1}" for i in range(len(self.sheets.views))]
        # Whether the views explain every surface is what design examiners object to. A utility
        # drawing has to show what the claims name, which only a person can judge.
        clear = ["clarity"] if self.params.patent_type == "design" else []
        return [*numbers, "sheets", *figures, *clear] + (["rough"] if self.rough else [])

    def check(self, step):
        """Results of one step. Those of the figure steps share their keys: the worst one counts."""
        if step == "numbers":
            return self._numbers()
        if step not in self._known:
            self._known[step] = self._run(step)
        return copy.deepcopy(self._known[step])

    def _run(self, step):
        if step == "sheets":
            return self._sheet_rules()
        if step == "clarity":
            return self._clarity()
        if step.startswith("figure-"):
            return self._lines(int(step[7:]) - 1)
        why = ("This file's surface is rough, so there is no exact shape to compare the lines with. Look the figures over yourself."
               if step == "rough" else "This check has no ready-made package for this computer, so it was not run.")
        return [_result("missing", "Every visible edge is drawn", "skip", why),
                _result("false", "No line that should not be there", "skip", why)]

    @property
    def reference(self):
        with self._lock:
            if self._reference is None:
                self._reference = Reference(self.stl, up_axis=self.params.up_axis, rotation_deg=self.params.model_rotation_deg)
            return self._reference

    def _sheet_rules(self):
        rules = sheet_rules.check_pdf(self.sheets.plain_pdf, single=self.single, names=[a[0] for a in self.sheets.angles])
        return [_result(r.key, SHEET_TITLES[r.key], "pass" if r.ok else "fail",
                        "" if r.ok else re.sub(r"^(.)", lambda m: m[1].upper(), r.detail)) for r in rules]

    def _numbers(self):
        found = part_numbers.find_mistakes(self.sheets, self.prep, self.params, self.inks)
        middle = lambda n: [n["sheet"], (n["box"][0] + n["box"][2] / 2) / SHEET_W, 1 - (n["box"][1] + n["box"][3] / 2) / SHEET_H]
        tip = lambda n: [n["sheet"], n["tip"][0] / SHEET_W, 1 - n["tip"][1] / SHEET_H]
        out = []
        for key, title, advice, mark in (
                ("clash", "Part numbers stand on clear paper", "touching a line, another number or the margin. Drag it to white space.", middle),
                ("crossing", "Lead lines don't cross each other", "with crossing lead lines. Drag one of them.", middle),
                ("hidden", "Part numbers point at something in sight", "pointing at a spot that this view hides. Remove it, or place it again.", tip)):
            bad = found[key]
            where = sorted({f"{n['text']}" + ("" if self.single else f" in FIG. {n['view'] + 1}") for n in bad})
            out.append(_result(key, title, "fail" if bad else "pass", f"{', '.join(where)}: {advice}" if bad else "", map(mark, bad)))
        small = sheet_rules.small_numbers(self.sheets.pdf, [n["text"] for n in self.sheets.numbers(self.params)])
        out.append(_result("number_height", "Part numbers are large enough", "fail" if small else "pass", small))
        return out

    def _lines(self, i):
        view, (name, az, el) = self.sheets.views[i], self.sheets.angles[i]
        found = check_view(self.reference, name, az, el, view.outline + view.detail, self.sheets.scale, self.edge_deg)
        out, where = [], "" if self.single else f" in FIG. {i + 1}"
        for key, title, spots, word in (("missing", "Every visible edge is drawn", found.missing, "missing"),
                                        ("false", "No line that should not be there", found.false, "not on the part")):
            longest = max((s[0] for s in spots), default=0)
            places = "1 place" if len(spots) == 1 else f"{len(spots)} places"
            out.append(_result(key, title, "fail" if spots else "pass",
                               f"Line {word} at {places}{where}, up to {longest:.0f} mm long." if spots else "",
                               [self.sheets.on_sheet(i, x, y) for _, x, y in spots]))
        return out

    def _clarity(self):
        s, number = self.sheets, {a[0]: i for i, a in enumerate(self.sheets.angles)}
        mark = lambda spots: [s.on_sheet(number[n], x, y) for n, _, x, y in spots]
        figures = lambda spots: "this view" if self.single else _figure_list(number[q[0]] + 1 for q in spots)
        out = []
        if not self.single:
            deep = clarity.unclear_depths(self.reference, s.angles, s.scale, self.edge_deg)
            out.append(_result("depth", "The depth of every surface is shown", "look" if deep else "pass",
                               f"No figure shows how deep some surfaces in {figures(deep)} lie. Try another angle for the "
                               "perspective views." if deep else "", mark(deep)))
        if self.params.shading in ("contour", "none"):
            bare = clarity.unshaded_curves(self.reference, [v.hatch for v in s.views], s.angles, s.scale, self.edge_deg)
            detail = ""
            if bare:
                detail = (f"{'A curved surface has' if len(bare) == 1 else 'Some curved surfaces have'} no shading lines in "
                          f"{figures(bare)}. For a design patent this can make the shape unclear.")
                if self.params.shading == "none":
                    detail += " Turn shading lines on."
            out.append(_result("shading", "Curved surfaces carry shading lines", "look" if bare else "pass", detail, mark(bare)))
        return out
