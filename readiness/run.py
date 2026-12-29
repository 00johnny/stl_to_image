"""
run.py — Draws every test part, checks it, and writes a scorecard.

    python -m readiness.run                      everything (about 5 minutes)
    python -m readiness.run --sources made       only the parts made in code, no downloads
    python -m readiness.run --part bolt          parts whose name contains "bolt"
    python -m readiness.run --compare            also fail if anything got worse than baseline.json
    python -m readiness.run --update-baseline    accept today's results as the new baseline

Results go to readiness/results/: scorecard.html, results.json and one picture per
part with false lines in red and missing lines in blue.
"""

from __future__ import annotations

import argparse
import html
import importlib.util
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASELINE = HERE / "baseline.json"
ENGINE = HERE.parent / "patent_drawing.py"
GROWTH_MM2 = 10.0       # and the area of unclear surface by this much
GROWTH_MM = 2.0         # visible error per part may drift by this much between machines


def load_engine(path):
    spec = importlib.util.spec_from_file_location("patent_drawing", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["patent_drawing"] = mod
    spec.loader.exec_module(mod)
    return mod


def check_part(part, engine_path=ENGINE, picture_dir=None, shaded=True):
    """Everything the scorecard says about one part, as plain data."""
    from . import clarity, sheet_rules
    from .reference import Reference, check_view

    pd = load_engine(engine_path)
    out = dict(name=part.name, kind=part.kind, source=part.source, views=[], rules=[], rules_shaded=[], unclear=[], unshaded=[], error=None)
    t0 = time.time()
    try:
        stl = part.load()
    except Exception as e:
        return dict(out, error=f"could not get the part: {e}", unavailable=True)
    try:
        params = pd.DrawingParams(view_mode="standard", output_format="pdf")
        prep = pd.prepare_mesh(stl, params)
        angles = pd._standard_angles(params)
        extents = [pd.view_extents(prep, az, el, params) for _, az, el in angles]
        w = pd.SHEET_W - pd.MARGIN_L - pd.MARGIN_R
        h = (pd.SHEET_H - pd.MARGIN_T - pd.MARGIN_B - getattr(pd, "NUMBER_SPACE", 0.0)) / params.views_per_sheet - pd.LABEL_SPACE
        scale = pd._shared_scale(extents, w, h)
        views = [pd.compute_view(prep, n, az, el, params, scale) for n, az, el in angles]
        out["seconds_to_draw"] = round(time.time() - t0, 1)

        ref, shots = Reference(part.truth() if part.truth else stl, centre_of=stl), []
        find = lambda found: [[n, *(round(q, 1) for q in rest)] for n, *rest in found]
        out["unclear"] = find(clarity.unclear_depths(ref, angles, scale, part.edge_deg))
        for (n, az, el), v in zip(angles, views):
            lines = v.outline + v.detail
            c = check_view(ref, n, az, el, lines, scale, part.edge_deg, part.min_step, part.rough, part.tolerance_mm)
            out["views"].append(dict(
                name=n, ok=c.ok, expected_mm=round(c.expected_mm, 1), missing_mm=round(c.missing_mm, 2),
                false_mm=round(c.false_mm, 2), missing=[[round(q, 2) for q in m] for m in c.missing],
                false=[[round(q, 2) for q in m] for m in c.false]))
            shots.append((n, [l * scale * 25.4 for l in lines], c))
        if picture_dir:
            _picture(Path(picture_dir) / (slug(part.name) + ".png"), shots)

        pdf = pd._render_sheets_pdf(views, scale, params, params.views_per_sheet)
        out["rules"] = [vars(r) for r in sheet_rules.check_pdf(pdf)]
        if shaded:
            params.shading = "contour"
            views = [pd.compute_view(prep, n, az, el, params, scale) for n, az, el in angles]
            out["unshaded"] = find(clarity.unshaded_curves(ref, [v.hatch for v in views], angles, scale, part.edge_deg))
            pdf = pd._render_sheets_pdf(views, scale, params, params.views_per_sheet)
            out["rules_shaded"] = [vars(r) for r in sheet_rules.check_pdf(pdf)]
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    out["seconds"] = round(time.time() - t0, 1)
    return out


def slug(name):
    return "".join(c if c.isalnum() else "-" for c in name.lower())


def _picture(path, shots):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.collections import LineCollection

    fig, axes = plt.subplots(2, 4, figsize=(18, 9.4), dpi=110)
    for ax in axes.flat:
        ax.axis("off")
    for ax, (name, lines, c) in zip(axes.flat, shots):
        ax.add_collection(LineCollection(lines, colors="black", linewidths=0.6))
        for key, colour in (("false", "#d62828"), ("missing", "#1d6fd6")):
            p = c.points[key]
            ax.scatter(p[:, 0], p[:, 1], s=7, c=colour, linewidths=0, zorder=3)
        ax.autoscale()
        ax.set_aspect("equal")
        ax.set_title(name + ("" if c.ok else f"  ({len(c.missing)} missing, {len(c.false)} false)"), fontsize=11)
    fig.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path)
    plt.close(fig)


# ── Reading the results ──────────────────────────────────────────────────────

def totals(result):
    """Visible errors in mm: missing, false."""
    return tuple(sum(m[0] for v in result["views"] for m in v[k]) for k in ("missing", "false"))


def broken_rules(result):
    return sorted({r["key"] for r in result["rules"] if not r["ok"]} |
                  {r["key"] + " (shaded)" for r in result["rules_shaded"] if not r["ok"]})


def summary(result):
    miss, false = totals(result)
    out = dict(missing_mm=round(miss, 1), false_mm=round(false, 1), rules=broken_rules(result), error=result["error"])
    for k in ("unclear", "unshaded"):       # written down only where there is some
        if result.get(k):
            out[k + "_mm2"] = round(sum(q[1] for q in result[k]), 1)
    return out


def worse_than(result, base):
    """What got worse since the baseline, in words. Empty when nothing did."""
    now, out = summary(result), []
    if now["error"]:
        return [] if base["error"] else [f"no longer works: {now['error']}"]
    if base["error"]:
        return []
    for k, word in (("missing_mm", "missing"), ("false_mm", "false")):
        if now[k] > base[k] * 1.1 + GROWTH_MM:
            out.append(f"{word} lines went from {base[k]:.1f} to {now[k]:.1f} mm")
    for k, word in (("unclear_mm2", "surface of unclear depth"), ("unshaded_mm2", "curved surface without shading")):
        if now.get(k, 0) > base.get(k, 0) * 1.1 + GROWTH_MM2:
            out.append(f"{word} went from {base.get(k, 0):.0f} to {now[k]:.0f} mm2")
    out += [f"now breaks sheet rule: {r}" for r in now["rules"] if r not in base["rules"]]
    return out


def write_html(results, path):
    from .sheet_rules import RULES
    e, rows = html.escape, []
    for r in results:
        miss, false = totals(r)
        bad = [v["name"] for v in r["views"] if not v["ok"]]
        verdict = r["error"] or ("Pass" if not bad else "Fail: " + ", ".join(bad))
        rows.append(f"<tr class={'ok' if verdict == 'Pass' else 'bad'}><td><a href='pictures/{slug(r['name'])}.png'>{e(r['name'])}</a>"
                    f"<td>{e(r['kind'])}<td>{e(verdict)}<td>{miss:.1f}<td>{false:.1f}<td>{r.get('seconds_to_draw', '')}</tr>")
    rules = []
    done = [r for r in results if r["rules"]]
    for key, label, para in RULES:
        fails = [r["name"] for r in done if any(q["key"] == key and not q["ok"] for q in r["rules"])]
        shade = [r["name"] for r in done if any(q["key"] == key and not q["ok"] for q in r["rules_shaded"])]
        rules.append(f"<tr class={'bad' if fails or shade else 'ok'}><td>{e(label)}<td>{e(para)}<td>{len(done) - len(fails)} of {len(done)}"
                     f"<td>{len(done) - len(shade)} of {len(done)}<td>{e(', '.join(sorted(set(fails + shade))) if len(set(fails + shade)) < len(done) else 'every part')}</tr>")
    clear = []
    for key, label in (("unclear", "Depth of every surface is shown in some view"),
                       ("unshaded", "Every curved surface carries shading (contour shaded sheets)")):
        bad = [f"{e(r['name'])} ({', '.join(sorted({q[0] for q in r[key]}))})" for r in done if r.get(key)]
        clear.append(f"<tr class={'bad' if bad else 'ok'}><td>{e(label)}<td>{len(done) - len(bad)} of {len(done)}<td>{'; '.join(bad)}</tr>")
    passed = sum(1 for r in results if r["views"] and all(v["ok"] for v in r["views"]))
    path.write_text(f"""<!doctype html><meta charset=utf-8><title>Drawing scorecard</title>
<style>body{{font:15px/1.5 system-ui;max-width:1100px;margin:2rem auto;padding:0 1rem}}table{{border-collapse:collapse;width:100%}}
td,th{{text-align:left;padding:.35rem .6rem;border-bottom:1px solid #ddd}}.ok td:nth-child(3){{color:#18794e}}.bad td:nth-child(3){{color:#c62828}}</style>
<h1>Drawing scorecard</h1><p>{passed} of {len(results)} parts have no visible missing or false line in any view.
Lengths are millimetres on the printed sheet. Pictures show false lines in red and missing lines in blue.</p>
<h2>Accuracy</h2><table><tr><th>Part<th>Tests<th>Result<th>Missing mm<th>False mm<th>Seconds to draw</tr>{''.join(rows)}</table>
<h2>Sheet rules (37 CFR 1.84)</h2><table><tr><th>Rule<th>Paragraph<th>Plain<th>Contour shaded<th>Fails on</tr>{''.join(rules)}</table>
<h2>Clarity (what examiners complain about most)</h2><table><tr><th>Question<th>Clear<th>Unclear on</tr>{''.join(clear)}</table>""",
                    encoding="utf-8")


def _job(name, source, engine, pictures, shaded):
    from .parts import all_parts      # looked up again here: worker processes cannot be sent functions
    part = next(p for p in all_parts((source,)) if p.name == name)
    return check_part(part, engine, pictures, shaded)


def main(argv=None):
    from .parts import all_parts
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sources", default="own,made,real")
    ap.add_argument("--part", action="append", help="only parts whose name contains this")
    ap.add_argument("--engine", default=str(ENGINE), help="another patent_drawing.py to test")
    ap.add_argument("--out", default=str(HERE / "results"))
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--no-shaded", action="store_true", help="skip the contour-shaded sheets")
    ap.add_argument("--compare", action="store_true")
    ap.add_argument("--update-baseline", action="store_true")
    a = ap.parse_args(argv)

    parts = all_parts(tuple(a.sources.split(",")))
    if a.part:
        parts = [p for p in parts if any(q.lower() in p.name.lower() for q in a.part)]
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    results = {}
    with ProcessPoolExecutor(a.jobs) as pool:
        jobs = {pool.submit(_job, p.name, p.source, a.engine, str(out / "pictures"), not a.no_shaded): p.name for p in parts}
        for f in as_completed(jobs):
            r = results[jobs[f]] = f.result()
            miss, false = totals(r)
            print(f"{r['name']:28} missing {miss:7.1f} mm   false {false:7.1f} mm   {r['error'] or ''}", flush=True)
    results = [results[p.name] for p in parts]
    (out / "results.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    write_html(results, out / "scorecard.html")
    print(f"\nScorecard: {out / 'scorecard.html'}")

    base = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else {}
    if a.update_baseline:       # your own files are private, so they stay out of it
        base.update({r["name"]: summary(r) for r in results if r["source"] != "own" and not r.get("unavailable")})
        BASELINE.write_text(json.dumps(base, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    if a.compare:
        worse = [f"{r['name']}: {w}" for r in results if r["name"] in base for w in worse_than(r, base[r["name"]])]
        print("\n".join(["Worse than the baseline:"] + worse) if worse else "Nothing is worse than the baseline.")
        return 1 if worse else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
