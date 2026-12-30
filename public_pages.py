"""
public_pages.py — The pages around the app on a public server: what it is, how to use it,
common questions, and what search engines and AI assistants read to find them.

To add a page, write its template in templates/public/ and add it to PAGES. The menu, the
sitemap and the tests follow from there. When you change a page's text, change `updated`.
"""

from __future__ import annotations

from dataclasses import dataclass
from xml.sax.saxutils import escape

from flask import Response, g, render_template

from patent_drawing import DrawingParams, figure_descriptions


@dataclass(frozen=True)
class Page:
    path: str
    title: str              # in search results: about 60 characters fit
    description: str        # the same: about 155
    updated: str = ""
    menu: str = ""          # its name in the menu, if it is there
    template: str = ""


HOME = Page("/", "Turn an STL file into patent drawings | Patent Drawing Converter",
            "Upload an STL file and get black and white patent drawings of every side, on letter-size sheets, "
            "as PDF or SVG. For US design and utility patents.",
            "2026-12-30", "", "home.html")
GUIDE = Page("/stl-to-patent-drawings", "How to turn an STL file into patent drawings, step by step",
             "From CAD export to finished sheets: which views a US design or utility patent needs, shading, part numbers, "
             "and the drawing rules to check.",
             "2026-12-30", "Guide", "guide.html")
QUESTIONS = Page("/questions", "Patent drawings from an STL file: common questions",
                 "Will the patent office accept them? Is shading needed? How many views? What happens to my file? Short answers, with sources.",
                 "2026-12-30", "Questions", "questions.html")
DRAW = Page("/draw", "Draw your part | Patent Drawing Converter",
            "Choose an STL file and see the finished patent drawing sheets, with checks against the patent office's drawing rules.",
            "2026-12-30")
LOST = Page("", "Page not found | Patent Drawing Converter", "", template="lost.html")

PAGES = (HOME, GUIDE, QUESTIONS, DRAW)


def find(name: str) -> Page | None:
    return next((p for p in PAGES if p.path == "/" + name and p.template), None)


def show(page: Page, settings) -> str:
    return render_template(
        f"public/{page.template}", page=page, menu=[p for p in PAGES if p.menu], nonce=g.nonce, site_url=settings.site_url,
        max_mb=settings.max_upload_mb, keep_minutes=round(settings.keep_minutes),
        descriptions=figure_descriptions(DrawingParams(sheet_title="Control knob")))


def robots(settings) -> Response:
    """Everyone may read everything but the drawings. That includes the crawlers of AI assistants
    (OAI-SearchBot, Claude-SearchBot, PerplexityBot and so on): they need no line of their own.
    Without SITE_URL the answers say "noindex", which crawlers only see if they may come in."""
    lines = ["User-agent: *", "Disallow: /api/"]
    if settings.site_url:
        lines += ["", f"Sitemap: {settings.site_url}/sitemap.xml"]
    return Response("\n".join(lines) + "\n", mimetype="text/plain")


def sitemap(settings) -> Response:
    urls = "".join(f"  <url><loc>{escape(settings.site_url + p.path)}</loc><lastmod>{p.updated}</lastmod></url>\n" for p in PAGES)
    return Response('<?xml version="1.0" encoding="UTF-8"?>\n'
                    f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{urls}</urlset>\n', mimetype="application/xml")
