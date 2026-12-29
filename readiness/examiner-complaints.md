# What examiners complain about in design drawings

41 cases, listed in [cases.csv](cases.csv), where a design patent examiner questioned
the drawings. Collected in December 2026.

**How far to trust this.** The cases come from commentary published by one design patent
practice, read through summaries, not from the patent office's own files. They were
picked to teach a point, so the counts show what goes wrong, not how often. Only some
are known to have been granted. The complaints are in our words.

| Complaint | Cases | What we do about it |
|---|---|---|
| Depth or shape of a surface is unclear | 20 | New check `clarity.py`, and FIG. 8 |
| Something appears in one view only | 6 | Same check, and FIG. 8 |
| Corrected drawings show something the first ones did not | 8 | Nothing automatic. File the full set, shaded the way you want it, the first time |
| Broken lines unclear or uneven | 3 | We draw no broken lines |
| Views contradict each other | 2 | Already checked ("Views match each other") |
| Faint or rough lines | 2 | Already checked ("No line too thin", "Pure black on white") |

The patent office's rules say the same: enough views to show the complete appearance, and
shading that shows the character and contour of surfaces
([MPEP 1503.02](https://www.uspto.gov/web/offices/pac/mpep/s1503.html)).

For scale: in [1,746 design patents](https://bigpatentdata.com/2019/08/design-patent-rejections-update-part-2/)
granted in late 2017, 444 had been rejected at least once under Section 112, the section
these complaints fall under.

## Lessons for the drawings

- **The usual seven views leave a gap.** The perspective view looks from the front, right
  and top, so a recess in the rear, left or bottom shows up as a flat outline and nothing
  says how deep it is. FIG. 8, from the opposite corner, closes it.
- **Shading must agree with the shape.** Slanted lines were read as a shiny or clear surface,
  and shading on a flat design as depth.
- **Adding later is risky.** Shading, views or cleaner lines added after filing were
  refused as new matter in several cases.

## Still to do

Read the real files. The patent office's data portal holds examiners' letters, but needs
a registered account.
