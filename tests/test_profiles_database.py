from pathlib import Path

import pytest

import profile_identity
from database import BackupDatabase
from profile_identity import (
    MARKER_FILENAME,
    normalize_subdirectory,
    resolve_profile_path,
    write_marker,
)


def test_sqlite_stores_profiles_backups_and_history(tmp_path: Path) -> None:
    database = BackupDatabase(tmp_path / "data" / "backup_manager.db")
    profile = database.create_profile(
        profile_id="profile-1",
        name="HD principal",
        target_path=str(tmp_path / "destino"),
        base_relative="destino",
        marker_id="marker-1",
    )
    assert profile["name"] == "HD principal"

    preset = database.create(
        profile_id=profile["id"],
        name="Documentos",
        sources=[str(tmp_path / "Documentos"), str(tmp_path / "Fotos")],
        destination_subdirectory="Arquivos pessoais",
        mode="update",
    )
    assert preset["sources"] == [str(tmp_path / "Documentos"), str(tmp_path / "Fotos")]
    assert preset["profile_name"] == "HD principal"

    database.mark_run(preset["id"], status="completed")
    history = database.history(profile_id=profile["id"])
    assert len(history) == 1
    assert history[0]["preset_name"] == "Documentos"
    assert history[0]["status"] == "completed"

    assert database.delete_profile(profile["id"])
    assert database.list() == []


def test_marker_finds_same_profile_at_another_mountpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    new_mount = tmp_path / "unidade-f"
    base = new_mount / "Backups"
    base.mkdir(parents=True)
    write_marker(base, marker_id="marker-2", profile_id="profile-2", profile_name="SSD")

    monkeypatch.setattr(
        profile_identity,
        "available_roots",
        lambda: [
            {
                "path": str(new_mount),
                "mounted": True,
                "group": "storage",
            }
        ],
    )
    profile = {
        "id": "profile-2",
        "name": "SSD",
        "target_path": str(tmp_path / "unidade-e" / "Backups"),
        "base_relative": "Backups",
        "marker_id": "marker-2",
    }

    assert resolve_profile_path(profile) == base.resolve()
    assert (base / MARKER_FILENAME).is_file()


def test_subdirectory_is_always_relative() -> None:
    assert normalize_subdirectory("Fotos/2026") == "Fotos/2026"
    assert normalize_subdirectory("") == ""
    with pytest.raises(ValueError):
        normalize_subdirectory("../fora")
    with pytest.raises(ValueError):
        normalize_subdirectory("C:/fora")


def test_stable_native_id_rejects_copied_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    destination = tmp_path / "destino"
    destination.mkdir()
    write_marker(destination, marker_id="marker-3", profile_id="profile-3", profile_name="Disco")
    monkeypatch.setattr(profile_identity, "_current_volume_id", lambda path: "uuid:outro-disco")

    profile = {
        "id": "profile-3",
        "name": "Disco",
        "target_path": str(destination),
        "base_relative": "",
        "marker_id": "marker-3",
        "volume_id": "uuid:disco-original",
    }
    assert resolve_profile_path(profile) is None
