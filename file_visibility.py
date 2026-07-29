from __future__ import annotations

import stat
from pathlib import Path


def is_hidden_path(path: Path) -> bool:
    """Return True when *path* is hidden according to the host platform.

    Unix-like systems primarily use a leading dot. Windows exposes a hidden
    file attribute, while macOS/BSD can also expose UF_HIDDEN through st_flags.
    Errors reading metadata are treated as non-hidden; the normal browser
    access checks will decide whether the item can be listed.
    """
    if path.name.startswith(".") and path.name not in {".", ".."}:
        return True

    try:
        metadata = path.stat()
    except (OSError, ValueError):
        return False

    file_attributes = getattr(metadata, "st_file_attributes", 0)
    hidden_attribute = getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 0)
    if hidden_attribute and file_attributes & hidden_attribute:
        return True

    file_flags = getattr(metadata, "st_flags", 0)
    hidden_flag = getattr(stat, "UF_HIDDEN", 0)
    return bool(hidden_flag and file_flags & hidden_flag)
