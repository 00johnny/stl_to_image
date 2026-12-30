"""The pages for visitors and search engines, and who gets to see them."""

import re
import xml.etree.ElementTree as ET

import pytest

import app
import public_pages
import settings

URL = "https://drawings.example.com"


@pytest.fixture
def client(monkeypatch):
    def make(**env):
        monkeypatch.setattr(app, "SETTINGS", settings.read(env))
        return app.app.test_client()
    return make


def test_own_computer_opens_the_app_itself(client):
    c = client()
    for path in ("/", "/draw"):
        assert 'id="drop-zone"' in c.get(path).text
    assert "/questions" not in c.get("/").text
    for path in ("/questions", "/robots.txt", "/sitemap.xml"):
        assert c.get(path).status_code == 404


def test_every_page_can_be_listed(client):
    c = client(PUBLIC="1", SITE_URL=URL + "/")
    listed = [e.text for e in ET.fromstring(c.get("/sitemap.xml").data).iter("{http://www.sitemaps.org/schemas/sitemap/0.9}loc")]
    assert listed == [URL + p.path for p in public_pages.PAGES]
    for page in public_pages.PAGES:
        answer = c.get(page.path)
        assert answer.status_code == 200 and "X-Robots-Tag" not in answer.headers
        html = answer.text
        assert f'<link rel="canonical" href="{URL}{page.path}" />' in html
        assert html.count("<title>") == html.count("<h1>") == html.count('name="description"') == 1
        assert len(page.title) <= 70 and len(page.description) <= 170
        ids = set(re.findall(r'id="([^"]+)"', html))
        for link in re.findall(r'(?:href|src)="([/#][^"]*)"', html):
            path, _, spot = link.partition("#")
            target = c.get(path) if path else answer
            assert target.status_code == 200, link
            assert not spot or spot in (set(re.findall(r'id="([^"]+)"', target.text)) if path else ids), link
    robots = c.get("/robots.txt").text
    assert f"Sitemap: {URL}/sitemap.xml" in robots and "Disallow: /api/" in robots and "Disallow: /\n" not in robots


def test_not_listed_until_the_address_is_set(client):
    c = client(PUBLIC="1")
    assert c.get("/").headers["X-Robots-Tag"] == "noindex" and "canonical" not in c.get("/").text
    assert c.get("/sitemap.xml").status_code == 404
    assert c.get("/robots.txt").text == "User-agent: *\nDisallow: /api/\n"      # let in, or they never see the noindex


def test_drawings_are_never_listed_or_cached(client):
    c = client(PUBLIC="1", SITE_URL=URL)
    answer = c.get("/api/drawings/unknown/sheets.pdf")
    assert answer.headers["X-Robots-Tag"] == "noindex" and answer.headers["Cache-Control"] == "no-store"
    assert answer.status_code == 404 and "no longer in memory" in answer.get_json()["error"]
    assert "max-age" in c.get("/static/examples/cover.png").headers["Cache-Control"]


def test_wrong_address_gets_a_page(client):
    answer = client(PUBLIC="1", SITE_URL=URL).get("/nothing-here")
    assert answer.status_code == 404 and "There is no page here" in answer.text and "canonical" not in answer.text


@pytest.mark.parametrize("text", ["drawings.example.com", "ftp://example.com", "https://example.com/app", "https://"])
def test_unusable_address_is_refused(text):
    with pytest.raises(SystemExit, match="SITE_URL"):
        settings.read({"SITE_URL": text})


def test_pages_say_what_the_server_does(client):
    c = client(PUBLIC="1", KEEP_MINUTES="12", MAX_UPLOAD_MB="34")
    assert "removed 12 minutes after" in " ".join(c.get("/questions").text.split())
    assert "34 MB" in c.get("/questions").text and "34 MB" in c.get("/stl-to-patent-drawings").text
