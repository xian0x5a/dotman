from __future__ import annotations

import os
from pathlib import Path


def real_path(path: Path) -> Path:
    """Path.resolve() without its Python 3.12 RuntimeError on a link loop.

    os.path.realpath() follows links the same way, but leaves a link loop in
    the result instead of raising; Python 3.13 resolve() does the same, so
    the read or check that follows reports the loop with its path named.
    """
    return Path(os.path.realpath(path))
