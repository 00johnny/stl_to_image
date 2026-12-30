"""
app.py — Flask web server for the Patent Drawing Converter.
"""

import copy
import io
import json
import math
import re
import secrets

from dotenv import load_dotenv
from flask import Flask, abort, g, jsonify, render_template, request, send_file
from werkzeug.middleware.proxy_fix import ProxyFix

load_dotenv()

import public_pages
import settings
from patent_drawing import STANDARD_VIEWS, DrawingParams, PartNumber
from visitors import Shelf, TooMany, Turnstile
from workers import Crashed, Pool, Refused

SETTINGS = settings.read()
POOL = Pool(SETTINGS)               # draws and checks, in processes of their own
SHELF = Shelf(SETTINGS)             # finished drawings, in memory only
TURNSTILE = Turnstile(SETTINGS)     # how much each visitor may ask for

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = SETTINGS.max_upload_mb * 1024 * 1024
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=SETTINGS.proxies, x_proto=SETTINGS.proxies, x_host=0)


@app.before_request
def guard():
    if not SETTINGS.public and request.host.rsplit(":", 1)[0].strip("[]") not in settings.LOCAL_HOSTS:
        # Someone put it behind a proxy, or a web page is trying to reach it through the browser.
        return jsonify({"error": "This app is set up for use on its own computer only. "
                                 "To put it on the internet, set PUBLIC=1 in .env and restart it. See docs/going-public.md."}), 403
    if request.method == "POST" and request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
        return jsonify({"error": "Requests from other web sites are not accepted."}), 403
    g.nonce = secrets.token_urlsafe(16)


@app.after_request
def protect(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "same-origin"
    resp.headers["X-Frame-Options"] = "DENY"
    if request.endpoint == "static":
        resp.headers["Cache-Control"] = "public, max-age=86400"
    else:
        resp.headers["Cache-Control"] = "no-store"      # drawings of unfiled inventions stay out of every cache
    if not (SETTINGS.public and SETTINGS.site_url) or request.path.startswith("/api/"):
        resp.headers["X-Robots-Tag"] = "noindex"        # search engines may not list it
    if resp.mimetype == "text/html" and "nonce" in g:
        resp.headers["Content-Security-Policy"] = (
            f"default-src 'none'; script-src 'nonce-{g.nonce}'; style-src 'nonce-{g.nonce}'; img-src 'self'; connect-src 'self'; "
            "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
    if request.is_secure:
        resp.headers["Strict-Transport-Security"] = "max-age=31536000"
    return resp


def _visitor():
    return TURNSTILE.name(request.remote_addr)


FLOAT_FIELDS = {
    "view_azimuth", "view_elevation", "light_azimuth", "light_elevation",
    "hatch_angle", "hatch_spacing", "line_width_outline", "line_width_detail",
    "crease_angle_deg", "fov_deg", "image_width_inches", "image_height_inches",
    "model_rotation_deg", "min_line_px",
}
INT_FIELDS = {"output_dpi", "hlr_resolution", "views_per_sheet"}
BOOL_FIELDS = {"show_figure_label", "rear_perspective"}
TEXT_FIELDS = {"figure_label": 40, "sheet_title": 60, "sheet_id": 60}      # longest allowed
CHOICE_FIELDS = {
    "view_mode": {"single", "standard"},
    "view_set": {"all", "main"},
    "patent_type": {"design", "utility"},
    "output_format": {"png", "svg", "pdf"},
    "projection": {"orthographic", "perspective", "isometric"},
    "up_axis": {"z", "y"},
    "smoothing": {"auto", "on", "off"},
    "shading": {"none", "contour", "hatch", "stipple"},
    "fit": {"sphere", "tight"},
}
LIMITS = {
    "output_dpi": (50, 600), "hlr_resolution": (400, 6000),
    "image_width_inches": (1, 24), "image_height_inches": (1, 24),
    "crease_angle_deg": (1, 179), "hatch_spacing": (1, 60),
    "line_width_outline": (0.05, 10), "line_width_detail": (0.05, 10),
    "min_line_px": (0, 100), "fov_deg": (1, 120), "views_per_sheet": (1, 2),
    "model_rotation_deg": (-360, 360), "view_azimuth": (-360, 360), "view_elevation": (-90, 90),
    "light_azimuth": (-360, 360), "light_elevation": (-90, 90), "hatch_angle": (-360, 360),
}
MAX_PIXELS = 60_000_000             # of a PNG

NUMBERED_FIGURES = {n for n, _, _ in STANDARD_VIEWS} | {"rear perspective"}


def _clean_numbers(raw) -> list:
    """Part numbers from a request. Raises ValueError with a message for the user."""
    out = []
    for n in raw[:300] if isinstance(raw, list) else []:
        text = str(n.get("number", "")).strip() if isinstance(n, dict) else ""
        if not re.fullmatch(r"[0-9]{1,4}[A-Za-z]?'?", text, re.ASCII):
            raise BadNumber("A part number is up to four digits, with a letter after them if you like, such as 12 or 12a.")
        try:
            at, offset = [float(q) for q in n["at"]], [float(q) for q in n["offset"]]
        except (KeyError, TypeError, ValueError, OverflowError):
            raise BadNumber("A part number has no position.") from None
        if len(at) != 3 or len(offset) != 2 or not all(map(math.isfinite, at + offset)) or n.get("figure") not in NUMBERED_FIGURES:
            raise BadNumber("A part number has no position.")
        out.append(dict(number=text, figure=n["figure"], at=at, offset=[min(max(q, -400.0), 400.0) for q in offset]))
    return out


class BadNumber(Exception):
    """Not a ValueError: those are skipped when settings are read, but a lost number has to be noticed."""


def _clean_params(raw: dict) -> dict:
    out = {}
    for k, v in raw.items():
        try:
            if k in FLOAT_FIELDS:
                v = float(v)
                if not math.isfinite(v):
                    continue
            elif k in INT_FIELDS:
                v = int(float(v))
            elif k in BOOL_FIELDS:
                v = v.lower() in ("true", "1", "yes") if isinstance(v, str) else bool(v)
            elif k in CHOICE_FIELDS:
                v = str(v).lower()
                if v not in CHOICE_FIELDS[k]:
                    continue
            elif k == "part_numbers":
                v = _clean_numbers(v)
            elif k in TEXT_FIELDS:
                v = " ".join("".join(c if c.isprintable() else " " for c in str(v)).split())[:TEXT_FIELDS[k]]
            else:
                continue
        except (ValueError, TypeError, OverflowError):
            continue
        if k in LIMITS:
            lo, hi = LIMITS[k]
            v = min(max(v, lo), hi)
        out[k] = v
    return out


@app.route("/")
def index():
    """On someone's own computer the drawing page itself, on a public server a page that explains it."""
    return public_pages.show(public_pages.HOME, SETTINGS) if SETTINGS.public else draw_page()


@app.route("/draw")
def draw_page():
    return render_template("index.html", nonce=g.nonce, max_mb=SETTINGS.max_upload_mb,
                           keep_minutes=round(SETTINGS.keep_minutes) if SETTINGS.public else None,
                           page=public_pages.DRAW if SETTINGS.public else None, site_url=SETTINGS.site_url)


@app.route("/<name>")
def public_page(name):
    """The guide, the questions, robots.txt and sitemap.xml. Only a public server has them."""
    if not SETTINGS.public:
        abort(404)
    if name == "robots.txt":
        return public_pages.robots(SETTINGS)
    if name == "sitemap.xml" and SETTINGS.site_url:
        return public_pages.sitemap(SETTINGS)
    return public_pages.show(public_pages.find(name) or abort(404), SETTINGS)


def _read_request():
    """The uploaded STL and its settings. Raises ValueError with a message for the user."""
    if "stl_file" not in request.files:
        raise ValueError("No STL file provided. Send file as 'stl_file'.")
    stl_file = request.files["stl_file"]
    if not (stl_file.filename or "").lower().endswith(".stl"):
        raise ValueError("File must be an STL file (.stl extension required).")
    stl_bytes = stl_file.read()
    if len(stl_bytes) == 0:
        raise ValueError("Uploaded file is empty.")
    try:
        raw = json.loads(request.form.get("params", "{}"))
        if not isinstance(raw, dict):
            raise ValueError("params must be a JSON object")
    except (ValueError, RecursionError) as e:
        raise ValueError(f"Invalid params JSON: {e}") from e
    params = DrawingParams.from_dict(_clean_params(raw))
    if params.image_width_inches * params.image_height_inches * params.output_dpi ** 2 > MAX_PIXELS:
        raise ValueError("The picture would be too large. Lower output_dpi or the picture size.")
    return stl_bytes, params


def _answer(work):
    """Runs `work`, turning what goes wrong into a JSON error."""
    try:
        return work()
    except (ValueError, BadNumber) as e:
        return jsonify({"error": str(e)}), 400
    except (Refused, TooMany) as e:
        return jsonify({"error": str(e)}), e.status
    except Crashed as e:
        app.logger.error("Error generating patent drawing\n%s", e)
        return jsonify({"error": "Something went wrong while drawing this part. The details are in the server's log."}), 500


@app.route("/api/generate", methods=["POST"])
def generate_route():
    """
    multipart/form-data:
      - stl_file: the STL file
      - params:   JSON string of DrawingParams fields (all optional), including
                  view_mode ("single" | "standard") and output_format ("png" | "svg" | "pdf")

    Returns the drawing. Standard view set: png = preview sheet, pdf = USPTO-size
    sheets, svg = zip with one SVG per figure.
    """
    def work():
        TURNSTILE.count(_visitor())
        stl_bytes, params = _read_request()
        data, mimetype, filename, notes = POOL.run(_visitor(), "file", stl_bytes, params)
        resp = send_file(io.BytesIO(data), mimetype=mimetype, as_attachment=False, download_name=filename)
        resp.headers["X-Filename"] = filename
        resp.headers["X-Notes"] = json.dumps(notes)      # what was done to a rough surface, if anything
        return resp
    return _answer(work)


# ── The web page: draw the sheets, show them, then check them ────────────────
#
# Finished drawings are kept in memory for a while, so that the sheets on screen, the
# PDF and the checks are all about one and the same file. This needs a single server
# process; the workers do the heavy work. The random id is what gives access to a drawing.
@app.route("/api/drawings", methods=["POST"])
def new_drawing():
    """Takes the same form as /api/generate. Returns the sheets and the checks to ask for."""
    def work():
        TURNSTILE.count(_visitor())
        stl_bytes, params = _read_request()
        key = secrets.token_hex(16)
        return _keep(key, stl_bytes, POOL.run(_visitor(), "draw", key, stl_bytes, params))
    return _answer(work)


def _keep(key, stl_bytes, made):
    SHELF.put(key, stl_bytes, made)
    return jsonify({
        "id": key, "notes": made["notes"], "steps": made["steps"], "numbers": made["numbers"],
        "sheets": [f"/api/drawings/{key}/sheets/{i + 1}.png" for i in range(len(made["pictures"]))],
        "descriptions": made["descriptions"],
    })


def _with_numbers(params):
    """The settings of a drawing with the part numbers of this request."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ValueError("Send the part numbers as JSON.")
    new = copy.copy(params)
    new.part_numbers = [PartNumber(**n) for n in _clean_numbers(body.get("part_numbers"))]
    return new, body


@app.route("/api/drawings/<key>/numbers", methods=["POST"])
def renumber(key):
    """The same drawing with other part numbers, as a new drawing. JSON: {"part_numbers": [...]}."""
    old = _drawing(key)
    def work():
        params, _ = _with_numbers(old["params"])
        new = secrets.token_hex(16)
        return _keep(new, old["stl"], POOL.run(_visitor(), "renumber", key, new, params, key=key, load=lambda: (old["stl"], old["packed"])))
    return _answer(work)


@app.route("/api/drawings/<key>/spot", methods=["POST"])
def spot(key):
    """What a click on a sheet points at. JSON: {"sheet": 0, "x": 0.4, "y": 0.3, "number": "10",
    "part_numbers": [those there already]}. Returns a part number without its number."""
    old = _drawing(key)
    def work():
        params, body = _with_numbers(old["params"])
        try:
            sheet, x, y = int(body["sheet"]), float(body["x"]), float(body["y"])
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ValueError("Send sheet, x and y.") from None
        if not (0 <= sheet < len(old["pictures"]) and 0 <= x <= 1 and 0 <= y <= 1):
            raise ValueError("That is not on a sheet.")
        return jsonify(POOL.run(_visitor(), "spot", key, params, sheet, x, y, str(body.get("number", "10"))[:6] or "10",
                                key=key, load=lambda: (old["stl"], old["packed"])))
    return _answer(work)


def _drawing(key):
    drawing = SHELF.get(key)
    if drawing is None:
        abort(404)
    return drawing


@app.route("/api/drawings/<key>/sheets/<int:number>.png")
def drawing_sheet(key, number):
    pictures = _drawing(key)["pictures"]
    if not 1 <= number <= len(pictures):
        abort(404)
    return send_file(io.BytesIO(pictures[number - 1]), mimetype="image/png")


@app.route("/api/drawings/<key>/sheets.pdf")
def drawing_pdf(key):
    return send_file(io.BytesIO(_drawing(key)["pdf"]), mimetype="application/pdf", download_name="patent_drawings.pdf")


@app.route("/api/drawings/<key>/checks/<step>")
def drawing_check(key, step):
    drawing = _drawing(key)
    if step not in drawing["steps"]:
        abort(404)
    return _answer(lambda: jsonify(POOL.run(
        _visitor(), "check", key, step, key=key, load=lambda: (drawing["stl"], drawing["packed"]))))


@app.errorhandler(404)
def not_found(_e):
    if SETTINGS.public and not request.path.startswith("/api/"):
        return public_pages.show(public_pages.LOST, SETTINGS), 404
    return jsonify({"error": "This drawing is no longer in memory. Change a setting or drop the file in again to redraw it."}), 404


@app.errorhandler(413)
def too_large(_e):
    limit_mb = app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024)
    return jsonify({"error": f"The file is too large. The limit is {limit_mb} MB."}), 413


@app.route("/api/health")
def health():
    return jsonify({"status": "ok"})


def serve():
    from waitress import create_server

    s = SETTINGS
    POOL.start()
    SHELF.start_sweeping()
    server = create_server(
        app, host=s.host, port=s.port, ident=None,
        threads=s.queue + s.workers + 8,                    # those waiting for a drawing don't hold up the page itself
        max_request_body_size=s.max_upload_mb * 1024 * 1024 + 1024 * 1024,      # beyond ours, so that ours gives the answer
        connection_limit=200, channel_timeout=60,
        clear_untrusted_proxy_headers=False)                # ProxyFix above reads those, as far as PROXIES allows
    where = "localhost" if s.host in settings.LOCAL_HOSTS else s.host
    print(f"Patent Drawing Converter is running on http://{where}:{s.port}", flush=True)
    if s.public:
        print(f"Open to the public: files up to {s.max_upload_mb} MB, {s.job_seconds:g} s per drawing, "
              f"removed {s.keep_minutes:g} minutes after last use. See docs/going-public.md.", flush=True)
    try:
        server.run()
    finally:
        POOL.stop()


if __name__ == "__main__":
    serve()
