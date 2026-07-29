from __future__ import annotations

import os
import platform
from pathlib import Path


def application_data_directory() -> Path:
    """Retorna uma pasta persistente por usuário sem dependências externas.

    ``BACKUP_MANAGER_DATA_DIR`` permite usar uma pasta específica em testes ou
    em uma instalação portátil.
    """

    override = os.environ.get("BACKUP_MANAGER_DATA_DIR")
    if override:
        target = Path(os.path.expandvars(os.path.expanduser(override)))
    else:
        system = platform.system()
        if system == "Windows":
            base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
            target = Path(base) / "BackupManager" if base else Path.home() / "AppData" / "Local" / "BackupManager"
        elif system == "Darwin":
            target = Path.home() / "Library" / "Application Support" / "BackupManager"
        else:
            base = os.environ.get("XDG_DATA_HOME")
            target = Path(base) / "backup-manager" if base else Path.home() / ".local" / "share" / "backup-manager"

    target.mkdir(parents=True, exist_ok=True)
    return target.resolve()
