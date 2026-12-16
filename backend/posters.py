"""Only these bundled assets may be published, regardless of stored metadata."""
import os
from pathlib import Path

DATA_DIR = Path(__file__).absolute().parent.parent / "data"
POSTERS = ("assets/sim-light.svg", "assets/sim-tide.svg")


def poster_file(value):
    if value not in POSTERS:
        return None
    path = DATA_DIR / value
    try:
        if path.resolve(strict=True) == path and path.is_file() and os.access(path, os.R_OK):
            return path
    except (OSError, RuntimeError):
        # An absent or inaccessible file (including a link loop) is not public.
        return None
    return None
