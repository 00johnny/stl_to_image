"""
app.py — Flask web server for the Patent Drawing Converter.
"""

import hashlib
import io
import json
import os
import threading
import uuid
from collections import OrderedDict

from dotenv import load_dotenv
from flask import Flask, abort, jsonify, render_template, request, send_file
from flask_cors import CORS

load_dotenv()

import drawing_checks
from patent_drawing import DrawingParams, draw_sheets, figure_descriptions, generate, prepare_mesh

app = Flask(__name__)
CORS(app, expose_headers=["X-Filename", "X-Notes"])

app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", "dev-secret-change-me")
app.config["MAX_CONTENT_LENGTH"] = int(os.getenv("MAX_UPLOAD_MB", 300)) * 1024 * 1024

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
}

# Loading a big STL is the slow part, so keep the last few prepared meshes.
# The preview and each download then reuse the same mesh.
_MESH_CACHE: "OrderedDict[str, object]" = OrderedDict()
_MESH_CACHE_SIZE = int(os.getenv("MESH_CACHE_SIZE", 2))


def _prepared(stl_bytes: bytes, params: DrawingParams):
    key = hashlib.sha1(stl_bytes).hexdigest() + f"|{params.up_axis}|{params.model_rotation_deg}|{params.smoothing}"
    prep = _MESH_CACHE.get(key)
    if prep is None:
        prep = prepare_mesh(stl_bytes, params)
        _MESH_CACHE[key] = prep
        while len(_MESH_CACHE) > _MESH_CACHE_SIZE:
            _MESH_CACHE.popitem(last=False)
    else:
        _MESH_CACHE.move_to_end(key)
    return prep


def _clean_params(raw: dict) -> dict:
    out = {}
    for k, v in raw.items():
        try:
            if k in FLOAT_FIELDS:
                v = float(v)
            elif k in INT_FIELDS:
                v = int(float(v))
            elif k in BOOL_FIELDS:
                v = v.lower() in ("true", "1", "yes") if isinstance(v, str) else bool(v)
            elif k in CHOICE_FIELDS:
                v = str(v).lower()
                if v not in CHOICE_FIELDS[k]:
                    continue
            elif k in TEXT_FIELDS:
                v = " ".join("".join(c if c.isprintable() else " " for c in str(v)).split())[:TEXT_FIELDS[k]]
            else:
                continue
        except (ValueError, TypeError):
            continue
        if k in LIMITS:
            lo, hi = LIMITS[k]
            v = min(max(v, lo), hi)
        out[k] = v
    return out


@app.route("/")
def index():
    return render_template("index.html")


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
    except ValueError as e:
        raise ValueError(f"Invalid params JSON: {e}") from e
    return stl_bytes, DrawingParams.from_dict(_clean_params(raw))


def _answer(work):
    """Runs `work`, turning what goes wrong into a JSON error."""
    try:
        return work()
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app.logger.exception("Error generating patent drawing")
        return jsonify({"error": f"Failed to generate drawing: {e}"}), 500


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
        stl_bytes, params = _read_request()
        with _DRAWING:
            prep = _prepared(stl_bytes, params)
            data, mimetype, filename = generate(stl_bytes, params, prep=prep)
        resp = send_file(io.BytesIO(data), mimetype=mimetype, as_attachment=False, download_name=filename)
        resp.headers["X-Filename"] = filename
        resp.headers["X-Notes"] = json.dumps(prep.notes)      # what was done to a rough surface, if anything
        return resp
    return _answer(work)


# ── The web page: draw the sheets, show them, then check them ────────────────
#
# Finished drawings are kept in memory for a while, so that the sheets on screen, the
# PDF and the checks are all about one and the same file. This needs a single server
# process; with several, the page may be told that its drawing is gone.
_DRAWING = threading.Lock()         # matplotlib can only draw one thing at a time
_DRAWINGS: "OrderedDict[str, drawing_checks.Drawing]" = OrderedDict()
_DRAWINGS_KEPT = int(os.getenv("DRAWINGS_KEPT", 6))


@app.route("/api/drawings", methods=["POST"])
def new_drawing():
    """Takes the same form as /api/generate. Returns the sheets and the checks to ask for."""
    def work():
        stl_bytes, params = _read_request()
        with _DRAWING:
            prep = _prepared(stl_bytes, params)
            drawing = drawing_checks.Drawing(stl_bytes, params, prep, draw_sheets(prep, params))
            key = uuid.uuid4().hex
            _DRAWINGS[key] = drawing
            while len(_DRAWINGS) > _DRAWINGS_KEPT:
                _DRAWINGS.popitem(last=False)
        return jsonify({
            "id": key, "notes": prep.notes, "steps": drawing.steps(),
            "sheets": [f"/api/drawings/{key}/sheets/{i + 1}.png" for i in range(len(drawing.pictures))],
            "descriptions": figure_descriptions(params) if params.view_mode == "standard" else [],
        })
    return _answer(work)


def _drawing(key):
    drawing = _DRAWINGS.get(key)
    if drawing is None:
        abort(404)
    return drawing


@app.route("/api/drawings/<key>/sheets/<int:number>.png")
def drawing_sheet(key, number):
    pictures = _drawing(key).pictures
    if not 1 <= number <= len(pictures):
        abort(404)
    return send_file(io.BytesIO(pictures[number - 1]), mimetype="image/png", max_age=3600)


@app.route("/api/drawings/<key>/sheets.pdf")
def drawing_pdf(key):
    return send_file(io.BytesIO(_drawing(key).sheets.pdf), mimetype="application/pdf", download_name="patent_drawings.pdf")


@app.route("/api/drawings/<key>/checks/<step>")
def drawing_check(key, step):
    drawing = _drawing(key)
    if step not in drawing.steps():
        abort(404)
    return _answer(lambda: jsonify(drawing.check(step)))


@app.errorhandler(404)
def not_found(_e):
    return jsonify({"error": "This drawing is no longer in memory. Change a setting or drop the file in again to redraw it."}), 404


@app.errorhandler(413)
def too_large(_e):
    limit_mb = app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024)
    return jsonify({"error": f"The file is too large. The limit is {limit_mb} MB."}), 413


@app.route("/api/health")
def health():
    return jsonify({"status": "ok"})


if __name__ == "__main__":
    port = int(os.getenv("PORT", 5050))
    debug = os.getenv("FLASK_ENV", "development") == "development"
    print(f"Starting Patent Drawing Converter on http://localhost:{port}")
    app.run(host="0.0.0.0", port=port, debug=debug)
