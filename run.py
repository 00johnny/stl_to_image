#!/usr/bin/env python3
"""
run.py — Set up everything the web app needs, then start it.

Normally started through run.sh (Mac/Linux) or run.bat (Windows), which find a
suitable Python first. Uses only the standard library, because nothing else is
installed yet the first time it runs.
"""

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

MIN_PYTHON = (3, 9)
ROOT = Path(__file__).resolve().parent
VENV = ROOT / "venv"
VENV_PYTHON = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
REQUIREMENTS = ROOT / "requirements.txt"
# Holds the hash of the requirements.txt that was last installed successfully.
STAMP = VENV / ".requirements-installed"


def venv_works():
    """False if venv is missing, half-built, too old, or its Python is gone."""
    check = f"import sys, pip; sys.exit(sys.version_info < {MIN_PYTHON})"
    try:
        return subprocess.run(
            [str(VENV_PYTHON), "-c", check],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ).returncode == 0
    except OSError:
        return False


def ensure_venv():
    if venv_works():
        return
    if VENV.exists():
        print("The virtual environment is incomplete or unusable, rebuilding it...", flush=True)
    else:
        print("Creating virtual environment...", flush=True)
    if subprocess.run([sys.executable, "-m", "venv", "--clear", str(VENV)]).returncode != 0:
        version = f"{sys.version_info.major}.{sys.version_info.minor}"
        sys.exit(
            "ERROR: could not create the virtual environment (see above).\n"
            f"On Debian/Ubuntu, try: sudo apt install python{version}-venv"
        )


def ensure_requirements():
    wanted = hashlib.sha256(REQUIREMENTS.read_bytes()).hexdigest()
    if STAMP.exists() and STAMP.read_text().strip() == wanted:
        return
    print("Installing dependencies (the first time takes a minute or two)...", flush=True)
    pip = [str(VENV_PYTHON), "-m", "pip", "--disable-pip-version-check"]
    if subprocess.run(pip + ["install", "-r", str(REQUIREMENTS)]).returncode != 0:
        sys.exit("ERROR: installing the dependencies failed (see above).")
    STAMP.write_text(wanted)


def ensure_env_file():
    if not (ROOT / ".env").exists():
        print("Creating .env from .env.example...", flush=True)
        shutil.copyfile(ROOT / ".env.example", ROOT / ".env")


def start_app():
    command = [str(VENV_PYTHON), str(ROOT / "app.py")]
    if os.name != "nt":
        os.execv(command[0], command)
    # exec on Windows detaches from the console, so wait for the app instead.
    app = subprocess.Popen(command)
    while True:
        try:
            return app.wait()
        except KeyboardInterrupt:
            pass  # Ctrl+C reaches the app too; let it finish shutting down.


def main():
    if sys.version_info < MIN_PYTHON:
        sys.exit("ERROR: Python 3.9 or newer is required.")
    os.chdir(ROOT)
    ensure_venv()
    ensure_requirements()
    ensure_env_file()
    return start_app()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
