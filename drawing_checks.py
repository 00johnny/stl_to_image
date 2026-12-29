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

import io
import re
import threading

import pypdfium2 as pdfium

from readiness import sheet_rules

try:
    from readiness import clarity
    from readiness.reference import Reference, check_view
except ImportError:         # no ready-made embreex package for this computer
    clarity = None

PICTURE_DPI = 150
_PDF = threading.Lock()     # pdfium can only be used by one thread at a time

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


class Drawing:
    """A set of finished sheets and everything needed to check them."""

    def __init__(self, stl_bytes, params, prep, sheets):
        self.stl, self.params, self.sheets = stl_bytes, params, sheets
        self.rough, self.single = prep.smoothed, params.view_mode != "standard"
        self.edge_deg = float(params.crease_angle_deg)
        self._reference, self._lock = None, threading.Lock()
        with _PDF:
            doc = pdfium.PdfDocument(sheets.pdf)
            self.pictures = []
            for page in doc:
                buf = io.BytesIO()
                page.render(scale=PICTURE_DPI / 72.0).to_pil().convert("L").save(buf, "PNG")
                self.pictures.append(buf.getvalue())
            doc.close()

    def steps(self):
        """What to pass to check(), quickest and most telling first."""
        if clarity is None:
            return ["sheets", "unavailable"]
        figures = [] if self.rough else [f"figure-{i + 1}" for i in range(len(self.sheets.views))]
        # Whether the views explain every surface is what design examiners object to. A utility
        # drawing has to show what the claims name, which only a person can judge.
        clear = ["clarity"] if self.params.patent_type == "design" else []
        return ["sheets", *figures, *clear] + (["rough"] if self.rough else [])

    def check(self, step):
        """Results of one step. Those of the figure steps share their keys: the worst one counts."""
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
        with _PDF:
            rules = sheet_rules.check_pdf(self.sheets.pdf, single=self.single, names=[a[0] for a in self.sheets.angles])
        return [_result(r.key, SHEET_TITLES[r.key], "pass" if r.ok else "fail",
                        "" if r.ok else re.sub(r"^(.)", lambda m: m[1].upper(), r.detail)) for r in rules]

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
