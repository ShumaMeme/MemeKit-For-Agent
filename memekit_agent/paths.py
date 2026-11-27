

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

def _nuitka():

    return globals().get("__compiled__")

def is_frozen() -> bool:

    return _nuitka() is not None or bool(getattr(sys, "frozen", False))

def _nuitka_exe() -> Path | None:
    c = _nuitka()
    if c is None:
        return None
    if getattr(c, "onefile", False):

        for s in (getattr(c, "original_argv0", ""), sys.argv[0] if sys.argv else ""):
            if s and os.path.isabs(s):
                return Path(s)

        for s in (getattr(c, "original_argv0", ""), sys.argv[0] if sys.argv else ""):
            found = shutil.which(s) if s else None
            if found:
                return Path(found)
        return None
    exe = getattr(c, "process_exe", "") or ""
    return Path(exe) if exe else None

def install_root() -> Path:

    env = os.environ.get("MEMEKIT_HOME")
    if env:
        return Path(env).expanduser().resolve()
    nk = _nuitka_exe()
    if nk:
        return nk.resolve().parent
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent

    return Path(__file__).resolve().parent.parent

def exe_path() -> Path | None:

    nk = _nuitka_exe()
    if nk:
        return nk
    if getattr(sys, "frozen", False):
        return Path(sys.executable)
    return None

def work_root() -> Path:

    env = os.environ.get("MEMEKIT_WORK")
    if env:
        p = Path(env).expanduser()
        p.mkdir(parents=True, exist_ok=True)
        return p
    for cand in (install_root() / "work", Path(tempfile.gettempdir()) / "memekit-work"):
        try:
            cand.mkdir(parents=True, exist_ok=True)
            probe = cand / ".w"
            probe.write_text("x", encoding="utf-8")
            probe.unlink()
            return cand
        except OSError:
            continue
    return Path(tempfile.gettempdir())

_PATCH_LOGIC = ("app", "logic", "boot_patch.py")

def project_dir() -> Path | None:

    env = os.environ.get("MEMEKIT_PROJECT")
    if env:
        p = Path(env).expanduser().resolve()
        return p if p.joinpath(*_PATCH_LOGIC).is_file() else None
    for base in (resource_root(), install_root(), install_root().parent):
        if base.joinpath(*_PATCH_LOGIC).is_file():
            return base
    return None

def resource_root() -> Path:

    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    c = _nuitka()
    if c is not None:
        rt = getattr(c, "python_runtime_dir", "")
        if rt:
            return Path(rt)
    return Path(__file__).resolve().parent
