# Drawing readiness checks

Draws a set of varied parts, checks every line and every sheet, and writes a scorecard.

    pip install -r requirements-dev.txt
    python -m readiness.run                      # everything, about 6 minutes on 4 cores
    python -m readiness.run --part bolt          # one part
    python -m pytest                             # made-in-code parts, against the saved baseline

Open `readiness/results/scorecard.html` afterwards. Pictures mark false lines in red
and missing lines in blue.

To test your own STLs, put them in `readiness/own_parts/`. Git ignores that folder,
and they never enter `baseline.json`.

## What is checked

**Lines** (`reference.py`). Rays are cast at the part, and a line is expected wherever
two neighbouring rays land on surfaces that do not join smoothly. This shares no code
with `patent_drawing.py`, so one method catches the mistakes of the other. A line may
be 0.27 mm out of place, about its own width. An error counts once it is 1 mm long on
the printed sheet. A misplaced triangle under 0.1 mm wide on the sheet, with the same
surface on both sides, needs no line. A part passes when none of its views has one.

Scans are held to the shape beneath their bumps. The two made in code are compared with
the same part before the scanner's faults were added. For the three real ones nobody has
that, so an edge must be drawn where the surface, averaged over 1.5 mm on the sheet,
turns. Outlines and steps are still checked against the file itself. A line drawn along
a bump is not caught there.

**Sheets** (`sheet_rules.py`). The finished PDF is rendered and measured against
[37 CFR 1.84](https://www.ecfr.gov/current/title-37/chapter-I/subchapter-A/part-1/subpart-B/subject-group-ECFRc7605aa2d3f3782/section-1.84),
once plain and once with contour shading.

Three of the sheet checks turn wording into numbers, because the rules give none:

- "No line too thin": at least 0.24 pt, one pixel at 300 dpi.
- "Lines stay separate": no patch of solid black wider than 1 mm (two outlines side by
  side) when the sheet is reduced to two thirds and scanned at 300 dpi.
- "No clutter": at most 40 loose marks under 1 mm in a view. This is what rough scans fail when
  they are drawn without smoothing.

**Clarity** (`clarity.py`). Taken from what examiners complained about in
[real cases](examiner-complaints.md):

- "Depth": every surface seen straight on is also seen from another direction in some
  other figure. Not counted: surfaces under 4 mm² on the sheet, and ones no slanted view
  could show, such as the floor of a deep, narrow hole. A curved surface passes once a
  quarter of it is seen from another direction.
- "Curves": on contour-shaded sheets, every curved surface carries at least one shading line.
  Curves under 4 mm wide on the sheet, such as fillets, need none.

A recess with rounded edges can slip through the depth check, because it counts as one
surface with the face around it.

## What is not checked

- Whether the shading looks right, or whether a person would leave some lines out.
- Whether you want lines between separate parts that sit level with each other. The
  drawings leave them out, because nothing changes at the surface. In a true assembly an
  illustrator may add them.
- Legal choices, such as what to show in broken lines.

## When a drawing changes

`baseline.json` holds the current result of every part. Tests fail when a part gets
worse than that. After an improvement, save the new level:

    python -m readiness.run --update-baseline

## Real models

Downloaded on first use from [Thingi10K](https://huggingface.co/datasets/Thingi10K/Thingi10K)
(Zhou and Jacobson, 2016), checked against a fixed hash, and not stored in this repository.

| Part | Original | Author | License |
|---|---|---|---|
| Mouse skull | [Mouse skull (from micro-CT)](https://www.thingiverse.com/thing:20200) | MarkU | CC BY |
| Anatomical heart | [Anatomical Heart](https://www.thingiverse.com/thing:21103) | chanso1 | CC BY |
| Statue, rough scan | [The Inopos](https://www.thingiverse.com/thing:49168) | CosmoWenman | CC BY |
| Bottle and screw cap | [3D printable bottle and screw cap](https://www.thingiverse.com/thing:65922) | CreativeTools | CC BY |
| Auger screw | [Auger-based Cat Feeder](https://www.thingiverse.com/thing:27854) | kitlaan | CC BY |
| Toy gearbox | [Botmobile Dune Buggy](https://www.thingiverse.com/thing:13827) | MakerBot | CC BY |
| Cat gear case | [Cat gears key chain](https://www.thingiverse.com/thing:23589) | Daid | CC BY |
| Rose vase | [Sweetheart Flowers](https://www.thingiverse.com/thing:42877) | MakerBot | CC BY |
| Planetary set bolts | [Tiny Planetary Gears Set](https://www.thingiverse.com/thing:23030) | aubenc | CC0 |
| Night light cover | [Things That Keep us Awake at Night](https://www.thingiverse.com/thing:12908) | Zydac | Public domain |
