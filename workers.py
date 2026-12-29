"""
workers.py — Draws and checks in separate processes, so that no file can take the server down.

A small STL can be built to need hours or all of the memory. Work on it can't be stopped from
within Python, but a process can be ended: each job has a time and a memory limit, and a worker
that goes over is replaced by a new one.

A worker remembers the last few drawings it worked on. If it doesn't know one, because it is new
or another worker made it, it asks for it. The server holds all drawings, workers can come and go.
"""

import copy
import hashlib
import multiprocessing
import os
import signal
import threading
import time
import traceback
from collections import OrderedDict

import psutil


class Refused(Exception):
    """The job was not done. The message is for the user, `status` is the HTTP status."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class Crashed(Exception):
    """A fault in the program. The message is for the log only."""


# ── In the worker process ─────────────────────────────────────────────────────

class _Memory:
    """The last few things used. Nothing stays longer than `seconds` after its last use."""

    def __init__(self, size, seconds):
        self.size, self.seconds, self.held = size, seconds, OrderedDict()

    def get(self, key):
        if key not in self.held:
            return None
        self.put(key, self.held[key][1])
        return self.held[key][1]

    def put(self, key, value):
        self.held[key] = (time.monotonic(), value)
        self.held.move_to_end(key)
        while len(self.held) > self.size:
            self.held.popitem(last=False)

    def sweep(self):
        while self.held and time.monotonic() - next(iter(self.held.values()))[0] > self.seconds:
            self.held.popitem(last=False)


class _Jobs:
    def __init__(self, keep_seconds):
        self.meshes, self.drawings = _Memory(2, keep_seconds), _Memory(3, keep_seconds)

    def _prepared(self, stl, params):
        from patent_drawing import prepare_mesh
        key = (hashlib.sha256(stl).digest(), params.up_axis, params.model_rotation_deg, params.smoothing)
        prep = self.meshes.get(key)
        if prep is None:
            prep = prepare_mesh(stl, params)
            self.meshes.put(key, prep)
        return prep

    def _known(self, key, saved):
        drawing = self.drawings.get(key)
        if drawing is None:
            if saved is None:
                raise KeyError(key)
            from drawing_checks import Drawing
            stl, packed = saved
            drawing = Drawing.unpacked(packed, stl, self._prepared)
            self.drawings.put(key, drawing)
        return drawing

    def _finished(self, key, drawing):
        from patent_drawing import figure_descriptions
        self.drawings.put(key, drawing)
        params = drawing.params
        return dict(
            packed=drawing.packed(), params=params, pictures=drawing.pictures, pdf=drawing.sheets.pdf,
            notes=drawing.prep.notes, steps=drawing.steps(), numbers=drawing.numbers(),
            descriptions=figure_descriptions(params) if params.view_mode == "standard" else [])

    def draw(self, saved, key, stl, params):
        import drawing_checks
        from patent_drawing import draw_sheets
        prep = self._prepared(stl, params)
        return self._finished(key, drawing_checks.Drawing(stl, params, prep, draw_sheets(prep, params)))

    def file(self, saved, stl, params):
        from patent_drawing import generate
        prep = self._prepared(stl, params)
        return (*generate(stl, params, prep=prep), prep.notes)

    def renumber(self, saved, old, key, params):
        return self._finished(key, self._known(old, saved).numbered(params))

    def spot(self, saved, key, params, sheet, x, y, text):
        here = copy.copy(self._known(key, saved))
        here.params = params
        return here.new_number(sheet, x, y, text)

    def check(self, saved, key, step):
        return self._known(key, saved).check(step)


def _serve(pipe, keep_seconds, view_threads):
    signal.signal(signal.SIGINT, signal.SIG_IGN)        # Ctrl+C is for the server, which then ends us
    if hasattr(os, "nice"):
        os.nice(5)                                      # the web page stays quick while drawings are made
    import drawing_checks  # noqa: F401  (slow to load, so do it before the first job)
    import patent_drawing
    patent_drawing.VIEW_THREADS = view_threads
    jobs = _Jobs(keep_seconds)
    pipe.send("ready")
    while True:
        try:
            if not pipe.poll(15):
                jobs.meshes.sweep()
                jobs.drawings.sweep()
                continue
            name, saved, args = pipe.recv()
        except EOFError:
            return                                      # the server is gone
        try:
            answer = "done", getattr(jobs, name)(saved, *args)
        except KeyError as e:
            answer = ("unknown", None) if saved is None and e.args == (args[0],) else ("crashed", traceback.format_exc())
        except ValueError as e:
            answer = "refused", str(e)
        except MemoryError:
            answer = "memory", None
        except Exception:
            answer = "crashed", traceback.format_exc()
        saved = args = None                             # don't hold on to a visitor's file while waiting
        try:
            pipe.send(answer)
        except (BrokenPipeError, ConnectionResetError):
            return
        answer = None


# ── In the server ─────────────────────────────────────────────────────────────

TOO_BIG = "This part needs more memory than the server allows. Try a file with fewer triangles."


class _Worker:
    def __init__(self, settings):
        context = multiprocessing.get_context("spawn")  # the same on every system, and safe beside threads
        self.pipe, theirs = context.Pipe()
        self.process = context.Process(target=_serve, args=(theirs, settings.keep_minutes * 60, settings.view_threads), daemon=True)
        self.process.start()
        theirs.close()
        self.ready, self.keys = False, OrderedDict()    # keys: drawings it probably remembers

    def answer(self, deadline, memory_mb):
        while not self.pipe.poll(0.1):
            if time.monotonic() > deadline:
                raise Refused("This part takes too long to draw here. Try a simpler file, or turn shading lines off.")
            try:
                if memory_mb and psutil.Process(self.process.pid).memory_info().rss > memory_mb * 1024 * 1024:
                    raise Refused(TOO_BIG)
            except psutil.Error:
                pass                                    # it has just ended: poll() reports that
        return self.pipe.recv()

    def end(self):
        self.process.kill()
        self.process.join(5)
        self.pipe.close()


class Pool:
    def __init__(self, settings):
        self.settings = settings
        self.changed = threading.Condition()
        self.idle, self.started = [], 0
        self.inside = {}                                # visitor -> requests waiting or running

    def start(self):
        """Get every worker going now, so that the first visitor need not wait for it."""
        with self.changed:
            while self.started < self.settings.workers:
                self.idle.append(_Worker(self.settings))
                self.started += 1

    def stop(self):
        with self.changed:
            for w in self.idle:
                w.end()
            self.idle, self.started = [], 0

    def run(self, visitor, name, *args, key=None, load=None):
        """Does one job. `key` is the drawing it is about; load() gives that drawing if the worker asks."""
        s = self.settings
        with self.changed:
            mine = self.inside.get(visitor, 0)
            if mine >= s.queue_per_visitor:
                raise Refused("You have several drawings under way already. Wait for one of them to finish.", 429)
            if sum(self.inside.values()) >= s.queue + s.workers:
                raise Refused("The server is busy. Try again in a minute.", 503)
            self.inside[visitor] = mine + 1
        try:
            worker = self._take(key)
            try:
                return self._work(worker, name, args, key, load)
            except _Fine as e:
                raise e.why from None
            except BaseException:
                worker = self._replace(worker)          # it is still at work, or its state is unknown
                raise
            finally:
                with self.changed:
                    if worker:
                        self.idle.append(worker)
                    self.changed.notify()
        finally:
            with self.changed:
                self.inside[visitor] -= 1
                if not self.inside[visitor]:
                    del self.inside[visitor]

    def _take(self, key):
        self.start()
        with self.changed:
            if not self.changed.wait_for(lambda: self.idle or not self.started, timeout=self.settings.job_seconds * 2) or not self.idle:
                raise Refused("The server is busy. Try again in a minute.", 503)
            i = next((i for i, w in enumerate(self.idle) if key in w.keys), -1)
            return self.idle.pop(i)

    def _replace(self, worker):
        worker.end()
        try:
            return _Worker(self.settings)
        except OSError:
            with self.changed:                          # no new one for now: the next job tries again
                self.started -= 1
            return None

    def _work(self, worker, name, args, key, load):
        s = self.settings
        try:
            if not worker.ready:
                worker.answer(time.monotonic() + 120, 0)
                worker.ready = True
            deadline = time.monotonic() + s.job_seconds
            worker.pipe.send((name, None, args))
            kind, value = worker.answer(deadline, s.worker_memory_mb)
            if kind == "unknown":
                worker.pipe.send((name, load(), args))
                kind, value = worker.answer(deadline, s.worker_memory_mb)
        except (EOFError, OSError):                     # the worker is gone: most likely the system ended it to save memory
            raise Refused(TOO_BIG) from None
        if kind == "memory":
            raise Refused(TOO_BIG)
        if kind == "refused":
            raise _Fine(Refused(value))
        if kind == "crashed":
            raise _Fine(Crashed(value))
        for k in [key, *(a for a in args[:2] if isinstance(a, str))]:
            if k:
                worker.keys[k] = None
        while len(worker.keys) > 6:
            worker.keys.popitem(last=False)
        return value


class _Fine(Exception):
    """The job failed but the worker is in order."""

    def __init__(self, why):
        super().__init__()
        self.why = why
