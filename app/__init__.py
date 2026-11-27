import os
import sys
from pathlib import Path

def get_project_root():

    base = getattr(sys, '_MEIPASS', None)
    if base and os.path.isdir(os.path.join(base, "bin")):
        return Path(base)

    file_dir = Path(__file__).resolve().parent
    if (file_dir / "bin").exists():
        return file_dir

    dev_root = file_dir.parent
    if (dev_root / "bin").exists():
        return dev_root

    exe_dir = Path(sys.executable).resolve().parent
    if (exe_dir / "bin").exists():
        return exe_dir

    for path in sys.path:
        try:
            if path:
                p = Path(path).resolve()
                if p.is_dir() and (p / "bin").exists():
                    return p
        except Exception:
            continue

    try:
        main_file = getattr(sys.modules.get('__main__', None), '__file__', None)
        if main_file:
            main_dir = Path(main_file).resolve().parent
            if (main_dir / "bin").exists():
                return main_dir
    except Exception:
        pass

    return dev_root

def get_bin_dir():

    return get_project_root() / "bin"
