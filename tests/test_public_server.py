"""What keeps the server up and visitors' files private when anyone can reach it."""

import io
import json
import struct
import threading
import time

import numpy as np
import pytest

import app
import settings
import visitors
import workers
from readiness import parts

BRACKET = next(p for p in parts.MADE if p.name == "Bracket").load()


def heavy_stl(n=60_000):
    """Small file, endless work: many big triangles through each other, each covering the whole picture."""
    data = np.zeros(n, dtype=[("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
    data["v"] = np.random.default_rng(1).uniform(-1, 1, (n, 3, 3))
    return b"\0" * 80 + struct.pack("<I", n) + data.tobytes()


@pytest.fixture
def server(monkeypatch):
    """Switches the app to the public defaults, with changes. Returns a client."""
    pools = []

    def make(env=(), **changes):
        s = settings.read({"PUBLIC": "1", "WORKERS": "1", **dict(env)})
        for k, v in changes.items():
            setattr(s, k, v)
        pools.append(workers.Pool(s))
        for name, value in dict(SETTINGS=s, POOL=pools[-1], SHELF=visitors.Shelf(s), TURNSTILE=visitors.Turnstile(s)).items():
            monkeypatch.setattr(app, name, value)
        return app.app.test_client()

    yield make
    for p in pools:
        p.stop()


def draw(client, stl=BRACKET, where="/api/drawings", address="1.2.3.4", **params):
    form = {"stl_file": (io.BytesIO(stl), "part.stl"), "params": json.dumps({"view_mode": "single", **params})}
    return client.post(where, data=form, environ_base={"REMOTE_ADDR": address})


def test_endless_drawing_is_stopped_and_others_go_on(server):
    client = server(job_seconds=6)
    d = draw(client).get_json()
    start = time.monotonic()
    answer = draw(client, heavy_stl())
    assert answer.status_code == 400 and "too long" in answer.get_json()["error"]
    assert time.monotonic() - start < 15
    found = client.get(f"/api/drawings/{d['id']}/checks/figure-1")      # by a new worker, which has to be told about it
    assert found.status_code == 200 and {r["status"] for r in found.get_json()} == {"pass"}


def test_memory_hungry_drawing_is_stopped(server):
    client = server(worker_memory_mb=60)        # less than a worker needs to start with
    answer = draw(client)
    assert answer.status_code == 400 and "memory" in answer.get_json()["error"]


def test_a_worker_that_dies_is_replaced(server):
    client = server()
    assert draw(client).status_code == 200
    app.POOL.idle[0].process.kill()
    app.POOL.idle[0].process.join()
    assert draw(client).status_code == 400
    assert draw(client).status_code == 200


def test_visitors_are_limited_one_by_one(server):
    client = server(drawings_per_10_min=2)
    assert [draw(client, b"junk").status_code for _ in range(3)] == [400, 400, 429]
    assert draw(client, b"junk", address="5.6.7.8").status_code == 400
    name = visitors.Turnstile.name
    assert name("2001:db8::1") == name("2001:db8::ffff") != name("2001:db8:0:1::1")
    assert name("::ffff:1.2.3.4") == "1.2.3.4" and name(None) == "unknown"


def test_queue_is_limited_per_visitor_and_in_all(server):
    server(queue=1, queue_per_visitor=1)
    pool, answers = app.POOL, []
    pool.start()
    worker = pool.idle.pop()                    # everything has to wait
    ask = lambda who: answers.append(pool.run(who, "file", BRACKET, app.DrawingParams())[1])
    waiting = [threading.Thread(target=ask, args=(who,)) for who in "ab"]
    for t in waiting:
        t.start()
    while len(pool.inside) < 2:
        time.sleep(0.01)
    for who, status in (("a", 429), ("c", 503)):
        with pytest.raises(workers.Refused) as e:
            ask(who)
        assert e.value.status == status
    with pool.changed:
        pool.idle.append(worker)
        pool.changed.notify()
    for t in waiting:
        t.join(60)
    assert answers == ["image/png"] * 2 and not pool.inside


def test_drawings_are_forgotten(server):
    client = server(keep_minutes=0.03, keep_drawings=2)
    ids = [draw(client).get_json()["id"] for _ in range(3)]
    status = lambda i: client.get(f"/api/drawings/{i}/sheets.pdf").status_code
    assert status(ids[0]) == 404 and status(ids[2]) == 200
    assert len({id(d["stl"]) for _, d in app.SHELF.held.values()}) == 1       # the same file is held once
    time.sleep(2)
    assert status(ids[2]) == 404 and not app.SHELF.held

    memory = workers._Memory(5, 0.05)
    memory.put("a", 1)
    time.sleep(0.1)
    memory.sweep()
    assert not memory.held


def test_total_size_is_limited(server):
    server(keep_mb=1)
    made = dict(packed=b"x" * 600_000, pdf=b"", pictures=[])
    app.SHELF.put("a", b"1", made)
    app.SHELF.put("b", b"2", made)
    assert list(app.SHELF.held) == ["b"]


def test_page_and_answers_carry_protective_headers(server):
    client = server()
    page = client.get("/draw", base_url="https://drawings.example")
    policy, text = page.headers["Content-Security-Policy"], page.get_data(as_text=True)
    nonce = policy.split("'nonce-")[1].split("'")[0]
    assert text.count("<script") == text.count(f'<script nonce="{nonce}"') == 1 and " onsubmit=" not in text
    assert "30 minutes after" in text and "Strict-Transport-Security" in page.headers
    d = draw(client).get_json()
    for path in (d["sheets"][0], f"/api/drawings/{d['id']}/sheets.pdf"):
        assert client.get(path).headers["Cache-Control"] == "no-store"
    assert "Access-Control-Allow-Origin" not in draw(client).headers


def test_other_sites_and_unplanned_exposure_are_turned_away(server):
    client = server()
    assert client.post("/api/drawings", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    app.SETTINGS.public = False
    assert client.get("/", base_url="http://drawings.example").status_code == 403
    for host in ("localhost:5050", "127.0.0.1", "[::1]:5050"):
        assert client.get("/", base_url=f"http://{host}").status_code == 200


def test_odd_settings_do_no_harm(server):
    client = server()
    odd = '{"view_azimuth": NaN, "output_dpi": 1e999, "model_rotation_deg": Infinity, "fov_deg": -5, "views_per_sheet": -1}'
    form = {"stl_file": (io.BytesIO(BRACKET), "part.stl"), "params": odd}
    assert client.post("/api/generate", data=form).status_code == 200
    form = {"stl_file": (io.BytesIO(BRACKET), "part.stl"), "params": "[" * 100_000}
    assert client.post("/api/generate", data=form).status_code == 400
    huge = draw(client, where="/api/generate", image_width_inches=24, image_height_inches=24, output_dpi=600)
    assert huge.status_code == 400 and "too large" in huge.get_json()["error"]


def test_faults_are_logged_but_not_shown(server, monkeypatch, caplog):
    client = server()
    def fault(*a, **k):
        raise workers.Crashed("secret/path.py")
    monkeypatch.setattr(app.POOL, "run", fault)
    answer = draw(client)
    assert answer.status_code == 500 and "secret" not in answer.get_data(as_text=True) and "secret" in caplog.text


def test_which_defaults_apply():
    assert not settings.read({}).public and settings.read({}).host == "127.0.0.1"
    assert settings.read({"HOST": "0.0.0.0"}).public and settings.read({"HOST": "0.0.0.0"}).proxies == 0
    assert settings.read({"PUBLIC": "1"}).proxies == 1
    assert settings.read({"PUBLIC": "1", "MAX_UPLOAD_MB": "80"}).max_upload_mb == 80
    with pytest.raises(SystemExit):
        settings.read({"PORT": "abc"})
