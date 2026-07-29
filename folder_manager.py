from __future__ import annotations

import os
from pathlib import Path


def create_directory(parent: Path, name: str) -> Path:
    """Cria uma única pasta dentro de um diretório já aberto no explorador."""
    clean_name = name.strip()
    if not parent.is_dir():
        raise ValueError("A pasta atual não é válida.")
    if not clean_name:
        raise ValueError("Informe o nome da nova pasta.")
    if len(clean_name) > 255:
        raise ValueError("O nome da pasta é muito longo.")
    if clean_name in {".", ".."} or "/" in clean_name or "\\" in clean_name:
        raise ValueError("Use apenas um nome de pasta, sem barras.")
    if not os.access(parent, os.W_OK):
        raise ValueError("Sem permissão para criar uma pasta neste local.")

    target = parent / clean_name
    try:
        target.mkdir()
    except FileExistsError as exc:
        raise ValueError("Já existe um arquivo ou uma pasta com esse nome.") from exc
    except OSError as exc:
        raise ValueError(f"Não foi possível criar a pasta: {exc}") from exc
    return target
