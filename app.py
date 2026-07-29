from __future__ import annotations

import logging
import os
import platform
import threading
import uuid
import webbrowser
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, render_template, request

from app_paths import application_data_directory
from batch_manager import BATCH_TERMINAL_STATUSES, BackupBatch, BatchRegistry
from backup_validation import (
    clean_text,
    normalize_existing_path,
    path_available,
    prepare_preset,
    validate_preset_payload,
)
from database import BackupDatabase
from file_visibility import is_hidden_path
from folder_manager import create_directory
from profile_identity import (
    backup_destination,
    inspect_destination,
    normalize_subdirectory,
    profile_status,
    resolve_profile_path,
    validate_profile_name,
    write_marker,
)
from storage_locations import available_roots, path_storage_status

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = application_data_directory()

app = Flask(__name__)
logging.getLogger("werkzeug").setLevel(logging.WARNING)
app.config["JSON_SORT_KEYS"] = False

presets = BackupDatabase(DATA_DIR / "backup_manager.db")
batches = BatchRegistry()
batch_start_lock = threading.Lock()


def _profile_with_status(profile: dict[str, Any]) -> dict[str, Any]:
    item = dict(profile)
    item.update(profile_status(item))
    return item


def _validated_backup_payload(payload: dict[str, Any]) -> tuple[str, str, list[str], str, str]:
    profile_id = clean_text(payload.get("profile_id"))
    if not profile_id:
        raise ValueError("Selecione um perfil.")
    profile = presets.get_profile(profile_id)
    if not profile:
        raise ValueError("O perfil selecionado não existe.")

    subdirectory = normalize_subdirectory(payload.get("destination_subdirectory"))
    destination = backup_destination(profile, subdirectory, create=True)
    name, sources, _, mode = validate_preset_payload(
        {
            "name": payload.get("name"),
            "sources": payload.get("sources"),
            "destination": str(destination),
            "mode": payload.get("mode"),
        }
    )
    # Executa todas as validações de sobreposição e permissões antes de salvar.
    prepare_preset(
        {
            "name": name,
            "sources": sources,
            "destination": str(destination),
            "mode": mode,
        }
    )
    return profile_id, name, sources, subdirectory, mode


def _prepare_database_preset(preset: dict[str, Any]):
    profile = presets.get_profile(str(preset.get("profile_id") or ""))
    if not profile:
        raise ValueError("O perfil deste backup não foi encontrado.")
    destination = backup_destination(
        profile,
        str(preset.get("destination_subdirectory") or ""),
        create=True,
    )
    prepared = dict(preset)
    prepared["destination"] = str(destination)
    return prepare_preset(prepared)


def start_batch(preset_ids: list[str]) -> BackupBatch:
    active = batches.active()
    if active:
        raise ValueError("Já existe uma execução em andamento. Aguarde ou cancele a fila atual.")

    batch = BackupBatch(
        batch_id=uuid.uuid4().hex,
        preset_ids=preset_ids,
        load_preset=presets.get,
        prepare_preset=_prepare_database_preset,
        mark_preset_run=presets.mark_run,
    )
    batches.add(batch)
    threading.Thread(
        target=batch.run,
        name=f"backup-batch-{batch.batch_id[:8]}",
        daemon=True,
    ).start()
    return batch


@app.get("/")
def index():
    return render_template(
        "index.html",
        system=platform.system(),
        user_name=Path.home().name,
    )


@app.get("/api/system")
def system_info():
    return jsonify(
        {
            "platform": platform.system(),
            "database_path": str(presets.file_path),
        }
    )


@app.get("/api/roots")
def roots():
    return jsonify({"roots": available_roots(), "platform": platform.system()})


@app.get("/api/browse")
def browse():
    try:
        original = normalize_existing_path(request.args.get("path", str(Path.home())))
        selected_path: str | None = None
        path = original
        if original.is_file():
            selected_path = str(original)
            path = original.parent
        if not path.is_dir():
            raise ValueError("O caminho selecionado não é uma pasta.")

        show_hidden = clean_text(request.args.get("show_hidden")).casefold() in {
            "1", "true", "yes", "on"
        }
        entries: list[dict[str, Any]] = []
        hidden_count = 0
        try:
            discovered = list(path.iterdir())
            children: list[Path] = []
            for item in discovered:
                if not show_hidden and is_hidden_path(item):
                    hidden_count += 1
                    continue
                children.append(item)
            children.sort(key=lambda item: (not item.is_dir(), item.name.casefold()))
        except PermissionError as exc:
            raise ValueError("Sem permissão para acessar esta pasta.") from exc
        except OSError as exc:
            raise ValueError(f"Não foi possível abrir esta pasta: {exc}") from exc

        for item in children:
            try:
                is_dir = item.is_dir()
                is_file = item.is_file()
                if not is_dir and not is_file:
                    continue
                size = item.stat().st_size if is_file else None
                writable = os.access(item, os.W_OK) if is_dir else None
            except (PermissionError, OSError):
                continue

            entries.append(
                {
                    "name": item.name,
                    "path": str(item),
                    "type": "directory" if is_dir else "file",
                    "size": size,
                    "writable": writable,
                }
            )

        parent = str(path.parent) if path.parent != path else None
        storage = path_storage_status(path)
        return jsonify(
            {
                "current": str(path),
                "parent": parent,
                "selected_path": selected_path,
                "entries": entries,
                "hidden_count": hidden_count,
                "show_hidden": show_hidden,
                "writable": storage["writable"],
                "storage": storage,
            }
        )
    except ValueError as exc:
        message = str(exc)
        raw_path = clean_text(request.args.get("path"))
        if platform.system() == "Linux" and raw_path.startswith(("/media/", "/run/media/", "/mnt/")):
            message += " O disco pode estar desmontado. Abra-o no gerenciador de arquivos e atualize os discos."
        return jsonify({"error": message}), 400


@app.post("/api/folders")
def create_folder():
    payload = request.get_json(silent=True) or {}
    try:
        parent = normalize_existing_path(clean_text(payload.get("parent")))
        name = clean_text(payload.get("name"))
        target = create_directory(parent, name)
        return jsonify({"name": target.name, "path": str(target)}), 201
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


# Perfis ---------------------------------------------------------------------
@app.get("/api/profiles")
def list_profiles():
    return jsonify({"profiles": [_profile_with_status(item) for item in presets.list_profiles()]})


@app.post("/api/profiles")
def create_profile():
    payload = request.get_json(silent=True) or {}
    try:
        name = validate_profile_name(payload.get("name"))
        info = inspect_destination(clean_text(payload.get("destination")))
        profile_id = uuid.uuid4().hex
        marker_id = uuid.uuid4().hex
        target = Path(info["target_path"])
        write_marker(
            target,
            marker_id=marker_id,
            profile_id=profile_id,
            profile_name=name,
        )
        profile = presets.create_profile(
            profile_id=profile_id,
            name=name,
            target_path=info["target_path"],
            base_relative=info["base_relative"],
            marker_id=marker_id,
            volume_id=info["volume_id"],
            volume_label=info["volume_label"],
            filesystem=info["filesystem"],
        )
        return jsonify(_profile_with_status(profile)), 201
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.put("/api/profiles/<profile_id>")
def update_profile(profile_id: str):
    payload = request.get_json(silent=True) or {}
    existing = presets.get_profile(profile_id)
    if not existing:
        return jsonify({"error": "Perfil não encontrado."}), 404
    try:
        name = validate_profile_name(payload.get("name"))
        info = inspect_destination(clean_text(payload.get("destination")))
        target = Path(info["target_path"])
        write_marker(
            target,
            marker_id=str(existing["marker_id"]),
            profile_id=profile_id,
            profile_name=name,
        )
        profile = presets.update_profile(
            profile_id,
            name=name,
            target_path=info["target_path"],
            base_relative=info["base_relative"],
            volume_id=info["volume_id"],
            volume_label=info["volume_label"],
            filesystem=info["filesystem"],
        )
        return jsonify(_profile_with_status(profile))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.delete("/api/profiles/<profile_id>")
def delete_profile(profile_id: str):
    if batches.active():
        return jsonify({"error": "Não é possível excluir perfis durante uma execução."}), 400
    if not presets.delete_profile(profile_id):
        return jsonify({"error": "Perfil não encontrado."}), 404
    return "", 204


# Backups --------------------------------------------------------------------
@app.get("/api/presets")
def list_presets():
    profile_id = clean_text(request.args.get("profile_id")) or None
    items = presets.list(profile_id=profile_id)
    profile_cache: dict[str, dict[str, Any] | None] = {}
    for item in items:
        sources = item.get("sources") or ([item.get("source")] if item.get("source") else [])
        availability = [path_available(source) for source in sources]
        item["sources"] = sources
        item["source"] = sources[0] if sources else ""
        item["source_availability"] = availability
        item["source_available"] = bool(sources) and all(availability)
        item["unavailable_sources"] = sum(1 for available in availability if not available)

        item_profile_id = str(item.get("profile_id") or "")
        if item_profile_id not in profile_cache:
            profile_cache[item_profile_id] = presets.get_profile(item_profile_id)
        profile = profile_cache[item_profile_id]
        destination = None
        if profile:
            try:
                destination = backup_destination(
                    profile,
                    str(item.get("destination_subdirectory") or ""),
                    create=False,
                )
            except ValueError:
                destination = None
        item["destination"] = str(destination) if destination else ""
        item["destination_available"] = bool(destination and destination.is_dir())
        item["destination_writable"] = bool(destination and os.access(destination, os.W_OK))
        item["profile_available"] = bool(resolve_profile_path(profile)) if profile else False
    return jsonify({"presets": items})


@app.post("/api/presets")
def create_preset():
    payload = request.get_json(silent=True) or {}
    try:
        profile_id, name, sources, subdirectory, mode = _validated_backup_payload(payload)
        preset = presets.create(
            profile_id=profile_id,
            name=name,
            sources=sources,
            destination_subdirectory=subdirectory,
            mode=mode,
        )
        return jsonify(preset), 201
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.put("/api/presets/<preset_id>")
def update_preset(preset_id: str):
    payload = request.get_json(silent=True) or {}
    try:
        profile_id, name, sources, subdirectory, mode = _validated_backup_payload(payload)
        preset = presets.update(
            preset_id,
            profile_id=profile_id,
            name=name,
            sources=sources,
            destination_subdirectory=subdirectory,
            mode=mode,
        )
        if not preset:
            return jsonify({"error": "Backup salvo não encontrado."}), 404
        return jsonify(preset)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.post("/api/presets/<preset_id>/duplicate")
def duplicate_preset(preset_id: str):
    preset = presets.duplicate(preset_id)
    if not preset:
        return jsonify({"error": "Backup salvo não encontrado."}), 404
    return jsonify(preset), 201


@app.delete("/api/presets/<preset_id>")
def delete_preset(preset_id: str):
    if not presets.delete(preset_id):
        return jsonify({"error": "Backup salvo não encontrado."}), 404
    return "", 204


@app.get("/api/history")
def history():
    profile_id = clean_text(request.args.get("profile_id")) or None
    try:
        limit = int(request.args.get("limit", "30"))
    except ValueError:
        limit = 30
    return jsonify({"runs": presets.history(profile_id=profile_id, limit=limit)})


# Execuções ------------------------------------------------------------------
@app.post("/api/batches")
def create_batch():
    payload = request.get_json(silent=True) or {}
    raw_ids = payload.get("preset_ids") or []
    if not isinstance(raw_ids, list):
        return jsonify({"error": "Lista de backups inválida."}), 400

    preset_ids: list[str] = []
    for raw_id in raw_ids:
        preset_id = clean_text(raw_id)
        if preset_id and preset_id not in preset_ids:
            preset_ids.append(preset_id)

    if not preset_ids:
        return jsonify({"error": "Selecione pelo menos um backup para executar."}), 400
    if len(preset_ids) > 200:
        return jsonify({"error": "A fila pode conter no máximo 200 backups."}), 400

    known_ids = {item.get("id") for item in presets.list() if item.get("id")}
    if any(preset_id not in known_ids for preset_id in preset_ids):
        return jsonify({"error": "Um ou mais backups selecionados não foram encontrados."}), 404

    try:
        with batch_start_lock:
            if batches.active():
                raise ValueError("Já existe uma execução em andamento. Aguarde ou cancele a fila atual.")
            batch = start_batch(preset_ids)
        return jsonify({"batch_id": batch.batch_id}), 201
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.get("/api/batches/active")
def get_active_batch():
    batch = batches.active()
    return jsonify({"batch": batch.snapshot() if batch else None})


@app.get("/api/batches/<batch_id>")
def get_batch(batch_id: str):
    batch = batches.get(batch_id)
    if not batch:
        return jsonify({"error": "Execução não encontrada."}), 404
    return jsonify(batch.snapshot())


@app.post("/api/batches/<batch_id>/cancel")
def cancel_batch(batch_id: str):
    batch = batches.get(batch_id)
    if not batch:
        return jsonify({"error": "Execução não encontrada."}), 404
    if batch.status in BATCH_TERMINAL_STATUSES:
        return jsonify({"message": "A execução já foi finalizada."})
    batch.cancel()
    return jsonify({"message": "Cancelamento solicitado."})


if __name__ == "__main__":
    if os.environ.get("BACKUP_NO_BROWSER") != "1":
        threading.Timer(0.9, lambda: webbrowser.open("http://127.0.0.1:5000")).start()
    app.run(host="127.0.0.1", port=5000, debug=False, threaded=True)
