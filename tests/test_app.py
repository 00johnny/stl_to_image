"""The web app: drawing, showing and checking sheets the way the page does it."""

import io
import json

import numpy as np
import pytest
from pypdf import PdfReader

import app
import drawing_checks
import patent_drawing as pd
from readiness import parts, sheet_rules

BRACKET = next(p for p in parts.MADE if p.name == "Bracket").load()


@pytest.fixture
def client():
    return app.app.test_client()


def new(client, stl=BRACKET, name="part.stl", **params):
    form = {"stl_file": (io.BytesIO(stl), name), "params": json.dumps({"view_mode": "standard", "shading": "contour", **params})}
    return client.post("/api/drawings", data=form)


def run_checks(client, drawing):
    return [r for s in drawing["steps"] for r in client.get(f"/api/drawings/{drawing['id']}/checks/{s}").get_json()]


def test_turned_and_titled_part_passes(client):
    """The check has to stand the part up the same way as the drawing did."""
    d = new(client, up_axis="y", model_rotation_deg=90, sheet_title="Shelf $bracket$", sheet_id="Docket 12").get_json()
    assert len(d["sheets"]) == 4 and len(d["descriptions"]) == 8
    assert client.get(d["sheets"][3]).mimetype == "image/png"
    text = PdfReader(io.BytesIO(client.get(f"/api/drawings/{d['id']}/sheets.pdf").data)).pages[2].extract_text()
    assert "Shelf $bracket$" in text and "Docket 12" in text and "3/4" in text
    found = run_checks(client, d)
    assert {r["key"] for r in found} >= {"missing", "false", "depth", "shading", "margins"}
    assert not [r for r in found if r["status"] in ("fail", "skip")]


def test_single_view_is_one_sheet_without_a_number(client):
    d = new(client, view_mode="single", show_figure_label=False).get_json()
    assert len(d["sheets"]) == 1 and d["descriptions"] == []
    found = run_checks(client, d)
    assert not [r for r in found if r["status"] == "fail"]
    assert not {"figures", "matching", "depth"} & {r["key"] for r in found}


def test_missing_line_is_reported_where_it_is():
    params = pd.DrawingParams(view_mode="standard")
    prep = pd.prepare_mesh(BRACKET, params)
    sheets = pd.draw_sheets(prep, params)
    detail = sheets.views[7].detail      # a slanted view: seen straight on, front and back edges coincide
    line = detail.pop(max(range(len(detail)), key=lambda i: abs(detail[i][0] - detail[i][-1]).max()))
    bad = {r["key"]: r for r in drawing_checks.Drawing(BRACKET, params, prep, sheets).check("figure-8")}["missing"]
    assert bad["status"] == "fail" and "FIG. 8" in bad["detail"]
    sheet, x, y = bad["marks"][0]
    # The line has a bend, and how much of it is one piece differs a little between systems. So its
    # middle is not a fixed spot, but the mark has to be by the line.
    along = np.concatenate([np.linspace(p, q, 50) for p, q in zip(line[:-1], line[1:])]) * sheets.scale * 25.4
    spots = np.array([sheets.on_sheet(7, *p)[1:] for p in along])
    assert sheet == 3 and np.hypot(*(spots - (x, y)).T).min() < 0.05
    assert 0.5 < y < 1          # FIG. 8 is the lower one on the last sheet


def test_curved_part_without_shading_is_pointed_out(client):
    ball = next(p for p in parts.MADE if p.name == "Ball in ring").load()
    status = lambda shading: {r["key"]: r["status"] for r in run_checks(client, new(client, ball, view_mode="single", shading=shading).get_json())}["shading"]
    assert status("none") == "look" and status("contour") == "pass"


def test_too_long_title_breaks_the_margin_rule():
    params = pd.DrawingParams(view_mode="single", sheet_title="W" * 60)
    pdf = pd.draw_sheets(pd.prepare_mesh(BRACKET, params), params).pdf
    assert "margins" in [r.key for r in sheet_rules.check_pdf(pdf, single=True) if not r.ok]


def test_errors_are_explained(client):
    for answer in (new(client, b"junk"), new(client, b""), new(client, name="part.obj"), client.post("/api/drawings")):
        assert answer.status_code == 400 and answer.get_json()["error"]
    d = new(client, view_mode="single").get_json()
    for path in ("/api/drawings/gone/sheets.pdf", f"/api/drawings/{d['id']}/checks/nonsense", f"/api/drawings/{d['id']}/sheets/2.png"):
        assert client.get(path).status_code == 404


def test_description_wording():
    lines = pd.figure_descriptions(pd.DrawingParams(sheet_title="Oil pan"))
    assert lines[0] == "FIG. 1 is a top, front and right side perspective view of an oil pan, showing the new design;"
    assert lines[6].endswith("; and") and lines[7] == "FIG. 8 is a bottom, rear and left side perspective view thereof."


def test_utility_set(client):
    d = new(client, patent_type="utility", view_set="main", shading="none", sheet_title="Shelf bracket").get_json()
    assert len(d["sheets"]) == 2
    assert d["descriptions"] == ["FIG. 1 is a perspective view of a shelf bracket;",
                                 "FIG. 2 is a front view of the shelf bracket of FIG. 1;",
                                 "FIG. 3 is a right side view of the shelf bracket of FIG. 1; and",
                                 "FIG. 4 is a top view of the shelf bracket of FIG. 1."]
    found = run_checks(client, d)
    assert not [r for r in found if r["status"] != "pass"]
    keys = {r["key"] for r in found}
    assert {"figures", "matching", "missing"} <= keys and not {"depth", "shading"} & keys


def test_main_views_that_disagree_are_caught():
    params = pd.DrawingParams(view_mode="standard", view_set="main")
    s = pd.draw_sheets(pd.prepare_mesh(BRACKET, params), params)
    s.views[3] = s.views[1]             # the front view where the top view belongs
    pdf = pd._render_sheets_pdf(s.views, s.scale, params, 2)
    assert "matching" in [r.key for r in sheet_rules.check_pdf(pdf, names=[a[0] for a in s.angles]) if not r.ok]
