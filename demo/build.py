"""
build.py — Builds the online demo: the app as a web page that needs no server of ours.

    pip install -r requirements-dev.txt
    python demo/build.py                 # writes demo/site/
    python -m http.server -d demo/site   # then open http://localhost:8000

The page is templates/index.html and the Python code is the app's own. Pyodide, Python built
for browsers, runs it on the visitor's computer: see worker.js and in_browser.py.
"""

import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
SITE = HERE / "site"
sys.path.insert(0, str(REPO))

MAX_MB = 20                 # a browser gives a page 4 GB at most, and a 49 MB file needs about that
CODE = ["app.py", "settings.py", "visitors.py", "workers.py", "patent_drawing.py", "part_numbers.py", "drawing_checks.py",
        "readiness/__init__.py", "readiness/sheet_rules.py", "readiness/clarity.py", "readiness/reference.py"]

# What Pyodide doesn't bring itself. Pinned, so that the demo doesn't change by itself.
PURE = ["flask==3.1.3", "werkzeug==3.1.9", "itsdangerous==2.2.0", "blinker==1.9.0", "python-dotenv==1.2.5",
        "trimesh==5.2.6", "pypdf==7.4.2"]
WASM = ["pypdfium2==5.16.1"]
WASM_PLATFORM = "pyemscripten_2026_0_wasm32"        # has to fit the Pyodide version in worker.js

SAMPLES = {"bracket": "Bracket", "hose-barb": "Hose barb", "grip": "Ergonomic grip", "gears": "Gear pair on base"}


def wheels(folder):
    pip = [sys.executable, "-m", "pip", "download", "-q", "--no-deps", "--only-binary", ":all:", "-d", str(folder)]
    subprocess.run([*pip, "--platform", "any", "--python-version", "3.14", *PURE], check=True)
    subprocess.run([*pip, "--platform", WASM_PLATFORM, "--python-version", "3.14", *WASM], check=True)
    return sorted(p.name for p in folder.glob("*.whl"))


def samples(folder):
    """Test parts that this project makes itself, for visitors without a file at hand."""
    from readiness.parts import MADE
    made = {p.name: p for p in MADE}
    folder.mkdir()
    for file, name in SAMPLES.items():
        (folder / f"{file}.stl").write_bytes(made[name].load())
    return [(f"samples/{file}.stl", name) for file, name in SAMPLES.items()]


def build():
    shutil.rmtree(SITE, ignore_errors=True)
    SITE.mkdir()
    with zipfile.ZipFile(SITE / "app.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for name in CODE:
            z.write(REPO / name, name)
        z.write(HERE / "in_browser.py", "in_browser.py")
    names = wheels(SITE / "wheels")
    (SITE / "worker.js").write_text(
        (HERE / "worker.js").read_text(encoding="utf-8").replace("['WHEELS']", repr(names)).replace("'MAX_MB'", repr(str(MAX_MB))),
        encoding="utf-8")
    shutil.copy(HERE / "demo.js", SITE)
    env = Environment(loader=FileSystemLoader(REPO / "templates"), autoescape=True, undefined=StrictUndefined)
    page = env.get_template("index.html").render(nonce="", max_mb=MAX_MB, keep_minutes=None, demo=samples(SITE / "samples"))
    (SITE / "index.html").write_text(page, encoding="utf-8")
    print(f"Built {SITE}: {sum(p.stat().st_size for p in SITE.rglob('*') if p.is_file()) / 1e6:.1f} MB")


if __name__ == "__main__":
    build()
