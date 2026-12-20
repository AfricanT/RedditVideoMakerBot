import re
import shutil
from pathlib import Path


def cleanup(reddit_id: str) -> int:
    """Remove only the current render's temporary folder."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", reddit_id):
        raise ValueError("Invalid render ID")
    directory = Path("assets/temp") / reddit_id
    if not directory.is_dir():
        return 0
    shutil.rmtree(directory)
    return 1
