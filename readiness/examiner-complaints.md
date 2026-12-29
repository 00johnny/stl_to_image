# What examiners complain about in design drawings

From the patent office's own files, read in December 2026.

**Sample.** Of 133,771 US design patents granted from 2023 to 2025, 39,144 (29%) got a
rejection or objection letter and also had new drawings filed. We drew 130 of those at
random and read the letters of the 128 whose letters come as text: 173 letters. Each is
listed in [office-letters.csv](office-letters.csv). In 113 of the 128 the examiner raised
something about the drawings; the other 15 were about wording, prior art or details added later.

| Complaint | Of 128 | What we do about it |
|---|---|---|
| Views differ: a line, corner or size in one view does not match another | 47 (37%) | Every view comes from one model, and each line is checked in every view |
| Depth or shape of a surface unclear, usually because it shows in one view only | 44 (34%) | `clarity.py`, and FIG. 8 |
| Line quality: blurry, jagged, or lines running together | 29 (23%) | PDF and SVG are true lines, not pixels. "Lines stay separate", "No line too thin" |
| Solid in one view, broken in another | 18 (14%) | We draw no broken lines |
| Broken lines too dense or uneven | 10 (8%) | We draw no broken lines |
| Layout or labels: numbering, margins, extra words | 10 (8%) | Sheet checks |
| Shading missing in some views, too dense, or slanted | 8 (6%) | Contour shading in every view. Avoid slanted `hatch` |
| Blurry or dark photos and renders | 8 (6%) | We draw lines only |

One case can count in several rows.

## Lessons for the drawings

- **The underside is the weak spot.** Where the letter says which view was unclear (30 cases),
  it was the bottom 18 times, the back 4 times and the left side once. The usual perspective view,
  from the front, right and top, shows none of those. FIG. 8 shows all three.
- **The usual repair is to give the surface up.** 34 of the 37 depth cases whose granted text we
  could read now have broken lines, which mark parts that are not claimed. Showing the depth
  from the start avoids that. A second perspective does not always settle it: deep or narrow
  recesses can stay unclear, as in 29/870,801, which had one.
- **Slanted shading means shiny or clear.** Examiners objected to it on ordinary surfaces.
- **Adding later is risky.** Views, lines or shading that were not in the first filing can be
  refused as new matter. File the full set, shaded the way you want it, the first time.

## Limits

- One reader sorted the letters by hand, once. Treat the counts as close, not exact.
- Only granted patents are in the sample. Applications given up after a rejection are mostly not public.
- The percentages describe patents that had trouble, not all design patents.

## Earlier list

[cases.csv](cases.csv) holds 41 cases from articles by one design patent practice, read through
summaries. They were picked to teach a point, and agree with the above: 26 are about depth or
features seen in one view only.
