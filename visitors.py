"""
visitors.py — What the server remembers for its visitors, and how much each may ask of it.

Everything is in memory: no uploaded file or drawing is saved, and a restart clears it all.
"""

import ipaddress
import threading
import time
from collections import OrderedDict, deque


class Shelf:
    """Finished drawings, each a dict as made in workers.py plus the file under "stl"."""

    def __init__(self, settings):
        self.settings, self.lock, self.held = settings, threading.Lock(), OrderedDict()

    def put(self, key, stl, made):
        with self.lock:
            # Each change of a setting sends the same file again: keep it once.
            stl = next((d["stl"] for _, d in self.held.values() if d["stl"] == stl), stl)
            self.held[key] = time.monotonic(), {**made, "stl": stl}
            self._tidy()

    def get(self, key):
        with self.lock:
            self._tidy()
            if key not in self.held:
                return None
            self.held[key] = time.monotonic(), self.held[key][1]
            self.held.move_to_end(key)
            return self.held[key][1]

    def _size(self):
        files = {id(d["stl"]): len(d["stl"]) for _, d in self.held.values()}
        return sum(files.values()) + sum(len(d["packed"]) + len(d["pdf"]) + sum(map(len, d["pictures"])) for _, d in self.held.values())

    def _tidy(self):
        s, now = self.settings, time.monotonic()
        while self.held and (now - next(iter(self.held.values()))[0] > s.keep_minutes * 60 or len(self.held) > s.keep_drawings
                             or (len(self.held) > 1 and self._size() > s.keep_mb * 1024 * 1024)):
            self.held.popitem(last=False)

    def start_sweeping(self):
        """Forget old drawings on time even if nobody comes by."""
        def sweep():
            while True:
                time.sleep(20)
                with self.lock:
                    self._tidy()
        threading.Thread(target=sweep, daemon=True).start()


class TooMany(Exception):
    status = 429


class Turnstile:
    WINDOW = 600

    def __init__(self, settings):
        self.settings, self.lock, self.seen = settings, threading.Lock(), OrderedDict()

    @staticmethod
    def name(address):
        """One visitor per address. An IPv6 visitor has a whole /64 block to pick addresses from."""
        try:
            ip = ipaddress.ip_address(address or "")
        except ValueError:
            return "unknown"
        if ip.version == 4:
            return str(ip)
        return str(ip.ipv4_mapped or ipaddress.ip_network((ip, 64), strict=False))

    def count(self, visitor):
        """Counts one new drawing. Raises TooMany if there were too many lately."""
        limit, now = self.settings.drawings_per_10_min, time.monotonic()
        if not limit:
            return
        with self.lock:
            while self.seen and now - next(iter(self.seen.values()))[-1] > self.WINDOW:
                self.seen.popitem(last=False)
            times = self.seen.setdefault(visitor, deque())
            while times and now - times[0] > self.WINDOW:
                times.popleft()
            if len(times) >= limit:
                minutes = max(1, round((self.WINDOW - (now - times[0])) / 60))
                raise TooMany(f"That is {limit} drawings in 10 minutes, the most one visitor can make here. Try again in {minutes} min.")
            times.append(now)
            self.seen.move_to_end(visitor)
