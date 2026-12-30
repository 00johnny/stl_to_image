"""
settings.py — What the server allows, read from the environment or .env.

There are two sets of defaults: generous ones for someone drawing on their own computer,
and strict ones for a server that strangers can reach. PUBLIC=1 picks the strict set, and
so does listening on anything but this computer. Every value can be set by itself.
"""

import os
from dataclasses import dataclass
from urllib.parse import urlsplit

import psutil

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


@dataclass
class Settings:
    public: bool
    host: str
    port: int
    proxies: int            # how many proxies of ours stand in front and say who the visitor is
    max_upload_mb: int
    job_seconds: float      # longest one drawing or check may take
    worker_memory_mb: int   # most memory one drawing process may use, 0 for no limit
    workers: int            # drawings worked on at the same time
    view_threads: int       # views of one drawing worked out side by side
    queue: int              # requests that may wait for a free worker
    queue_per_visitor: int  # requests one visitor may have waiting or running
    drawings_per_10_min: int    # new drawings and files per visitor, 0 for no limit
    keep_minutes: float     # a drawing is forgotten this long after it was last used
    keep_drawings: int
    keep_mb: int            # and sooner if all of them together need more memory than this
    site_url: str = ""      # where the public finds it, "https://drawings.example.com". Empty: search engines are kept out


def read(env=os.environ) -> Settings:
    def number(name, local, public_value, kind=int):
        text = (env.get(name) or "").strip()
        try:
            return kind(text) if text else (public_value if public else local)
        except ValueError:
            raise SystemExit(f"ERROR: {name} in .env has to be a number, not {text!r}.") from None

    host = (env.get("HOST") or "127.0.0.1").strip()
    public = (env.get("PUBLIC") or "").strip().lower() in ("1", "true", "yes", "on") or host not in LOCAL_HOSTS
    cores, memory_mb = os.cpu_count() or 1, psutil.virtual_memory().total // (1024 * 1024)
    # A public server shares out what it has: a 50 MB file may need 4 GB, a small one still 1 GB.
    workers = max(1, number("WORKERS", min(2, cores), min(2, cores, memory_mb // 6000)))
    worker_memory_mb = number("WORKER_MEMORY_MB", 0, min(4500, memory_mb * 7 // 10 // workers))
    return Settings(
        public=public, host=host, port=number("PORT", 5050, 5050),
        # Reached only from this computer and yet public: then a proxy must stand in front.
        proxies=number("PROXIES", 0, 1 if host in LOCAL_HOSTS else 0),
        max_upload_mb=number("MAX_UPLOAD_MB", 300, 50),
        job_seconds=number("JOB_SECONDS", 900, 120, float),
        worker_memory_mb=worker_memory_mb, workers=workers,
        view_threads=min(4, max(1, worker_memory_mb // 700)) if worker_memory_mb else 4,
        queue=number("QUEUE", 100, 16),
        queue_per_visitor=number("QUEUE_PER_VISITOR", 100, 6),
        drawings_per_10_min=number("DRAWINGS_PER_10_MIN", 0, 60),
        keep_minutes=number("KEEP_MINUTES", 240, 30, float),
        keep_drawings=number("KEEP_DRAWINGS", 12, 60),
        keep_mb=number("KEEP_MB", 2000, 1000),
        site_url=_address(env.get("SITE_URL") or ""),
    )


def _address(text: str) -> str:
    text = text.strip().rstrip("/")
    try:
        parts = urlsplit(text)
        good = parts.scheme in ("http", "https") and parts.hostname and text == f"{parts.scheme}://{parts.netloc}"
    except ValueError:
        good = False
    if text and not good:
        raise SystemExit(f"ERROR: SITE_URL in .env has to look like https://drawings.example.com, not {text!r}.")
    return text
