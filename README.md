# STL → patent line drawings

Turns an STL file into clean black-and-white line drawings for a patent filing.
No AI: the lines are computed from the geometry, so every view is exact and
repeatable.

![The web page: settings, the finished sheets of a test bracket, and the checks they passed](docs/screenshot.png)

## What it does

- **Hidden-line removal** — only edges you could actually see are drawn.
- **Standard design-patent set** — perspective, front, rear, left, right, top
  and bottom, all orthographic and all at one shared scale. A second perspective
  from behind and below (FIG. 8) shows how deep recesses on those sides are.
- **Rough scans cleaned up** — a surface that is rough like a 3D scan is smoothed
  before drawing. Other files are not touched. No point moves by more than about a
  line's width, and the page says what was done and where shallow detail may be lost.
- **Vector output** — PDF sheets (US letter, USPTO margins) or one SVG per
  figure, editable in Inkscape / Illustrator. PNG for previews.
- **Optional surface shading** — off by default. `contour` draws lines that
  follow the surface and crowd towards its outlines, leaving the middle white,
  tuned against real design patent drawings;
  `hatch` (straight lines at one angle) and `stipple` are also available.

  ![Straight hatching compared with contour shading on a cylinder, a dome and a stepped block](docs/contour-shading.png)

- **Checked before you file** — the web page shows the finished sheets as they would
  be filed and checks them: every line against the part, the sheets against the patent
  office's drawing rules (37 CFR 1.84), and whether the views explain the shape. Problems
  can be marked on the sheets. It also writes the figure descriptions a design
  application needs. These are this project's own checks, not an approval by the office.
- **Large files** — a 3.5 million-triangle STL takes about 10 s to load and
  2–3 s per view on a 2-core machine. No GPU needed.

## Online demo

https://00johnny.github.io/stl_to_image/ is the same page and the same drawing engine, running
inside the visitor's browser. There is no server: an STL file never leaves the visitor's
computer. The first visit downloads about 40 MB. After that a full design set takes roughly
20 to 30 seconds, files can be up to 20 MB, and the two checks that compare every line with the
part are not run. `demo/build.py` builds it and says how to try it on your own computer. The
workflow "Online demo" publishes it after each change to `main`.

## Use

Web app:

    ./run.sh                 # Mac / Linux
    run.bat                  # Windows (or double-click it)

Then open http://localhost:5050 and drop in an STL file. It is drawn at once, and again
whenever a setting changes. Choose what you are filing first:

| | Design patent | Utility patent |
|---|---|---|
| Starts with | every side, 8 figures, shading lines on | perspective, front, right side and top, shading off |
| Figure descriptions | "... showing the new design" | "... view of the part of FIG. 1" |
| Checks | lines, sheet rules, and whether the views explain the shape | lines and sheet rules |
| Still to do by hand | review by an attorney or illustrator | the same, plus any section, exploded or enlarged views |

For a utility patent, **Add part numbers** lets you click a spot on the part and type its
number. The app finds a free place for it and draws the lead line; drag a number to move
it. Numbers belong to the spot on the part, so they stay put when you turn it. They are in
the PDF, SVG and PNG, are kept in the browser for the next time you open the same file, and
the page lists them with their names to copy into the description.

On the command line shading is always off unless asked for. The script finds Python 3.9+, creates the
virtual environment, installs the dependencies and starts the app. Later runs
skip whatever is already done, and reinstall only when `requirements.txt`
changes.

Command line (handy for big files). Run `run.sh` or `run.bat` once first, then
activate the environment with `source venv/bin/activate` (Windows:
`venv\Scripts\activate`):

    python patent_drawing.py part.stl                         # 8 views -> patent_drawings.pdf
    python patent_drawing.py part.stl --format svg            # zip of 8 SVGs
    python patent_drawing.py part.stl --no-rear-perspective   # only the usual 7 views
    python patent_drawing.py part.stl --views single --azimuth 45 --elevation 30 --format png
    python patent_drawing.py part.stl --up y --rotate 90      # fix orientation
    python patent_drawing.py part.stl --smoothing off         # draw a rough scan exactly as it is
    python patent_drawing.py part.stl --shading contour       # lines that follow the surface

Orientation: Z is "up" and the front view looks at the model along +Y. If your
STL is oriented differently use `--up y` and/or `--rotate 90|180|270`
(the same options are in the web app).

The app can only be reached from your own computer. To let others use it, see
[Putting the app on the internet](docs/going-public.md).

## Settings worth knowing

The page only shows the settings most people need. The rest, such as `hatch` and `stipple`
shading or the light direction, are for the command line or the `params` of `/api/generate`.

| Setting | Meaning |
|---|---|
| `crease_angle_deg` | Edges are drawn where surfaces meet at more than this angle. Lower = more lines on curved areas, higher = fewer. |
| `hlr_resolution` | Depth-buffer size used for the visibility test. Raise (up to 6000) for very fine detail. |
| `line_width_outline` / `line_width_detail` | Weight in points of the outside outline and of every edge inside it. Inside edges get thinner on their own where they are packed closely, such as small lettering. |
| `patent_type` | `design` or `utility`: the wording of the figure descriptions and which checks run. |
| `part_numbers` | Numbers with lead lines: `number`, `figure`, `at` and `offset` for each. See `PartNumber` in `patent_drawing.py`. |
| `view_set` | `all` sides, or `main` for perspective, front, right side and top only. |
| `rear_perspective` | Adds FIG. 8, the view from the opposite corner. On by default. |
| `smoothing` | `auto` smooths only surfaces that are rough like a scan, `on` always, `off` never. |
| `shading` | `none`, `contour`, `hatch` or `stipple`. |
| `sheet_title` / `sheet_id` | Title, and inventor or docket number, printed in the top margin of the PDF sheets. |
| `hatch_spacing` | Widest gap between shading lines in points (`--shading-spacing`). Lower = darker. |
| `light_azimuth` / `light_elevation` | Where the light comes from. The default is the upper left at 45°. |

## Checking drawing quality

`python -m readiness.run` draws about 30 varied parts, checks every line and sheet, and
writes a scorecard. See [readiness/README.md](readiness/README.md).

## Before filing

The output is an accurate base drawing, not a finished filing. A design patent
normally still needs:

- a check that the shading shows every contour clearly. Don't shade parts that
  are drawn in broken lines, and avoid `hatch` at a slant on ordinary surfaces:
  the USPTO reads oblique lines as transparent or highly polished
  ([USPTO design patent guide](https://www.uspto.gov/patents/basics/apply/design-patent)),
- broken lines for anything shown but not claimed — a legal decision,
- a review against 37 CFR 1.84 / 1.152 by a patent attorney or illustrator.

STL files store triangles, not true curves. If the original CAD model exists,
export the STL at a fine resolution so curved outlines stay smooth.
