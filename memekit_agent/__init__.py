

import sys

from .paths import project_dir

__version__ = "5.2.0"

_pd = project_dir()
if _pd and str(_pd) not in sys.path:
    sys.path.insert(0, str(_pd))
