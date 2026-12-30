"""
in_browser.py — Runs the app inside a web page, on Pyodide.

The Flask app answers as it always does, without a network: worker.js hands each request of
the page to answer(). A browser has no processes and no threads for Python, so the two places
that use them are replaced here, and it is 32-bit, which NumPy has to be helped with.
"""

import sys
import types

# settings.py asks how much memory the server has, to share it out. Here it is all for one visitor.
sys.modules["psutil"] = types.SimpleNamespace(
    virtual_memory=lambda: types.SimpleNamespace(total=4 * 1024 ** 3), Error=OSError)

import numpy as np


def _short_counts(f, which):
    """Python in a browser is 32-bit, and NumPy then refuses 64-bit integers as counts and bins, large or not."""
    def inner(*args, **kwargs):
        args = list(args)
        if len(args) > which and getattr(args[which], "dtype", None) == np.int64:
            small = args[which].astype(np.intp)
            if not np.array_equal(small, args[which]):
                raise MemoryError
            args[which] = small
        return f(*args, **kwargs)
    return inner


np.repeat, np.bincount = _short_counts(np.repeat, 1), _short_counts(np.bincount, 0)

import patent_drawing
import workers


class OneByOne:
    """Stands in for ThreadPoolExecutor."""

    def __init__(self, workers=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    map = staticmethod(map)


class PoolOfOne:
    """Stands in for workers.Pool: does each job on the spot."""

    def __init__(self, settings):
        self.jobs = workers._Jobs(settings.keep_minutes * 60)

    def run(self, visitor, name, *args, key=None, load=None):
        job = getattr(self.jobs, name)
        try:
            try:
                return job(None, *args)
            except KeyError as e:
                if load is None or e.args != (args[0],):
                    raise
                return job(load(), *args)
        except ValueError as e:
            raise workers.Refused(str(e)) from None
        except MemoryError:
            raise workers.Refused("This part needs more memory than a browser allows. Try a file with fewer triangles.") from None


patent_drawing.ThreadPoolExecutor = OneByOne
workers.Pool = PoolOfOne

from app import app

client = app.test_client()


def answer(method, path, content_type, body):
    """One request of the page. Returns status, content type and body."""
    r = client.open(path, method=method, data=body.to_bytes(), content_type=content_type or None)
    return r.status_code, r.content_type, r.data
