from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from backup_manager import backup_target_root, source_backup_name


def clean_text(value: Any) -> str:
    return "" if value is None else str(value).strip()


_PERCENT_VARIABLE = re.compile(r"%([^%]+)%")


def expand_path(raw_path: str) -> str:
    """Expande atalhos de usuário e variáveis de ambiente sem alterar o preset.

    Aceita ``~``, a sintaxe Windows ``%VAR%`` e as sintaxes POSIX
    ``$VAR`` e ``${VAR}``, independentemente do sistema em que os testes são
    executados. Variáveis não definidas permanecem no texto e falham depois na
    validação normal de existência do caminho.
    """
    value = clean_text(raw_path)

    def replace_percent(match: re.Match[str]) -> str:
        variable_name = match.group(1)
        variable_value = os.environ.get(variable_name)
        if variable_value is None:
            # Variáveis do Windows não diferenciam maiúsculas de minúsculas.
            wanted = variable_name.casefold()
            variable_value = next(
                (item for key, item in os.environ.items() if key.casefold() == wanted),
                None,
            )
        return variable_value if variable_value is not None else match.group(0)

    expanded = _PERCENT_VARIABLE.sub(replace_percent, value)
    expanded = os.path.expandvars(expanded)
    expanded = os.path.expanduser(expanded)
    return expanded


def normalize_existing_path(raw_path: str) -> Path:
    if not clean_text(raw_path):
        raise ValueError("Caminho não informado.")
    try:
        return Path(expand_path(raw_path)).resolve(strict=True)
    except FileNotFoundError as exc:
        raise ValueError("O caminho informado não existe ou não está disponível.") from exc
    except OSError as exc:
        raise ValueError(f"Não foi possível acessar o caminho informado: {exc}") from exc


def is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def payload_sources(payload: dict[str, Any]) -> list[str]:
    raw_sources = payload.get("sources")
    if isinstance(raw_sources, list):
        values = [clean_text(value) for value in raw_sources]
    else:
        legacy_source = clean_text(payload.get("source"))
        values = [legacy_source] if legacy_source else []
    return [value for value in values if value]


def source_identity(raw_path: str) -> str:
    expanded = expand_path(raw_path)
    try:
        expanded = str(Path(expanded).resolve(strict=False))
    except OSError:
        expanded = os.path.abspath(expanded)
    return os.path.normcase(os.path.normpath(expanded))


def validate_preset_payload(payload: dict[str, Any]) -> tuple[str, list[str], str, str]:
    name = clean_text(payload.get("name"))
    sources = payload_sources(payload)
    destination = clean_text(payload.get("destination"))
    mode = clean_text(payload.get("mode")) or "update"

    if not name:
        raise ValueError("Informe um nome para o backup.")
    if len(name) > 80:
        raise ValueError("O nome deve ter no máximo 80 caracteres.")
    if not sources:
        raise ValueError("Adicione pelo menos uma origem.")
    if len(sources) > 30:
        raise ValueError("Cada backup pode ter no máximo 30 origens.")
    if not destination:
        raise ValueError("Informe a pasta de destino.")
    if mode not in {"overwrite", "skip", "update"}:
        raise ValueError("Modo de cópia inválido.")

    identities = [source_identity(source) for source in sources]
    if len(set(identities)) != len(identities):
        raise ValueError("A mesma origem foi adicionada mais de uma vez.")

    return name, sources, destination, mode


def path_available(raw_path: str, *, directory: bool = False) -> bool:
    try:
        path = Path(expand_path(raw_path))
        return path.is_dir() if directory else path.exists()
    except OSError:
        return False


def validate_source_for_destination(source: Path, destination: Path) -> None:
    if not (source.is_file() or source.is_dir()):
        raise ValueError(f"A origem não é um arquivo ou pasta válido: {source}")
    if source == destination:
        raise ValueError("Uma origem não pode ser igual ao destino.")
    if source.is_dir() and is_relative_to(destination, source):
        raise ValueError(f"O destino não pode ficar dentro da origem: {source}")
    if source.is_dir() and backup_target_root(source, destination).resolve() == source:
        raise ValueError(f"A pasta de backup coincidiria com a própria origem: {source}")
    if source.is_file() and (destination / source.name).resolve() == source:
        raise ValueError(f"O arquivo já está na pasta de destino escolhida: {source.name}")
    if not os.access(source, os.R_OK):
        raise ValueError(f"Sem permissão de leitura na origem: {source}")


def prepare_preset(preset: dict[str, Any]) -> tuple[list[Path], Path, str]:
    _, raw_sources, raw_destination, mode = validate_preset_payload(preset)
    destination = normalize_existing_path(raw_destination)
    if not destination.is_dir():
        raise ValueError("O destino precisa ser uma pasta.")
    if not os.access(destination, os.W_OK):
        raise ValueError("Sem permissão de gravação no destino.")

    sources = [normalize_existing_path(raw_source) for raw_source in raw_sources]
    for source in sources:
        validate_source_for_destination(source, destination)

    # Evita copiar a mesma árvore duas vezes, como Usuário + Usuário/Desktop.
    for index, source in enumerate(sources):
        for other in sources[index + 1:]:
            if source.is_dir() and is_relative_to(other, source):
                raise ValueError(f"As origens se sobrepõem: {source} contém {other}.")
            if other.is_dir() and is_relative_to(source, other):
                raise ValueError(f"As origens se sobrepõem: {other} contém {source}.")

    # Todas as origens ficam como itens irmãos no destino. Nomes iguais colidiriam.
    target_names: dict[str, Path] = {}
    for source in sources:
        target_name = source.name if source.is_file() else source_backup_name(source)
        key = target_name.casefold()
        if key in target_names:
            raise ValueError(
                f"As origens {target_names[key]} e {source} gerariam o mesmo nome “{target_name}” no destino."
            )

        target = destination / target_name
        if source.is_dir() and target.exists() and not target.is_dir():
            raise ValueError(
                f"Não é possível criar a pasta “{target_name}”: já existe um arquivo com esse nome no destino."
            )
        if source.is_file() and target.exists() and not target.is_file():
            raise ValueError(
                f"Não é possível copiar o arquivo “{target_name}”: já existe uma pasta com esse nome no destino."
            )
        target_names[key] = source

    return sources, destination, mode
