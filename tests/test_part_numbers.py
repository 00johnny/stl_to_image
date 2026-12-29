"""Part numbers with lead lines: finding the spot, placing the number, drawing and checking it."""

import copy
import io
import json
import zipfile

import numpy as np
import pytest
from pypdf import PdfReader

import app
import part_numbers
import patent_drawing as pd
from drawing_checks import Drawing
from readiness import parts

BRACKET = next(p for p in parts.MADE if p.name == "Bracket").load()


def drawing(**kw):
    params = pd.DrawingParams(view_mode="standard", view_set="main", patent_type="utility", **kw)
    prep = pd.prepare_mesh(BRACKET, params)
    return Drawing(BRACKET, params, prep, pd.draw_sheets(prep, params))


@pytest.fixture(scope="module")
def plain():
    return drawing()


def middle_of(d, i):
    """A place on the part near the middle of a figure, as shares of its sheet."""
    x, y = pd._sheet_cell(i, d.sheets.per_sheet)
    for k in range(40):         # an L-shaped side has blank paper in its middle
        px, py = x + 0.1 * (k // 2) * (-1) ** k, y - 0.1 * (k // 2)
        try:
            j, _ = part_numbers.find_spot(d.sheets, d.prep, d.params, i // d.sheets.per_sheet, px, py)
        except ValueError:
            continue
        if i == j:
            return i // d.sheets.per_sheet, px / pd.SHEET_W, 1 - py / pd.SHEET_H
    raise AssertionError("nothing there")


def with_numbers(d, *numbers):
    params = copy.copy(d.params)
    params.part_numbers = [pd.PartNumber(**n) for n in numbers]
    return d.numbered(params)


def verdict(d):
    return {r["key"]: r["status"] for r in d.check("numbers")}


@pytest.mark.parametrize("turned", [{}, dict(up_axis="y", model_rotation_deg=90)])
def test_the_line_ends_where_the_click_was(turned):
    d = drawing(**turned)
    for i in range(4):
        sheet, x, y = middle_of(d, i)
        got = d.new_number(sheet, x, y, "10")
        out = with_numbers(d, dict(got, number="10"))
        assert out.numbers()[0]["tip"] == pytest.approx([x, y], abs=1.6 / 215)     # a near miss is moved onto the part
        assert set(verdict(out).values()) == {"pass"}


def test_many_numbers_are_kept_apart(plain):
    d, numbers = plain, []
    sheet, x, y = middle_of(plain, 0)
    for k, (dx, dy) in enumerate([(0, 0), (.05, .03), (-.1, -.05), (-.12, 0), (.08, .06), (-.08, .03), (0, .06), (.12, .03)]):
        try:
            numbers.append(dict(d.new_number(sheet, x + dx, y + dy, str(10 + 2 * k)), number=str(10 + 2 * k)))
        except ValueError:
            continue            # beside the part
        d = with_numbers(plain, *numbers)
    assert len(numbers) >= 5
    assert set(verdict(d).values()) == {"pass"}
    assert d.sheets.views is plain.sheets.views         # nothing was drawn anew


def test_number_level_with_the_label_is_read(plain):
    sheet, x, y = middle_of(plain, 1)
    a = dict(plain.new_number(sheet, x, y, "10"), number="10")
    params = with_numbers(plain, a).params
    tip = plain.sheets.numbers(params)[0]["tip"]
    label = pd._sheet_cell(1, 2)[1] - plain.sheets.views[1].size[1] * plain.sheets.scale / 2 - 0.2
    a["offset"] = [(pd._sheet_cell(1, 2)[0] - 0.6 - tip[0]) * 25.4, (label - tip[1]) * 25.4]
    assert verdict(with_numbers(plain, a))["number_height"] == "pass"


def test_mistakes_are_found(plain):
    sheet, x, y = middle_of(plain, 1)
    a = dict(plain.new_number(sheet, x, y, "10"), number="10")
    assert verdict(with_numbers(plain, a, dict(a, number="12")))["clash"] == "fail"
    on_edge = dict(a, offset=[0, 0])
    outline = plain.sheets.views[1].outline[0]
    right, up, _ = pd.camera_basis(0, 0)
    on_edge["at"] = (outline[len(outline) // 2][0] * right + outline[len(outline) // 2][1] * up).tolist()
    assert verdict(with_numbers(plain, on_edge))["clash"] == "fail"
    apart = [dict(a, offset=[30, 30]), dict(a, number="12", offset=[-30, 30])]
    assert verdict(with_numbers(plain, *apart))["crossing"] == "pass"       # both start at one spot
    apart[0]["at"], apart[1]["at"] = (np.array(a["at"]) + [-5, 0, 0]).tolist(), (np.array(a["at"]) + [5, 0, 0]).tolist()
    assert verdict(with_numbers(plain, *apart))["crossing"] == "fail"
    behind = dict(a, at=[a["at"][0], plain.prep.vertices[:, 1].max(), a["at"][2]])
    assert verdict(with_numbers(plain, behind))["hidden"] == "fail"


def test_click_beside_the_part_is_refused(plain):
    with pytest.raises(ValueError, match="on the part"):
        plain.new_number(0, 0.02, 0.02, "10")


def test_through_the_web_app():
    client = app.app.test_client()
    form = lambda **p: {"stl_file": (io.BytesIO(BRACKET), "a.stl"),
                        "params": json.dumps({"view_mode": "standard", "view_set": "main", "patent_type": "utility", **p})}
    d = client.post("/api/drawings", data=form()).get_json()
    assert d["numbers"] == [] and "numbers" not in d["steps"]
    sheet, x, y = middle_of(drawing(), 0)
    number = client.post(f"/api/drawings/{d['id']}/spot", json=dict(sheet=sheet, x=x, y=y, part_numbers=[])).get_json()
    number["number"] = "12a"
    new = client.post(f"/api/drawings/{d['id']}/numbers", json=dict(part_numbers=[number])).get_json()
    assert new["id"] != d["id"] and new["steps"][0] == "numbers"
    text = lambda pdf: PdfReader(io.BytesIO(pdf)).pages[0].extract_text()
    assert "12a" in text(client.get(f"/api/drawings/{new['id']}/sheets.pdf").data)
    assert "12a" not in text(client.get(f"/api/drawings/{d['id']}/sheets.pdf").data)
    assert "12a" in text(client.post("/api/generate", data=form(part_numbers=[number], output_format="pdf")).data)
    svgs = zipfile.ZipFile(io.BytesIO(client.post("/api/generate", data=form(part_numbers=[number], output_format="svg")).data))
    assert ">12a<" in svgs.read("FIG_1_perspective.svg").decode() and len(svgs.namelist()) == 4
    single = client.post("/api/generate", data=form(view_mode="single", part_numbers=[number], output_format="svg"))
    assert ">12a<" in single.data.decode()
    for bad in (dict(number, number="<b>"), dict(number, at=[1, 2]), dict(number, at=[1, 2, "nan"]), dict(number, figure="nowhere"), "10"):
        assert client.post(f"/api/drawings/{d['id']}/numbers", json=dict(part_numbers=[bad])).status_code == 400
        assert client.post("/api/drawings", data=form(part_numbers=[bad])).status_code == 400
