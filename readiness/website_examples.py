"""
website_examples.py — Makes the pictures on the public pages (static/examples/).

    python -m readiness.website_examples

The parts are generic ones made in code, never anyone's own design. Run it again after a
change to how drawings look, so that the pages show what visitors will really get.
"""

from __future__ import annotations

import io
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pypdfium2
import trimesh
from manifold3d import CrossSection
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
from PIL import Image

import patent_drawing as pd
import part_numbers
from readiness import parts, sheet_rules

OUT = Path(__file__).resolve().parent.parent / "static" / "examples"


def knob() -> bytes:
    """A control knob: fluted grip, domed top, pointer line and a D-shaped shaft hole."""
    profile = [(0, 0), (17, 0), (17, 3), (13.5, 5), (12.5, 17)]
    profile += [(12.5 * np.cos(a), 17 + 3 * np.sin(a)) for a in np.linspace(0.15, np.pi / 2, 14)]
    body = CrossSection([profile]).revolve(144)
    for a in np.arange(12) * 30 + 15:
        body -= parts._rod(2.2, 20, (14.4, 0, 16)).rotate((0, 0, a))
    pointer = parts._box(9, 1.4, 4, (9, 0, 20.4)).rotate((0, 0, 270))
    shaft = parts._rod(3, 24) - parts._box(6, 2, 30, (0, 3.4, 0))
    return parts._stl(body - pointer - shaft)


def shaded(stl: bytes, path: Path, azimuth=45, elevation=30):
    """The part as a 3D program shows it, from the same side as FIG. 1."""
    mesh = trimesh.load(io.BytesIO(stl), file_type="stl")
    toward = pd.camera_basis(azimuth, elevation)[2]
    mesh.update_faces(mesh.face_normals @ toward > 0)
    mesh = mesh.subdivide_to_size(np.linalg.norm(mesh.extents) / 60)    # matplotlib sorts whole triangles by depth: keep them small
    fig = plt.figure(figsize=(6, 6), dpi=130)
    ax = fig.add_axes((0, 0, 1, 1), projection="3d", proj_type="ortho")
    light = np.array([0.1, -0.75, 0.85])
    glow = np.clip(mesh.face_normals @ (light / np.linalg.norm(light)), 0, 1)
    colour = np.array([0.42, 0.58, 0.78]) * (0.45 + 0.6 * glow[:, None])
    ax.add_collection3d(Poly3DCollection(mesh.triangles, facecolors=np.clip(colour, 0, 1), edgecolors="none", antialiased=False))
    right, up, _ = pd.camera_basis(azimuth, elevation)
    middle, half = mesh.bounds.mean(axis=0), max(np.abs((mesh.vertices - mesh.bounds.mean(axis=0)) @ q).max() for q in (right, up)) * 1.08
    ax.set(xlim=(middle[0] - half, middle[0] + half), ylim=(middle[1] - half, middle[1] + half), zlim=(middle[2] - half, middle[2] + half))
    ax.set_box_aspect((1, 1, 1), zoom=1.6)
    ax.view_init(elev=elevation, azim=azimuth - 90)
    ax.set_axis_off()
    fig.savefig(path)
    plt.close(fig)
    small(Image.open(path).convert("RGB"), path)


def small(picture: Image.Image, path: Path, colours=64):
    picture.quantize(colours).save(path, optimize=True)


def sheets(stl: bytes, name: str, wanted, spots=(), **params):
    """Saves the chosen sheets. `spots`: part numbers for FIG. 1 and where they point, along the axes of the file."""
    p = pd.DrawingParams(view_mode="standard", **params)
    prep = pd.prepare_mesh(stl, p)
    made = pd.draw_sheets(prep, p)
    if spots:
        ink = sheet_rules._render(pypdfium2.PdfDocument(made.pdf)[0], 100)[0]
        middle = trimesh.load(io.BytesIO(stl), file_type="stl").bounds.mean(axis=0)
        for number, spot in spots:
            at = np.subtract(spot, middle)
            offset = part_numbers.place_number(made, p, ink, 0, at, number)
            p.part_numbers = [*p.part_numbers, pd.PartNumber(number, "perspective", tuple(at), tuple(offset))]
        made = made.numbered(p)
        assert not any(part_numbers.find_mistakes(made, prep, p, [ink]).values()), "a part number is badly placed"
    pages = pypdfium2.PdfDocument(made.pdf)
    for i in wanted:
        small(pages[i].render(scale=1.7).to_pil().convert("L"), OUT / f"{name}-sheet-{i + 1}.png", 16)


def cover():
    """The picture shown when someone shares a link: the model beside its first sheet."""
    page = Image.new("RGB", (1200, 630), "white")
    model, sheet = Image.open(OUT / "knob-model.png").convert("RGB"), Image.open(OUT / "knob-sheet-1.png").convert("RGB")
    sheet = sheet.crop((0, int(sheet.height * 0.12), sheet.width, int(sheet.height * 0.52)))
    page.paste(model.resize((520, 520)), (40, 55))
    page.paste(sheet.resize((600, sheet.height * 600 // sheet.width)), (590, 160))
    small(page, OUT / "cover.png")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    shaded(knob(), OUT / "knob-model.png")
    sheets(knob(), "knob", range(4), shading="contour", sheet_title="Control knob")
    bracket = parts.bracket()
    shaded(bracket, OUT / "bracket-model.png")
    sheets(bracket, "bracket", [0], patent_type="utility", view_set="main", sheet_title="Shelf bracket", spots=[
        ("10", (24, 0, 2.5)), ("12", (-27.5, 6, 40)), ("14", (-14, -2.5, 8)), ("16", (12, -13 + 5.9, 2.4)), ("18", (-25, -13 + 3.9, 26))])
    cover()


if __name__ == "__main__":
    main()
