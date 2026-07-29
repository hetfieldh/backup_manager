from pathlib import Path

from backup_manager import BackupJob
from preset_store import PresetStore


def test_update_mode_copies_then_skips_unchanged(tmp_path: Path) -> None:
    source = tmp_path / "origem"
    destination = tmp_path / "destino"
    source.mkdir()
    destination.mkdir()
    (source / "arquivo.txt").write_text("conteúdo", encoding="utf-8")
    (source / "subpasta").mkdir()
    (source / "subpasta" / "dados.bin").write_bytes(b"x" * 4096)
    (source / "vazia").mkdir()

    first = BackupJob("job-1", source, destination, "update")
    first.run()
    assert first.status == "completed"
    assert first.copied_files == 2
    assert (destination / "origem" / "arquivo.txt").read_text(
        encoding="utf-8"
    ) == "conteúdo"
    assert (destination / "origem" / "vazia").is_dir()

    second = BackupJob("job-2", source, destination, "update")
    second.run()
    assert second.status == "completed"
    assert second.skipped_files == 2
    assert second.transferred_bytes == 0
    assert second.snapshot()["percent"] == 100.0


def test_overwrite_replaces_existing_file(tmp_path: Path) -> None:
    source = tmp_path / "origem"
    destination = tmp_path / "destino"
    source.mkdir()
    destination.mkdir()
    (source / "arquivo.txt").write_text("novo", encoding="utf-8")
    target_root = destination / "origem"
    target_root.mkdir()
    (target_root / "arquivo.txt").write_text("antigo", encoding="utf-8")

    job = BackupJob("job-3", source, destination, "overwrite")
    job.run()

    assert job.status == "completed"
    assert job.copied_files == 1
    assert (target_root / "arquivo.txt").read_text(encoding="utf-8") == "novo"


def test_preset_records_final_status(tmp_path: Path) -> None:
    store = PresetStore(tmp_path / "data" / "presets.json")
    preset = store.create(
        name="Documentos",
        source="/origem",
        destination="/destino",
        mode="update",
    )

    store.mark_run(preset["id"], status="completed")
    saved = store.get(preset["id"])

    assert saved is not None
    assert saved["last_status"] == "completed"
    assert saved["last_run_at"]


def test_file_failure_does_not_stop_remaining_copies(tmp_path: Path) -> None:
    source = tmp_path / "origem"
    destination = tmp_path / "destino"
    source.mkdir()
    destination.mkdir()
    (source / "falha.txt").write_text("não copiar", encoding="utf-8")
    (source / "ok.txt").write_text("copiar", encoding="utf-8")

    class PartiallyFailingJob(BackupJob):
        def _copy_file(self, source_file: Path, target: Path) -> None:
            if source_file.name == "falha.txt":
                raise PermissionError("arquivo bloqueado")
            super()._copy_file(source_file, target)

    job = PartiallyFailingJob("job-4", source, destination, "update")
    job.run()

    assert job.status == "completed_with_errors"
    assert job.failed_files == 1
    assert job.copied_files == 1
    assert (destination / "origem" / "ok.txt").exists()


def test_cancel_before_copy_does_not_create_backup(tmp_path: Path) -> None:
    source = tmp_path / "origem"
    destination = tmp_path / "destino"
    source.mkdir()
    destination.mkdir()
    (source / "arquivo.txt").write_text("conteúdo", encoding="utf-8")

    job = BackupJob("job-5", source, destination, "update")
    job.cancel()
    job.run()

    assert job.status == "cancelled"
    assert not (destination / "origem" / "arquivo.txt").exists()


def test_backup_target_root_uses_source_folder_name(tmp_path: Path) -> None:
    from backup_manager import backup_target_root

    source = tmp_path / "origem"
    destination = tmp_path / "destino"
    source.mkdir()
    destination.mkdir()

    assert backup_target_root(source, destination) == destination / "origem"


def test_batch_runs_multiple_presets_in_sequence(tmp_path: Path) -> None:
    from batch_manager import BackupBatch

    store = PresetStore(tmp_path / "data" / "presets.json")
    destination = tmp_path / "destino"
    destination.mkdir()

    source_a = tmp_path / "origem_a"
    source_b = tmp_path / "origem_b"
    source_a.mkdir()
    source_b.mkdir()
    (source_a / "a.txt").write_text("A", encoding="utf-8")
    (source_b / "b.txt").write_text("B", encoding="utf-8")

    preset_a = store.create(
        name="Backup A",
        source=str(source_a),
        destination=str(destination),
        mode="update",
    )
    preset_b = store.create(
        name="Backup B",
        source=str(source_b),
        destination=str(destination),
        mode="update",
    )

    def prepare(preset: dict) -> tuple[Path, Path, str]:
        return Path(preset["source"]), Path(preset["destination"]), preset["mode"]

    batch = BackupBatch(
        batch_id="batch-1",
        preset_ids=[preset_a["id"], preset_b["id"]],
        load_preset=store.get,
        prepare_preset=prepare,
        mark_preset_run=store.mark_run,
    )
    batch.run()

    snapshot = batch.snapshot()
    assert batch.status == "completed"
    assert snapshot["processed_backups"] == 2
    assert snapshot["successful_backups"] == 2
    assert snapshot["percent"] == 100.0
    assert (destination / "origem_a" / "a.txt").read_text(encoding="utf-8") == "A"
    assert (destination / "origem_b" / "b.txt").read_text(encoding="utf-8") == "B"


def test_batch_continues_after_invalid_preset(tmp_path: Path) -> None:
    from batch_manager import BackupBatch

    store = PresetStore(tmp_path / "data" / "presets.json")
    destination = tmp_path / "destino"
    destination.mkdir()
    valid_source = tmp_path / "origem_valida"
    valid_source.mkdir()
    (valid_source / "ok.txt").write_text("ok", encoding="utf-8")

    invalid = store.create(
        name="Indisponível",
        source=str(tmp_path / "nao_existe"),
        destination=str(destination),
        mode="update",
    )
    valid = store.create(
        name="Válido",
        source=str(valid_source),
        destination=str(destination),
        mode="update",
    )

    def prepare(preset: dict) -> tuple[Path, Path, str]:
        source = Path(preset["source"])
        if not source.exists():
            raise ValueError("Origem indisponível")
        return source, Path(preset["destination"]), preset["mode"]

    batch = BackupBatch(
        batch_id="batch-2",
        preset_ids=[invalid["id"], valid["id"]],
        load_preset=store.get,
        prepare_preset=prepare,
        mark_preset_run=store.mark_run,
    )
    batch.run()

    snapshot = batch.snapshot()
    assert batch.status == "completed_with_errors"
    assert snapshot["processed_backups"] == 2
    assert snapshot["successful_backups"] == 1
    assert snapshot["attention_backups"] == 1
    assert (destination / "origem_valida" / "ok.txt").exists()
    assert store.get(invalid["id"])["last_status"] == "failed"
    assert store.get(valid["id"])["last_status"] == "completed"


def test_create_directory_inside_current_folder(tmp_path: Path) -> None:
    from folder_manager import create_directory

    created = create_directory(tmp_path, "Backup 2026")

    assert created == tmp_path / "Backup 2026"
    assert created.is_dir()


def test_create_directory_rejects_nested_path(tmp_path: Path) -> None:
    import pytest

    from folder_manager import create_directory

    with pytest.raises(ValueError, match="sem barras"):
        create_directory(tmp_path, "pasta/outra")


def test_multi_source_job_copies_each_origin_as_sibling(tmp_path: Path) -> None:
    from backup_manager import MultiSourceBackupJob

    desktop = tmp_path / "Desktop"
    documents = tmp_path / "Documents"
    destination = tmp_path / "Backup"
    desktop.mkdir()
    documents.mkdir()
    destination.mkdir()
    (desktop / "atalho.txt").write_text("desktop", encoding="utf-8")
    (documents / "relatorio.txt").write_text("documentos", encoding="utf-8")

    job = MultiSourceBackupJob(
        job_id="multi-1",
        sources=[desktop, documents],
        destination=destination,
        mode="update",
    )
    job.run()

    snapshot = job.snapshot()
    assert job.status == "completed"
    assert snapshot["source_count"] == 2
    assert snapshot["copied_files"] == 2
    assert (destination / "Desktop" / "atalho.txt").read_text(
        encoding="utf-8"
    ) == "desktop"
    assert (destination / "Documents" / "relatorio.txt").read_text(
        encoding="utf-8"
    ) == "documentos"


def test_preset_store_reads_legacy_single_source(tmp_path: Path) -> None:
    import json

    file_path = tmp_path / "data" / "presets.json"
    file_path.parent.mkdir()
    file_path.write_text(
        json.dumps(
            [
                {
                    "id": "legacy",
                    "name": "Antigo",
                    "source": "/origem-antiga",
                    "destination": "/destino",
                    "mode": "update",
                }
            ]
        ),
        encoding="utf-8",
    )

    store = PresetStore(file_path)
    preset = store.get("legacy")

    assert preset is not None
    assert preset["sources"] == ["/origem-antiga"]
    assert preset["source"] == "/origem-antiga"


def test_prepare_preset_rejects_overlapping_sources(tmp_path: Path) -> None:
    import pytest

    from backup_validation import prepare_preset

    parent = tmp_path / "Usuario"
    child = parent / "Desktop"
    destination = tmp_path / "Destino"
    child.mkdir(parents=True)
    destination.mkdir()

    with pytest.raises(ValueError, match="se sobrepõem"):
        prepare_preset(
            {
                "name": "Pastas pessoais",
                "sources": [str(parent), str(child)],
                "destination": str(destination),
                "mode": "update",
            }
        )


def test_prepare_preset_rejects_equal_target_names(tmp_path: Path) -> None:
    import pytest

    from backup_validation import prepare_preset

    source_a = tmp_path / "A" / "Documents"
    source_b = tmp_path / "B" / "Documents"
    destination = tmp_path / "Destino"
    source_a.mkdir(parents=True)
    source_b.mkdir(parents=True)
    destination.mkdir()

    with pytest.raises(ValueError, match="mesmo nome"):
        prepare_preset(
            {
                "name": "Documentos duplicados",
                "sources": [str(source_a), str(source_b)],
                "destination": str(destination),
                "mode": "update",
            }
        )


def test_expand_path_supports_windows_and_posix_environment_syntax(
    tmp_path: Path, monkeypatch
) -> None:
    from backup_validation import expand_path

    monkeypatch.setenv("BACKUP_PROFILE", str(tmp_path))

    assert expand_path("%BACKUP_PROFILE%/Documents") == str(tmp_path / "Documents")
    assert expand_path("$BACKUP_PROFILE/Documents") == str(tmp_path / "Documents")
    assert expand_path("${BACKUP_PROFILE}/Documents") == str(tmp_path / "Documents")


def test_prepare_preset_expands_environment_variables(
    tmp_path: Path, monkeypatch
) -> None:
    from backup_validation import prepare_preset

    profile = tmp_path / "Usuario"
    desktop = profile / "Desktop"
    documents = profile / "Documents"
    destination = tmp_path / "Destino"
    desktop.mkdir(parents=True)
    documents.mkdir()
    destination.mkdir()

    monkeypatch.setenv("USERPROFILE", str(profile))
    monkeypatch.setenv("BACKUP_DESTINATION", str(destination))

    sources, resolved_destination, mode = prepare_preset(
        {
            "name": "Pastas pessoais",
            "sources": [
                f"%USERPROFILE%{Path('/Desktop')}",
                "$USERPROFILE/Documents",
            ],
            "destination": "${BACKUP_DESTINATION}",
            "mode": "update",
        }
    )

    assert sources == [desktop.resolve(), documents.resolve()]
    assert resolved_destination == destination.resolve()
    assert mode == "update"


def test_duplicate_detection_uses_expanded_path(tmp_path: Path, monkeypatch) -> None:
    import pytest

    from backup_validation import validate_preset_payload

    source = tmp_path / "Documents"
    source.mkdir()
    destination = tmp_path / "Destino"
    destination.mkdir()
    monkeypatch.setenv("DOCUMENTS_PATH", str(source))

    with pytest.raises(ValueError, match="mesma origem"):
        validate_preset_payload(
            {
                "name": "Duplicado",
                "sources": ["%DOCUMENTS_PATH%", str(source)],
                "destination": str(destination),
                "mode": "update",
            }
        )


def test_preset_keeps_environment_variable_text(tmp_path: Path) -> None:
    store = PresetStore(tmp_path / "data" / "presets.json")
    raw_source = r"%USERPROFILE%\Documents"
    raw_destination = r"%USERPROFILE%\Backups"

    preset = store.create(
        name="Documentos",
        sources=[raw_source],
        destination=raw_destination,
        mode="update",
    )
    saved = store.get(preset["id"])

    assert saved is not None
    assert saved["sources"] == [raw_source]
    assert saved["destination"] == raw_destination


def test_path_available_expands_environment_variable(
    tmp_path: Path, monkeypatch
) -> None:
    from backup_validation import path_available

    source = tmp_path / "Origem"
    source.mkdir()
    monkeypatch.setenv("BACKUP_SOURCE", str(source))

    assert path_available("%BACKUP_SOURCE%") is True
    assert path_available("$BACKUP_SOURCE", directory=True) is True


def test_interrupted_fallback_copy_never_replaces_valid_target(
    tmp_path: Path, monkeypatch
) -> None:
    import backup_manager

    source = tmp_path / "origem"
    destination = tmp_path / "destino"
    source.mkdir()
    destination.mkdir()
    source_file = source / "arquivo.bin"
    source_file.write_bytes(b"conteudo-novo")

    target_root = destination / "origem"
    target_root.mkdir()
    target_file = target_root / "arquivo.bin"
    target_file.write_bytes(b"versao-anterior")

    monkeypatch.setattr(BackupJob, "_can_use_rsync", lambda _self: False)

    def interrupted_copy(_source: Path, temporary: Path) -> None:
        temporary.write_bytes(b"incompleto")
        raise OSError("cópia interrompida")

    monkeypatch.setattr(backup_manager.shutil, "copyfile", interrupted_copy)

    job = BackupJob("job-interrupted", source, destination, "overwrite")
    job.run()

    assert job.status == "completed_with_errors"
    assert target_file.read_bytes() == b"versao-anterior"
    assert not list(target_root.glob(".*.part"))


def test_fast_copy_does_not_require_fsync(tmp_path: Path, monkeypatch) -> None:
    import backup_manager

    source = tmp_path / "origem"
    destination = tmp_path / "destino"
    source.mkdir()
    destination.mkdir()
    (source / "arquivo.txt").write_text("rápido e seguro", encoding="utf-8")

    def fail_if_called(_fd: int) -> None:
        raise AssertionError("fsync não deve ser chamado no modo rápido")

    monkeypatch.setattr(backup_manager.os, "fsync", fail_if_called)

    job = BackupJob("job-fast", source, destination, "update")
    job.run()

    assert job.status == "completed"
    assert (destination / "origem" / "arquivo.txt").read_text(
        encoding="utf-8"
    ) == "rápido e seguro"


def test_portable_fallback_preserves_content(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(BackupJob, "_can_use_rsync", lambda _self: False)

    source = tmp_path / "origem"
    destination = tmp_path / "destino"
    source.mkdir()
    destination.mkdir()
    content = bytes(range(256)) * 200
    (source / "grande.bin").write_bytes(content)

    job = BackupJob("job-fallback", source, destination, "update")
    job.run()

    assert job.status == "completed"
    assert job.engine == "python"
    assert job.transferred_bytes == len(content)
    assert (destination / "origem" / "grande.bin").read_bytes() == content


def test_linux_storage_locations_show_mounted_usb(tmp_path: Path) -> None:
    from storage_locations import build_linux_locations

    mountpoint = tmp_path / "HD Backup"
    mountpoint.mkdir()
    lsblk_data = {
        "blockdevices": [
            {
                "name": "sdb",
                "type": "disk",
                "tran": "usb",
                "rm": False,
                "model": "External SSD",
                "size": 1_000_000_000_000,
                "mountpoints": [None],
                "children": [
                    {
                        "name": "sdb1",
                        "type": "part",
                        "label": "BACKUP",
                        "fstype": "ntfs",
                        "size": 999_000_000_000,
                        "mountpoints": [str(mountpoint)],
                    }
                ],
            }
        ]
    }
    records = [
        {
            "mountpoint": str(mountpoint),
            "filesystem": "ntfs3",
            "source": "/dev/sdb1",
            "read_only": False,
        }
    ]

    mounted, unmounted = build_linux_locations(
        lsblk_data=lsblk_data,
        mount_records=records,
        home=tmp_path / "home" / "douglas",
    )

    assert unmounted == []
    assert len(mounted) == 1
    assert mounted[0]["name"] == "BACKUP"
    assert mounted[0]["path"] == str(mountpoint)
    assert mounted[0]["icon"] == "usb"
    assert mounted[0]["filesystem"] == "ntfs"
    assert mounted[0]["writable"] is True


def test_linux_storage_locations_warn_about_unmounted_usb(tmp_path: Path) -> None:
    from storage_locations import build_linux_locations

    lsblk_data = {
        "blockdevices": [
            {
                "name": "sdc",
                "type": "disk",
                "tran": "usb",
                "rm": False,
                "model": "USB DISK",
                "size": 500_000_000_000,
                "mountpoints": [None],
                "children": [
                    {
                        "name": "sdc1",
                        "type": "part",
                        "label": "ARQUIVOS",
                        "fstype": "exfat",
                        "size": 499_000_000_000,
                        "mountpoints": [None],
                    }
                ],
            }
        ]
    }

    mounted, unmounted = build_linux_locations(
        lsblk_data=lsblk_data,
        mount_records=[],
        home=tmp_path / "home" / "douglas",
    )

    assert mounted == []
    # O nó do disco e sua partição podem ser detectados; o importante é que a
    # partição utilizável apareça claramente como não montada.
    partition = next(item for item in unmounted if item["device"] == "/dev/sdc1")
    assert partition["name"] == "ARQUIVOS"
    assert partition["mounted"] is False
    assert partition["selectable"] is False


def test_read_mountinfo_decodes_spaces(tmp_path: Path) -> None:
    from storage_locations import read_mountinfo

    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(
        "45 32 8:17 / /media/douglas/Meu\\040Disco rw,nosuid,nodev - ntfs3 /dev/sdb1 rw\n",
        encoding="utf-8",
    )

    records = read_mountinfo(mountinfo)

    assert records == [
        {
            "mountpoint": "/media/douglas/Meu Disco",
            "filesystem": "ntfs3",
            "source": "/dev/sdb1",
            "read_only": False,
        }
    ]


def test_linux_storage_locations_include_network_mount(tmp_path: Path) -> None:
    from storage_locations import build_linux_locations

    mountpoint = tmp_path / "Servidor"
    mountpoint.mkdir()
    records = [
        {
            "mountpoint": str(mountpoint),
            "filesystem": "cifs",
            "source": "//servidor/backup",
            "read_only": False,
        }
    ]

    mounted, _ = build_linux_locations(
        lsblk_data=None,
        mount_records=records,
        home=tmp_path / "home" / "douglas",
    )

    assert len(mounted) == 1
    assert mounted[0]["kind"] == "network"
    assert mounted[0]["icon"] == "network"
    assert mounted[0]["path"] == str(mountpoint)


def test_hidden_path_detects_unix_dotfiles(tmp_path: Path) -> None:
    from file_visibility import is_hidden_path

    hidden_file = tmp_path / ".config"
    visible_file = tmp_path / "config"
    hidden_file.write_text("oculto", encoding="utf-8")
    visible_file.write_text("visível", encoding="utf-8")

    assert is_hidden_path(hidden_file) is True
    assert is_hidden_path(visible_file) is False


def test_hidden_path_detects_hidden_directory(tmp_path: Path) -> None:
    from file_visibility import is_hidden_path

    hidden_directory = tmp_path / ".cache"
    hidden_directory.mkdir()

    assert is_hidden_path(hidden_directory) is True


def test_linux_uses_rsync_engine_when_available(tmp_path: Path) -> None:
    import shutil

    if not shutil.which("rsync"):
        return

    source = tmp_path / "origem"
    destination = tmp_path / "destino"
    source.mkdir()
    destination.mkdir()
    for index in range(30):
        (source / f"foto-{index:03d}.jpg").write_bytes(bytes([index]) * 4096)

    job = BackupJob("job-rsync", source, destination, "update")
    job.run()

    snapshot = job.snapshot()
    assert job.status == "completed"
    assert snapshot["engine"] == "rsync"
    assert snapshot["copied_files"] == 30
    assert (destination / "origem" / "foto-029.jpg").exists()


def test_rsync_incremental_run_skips_unchanged_photos(tmp_path: Path) -> None:
    import shutil

    if not shutil.which("rsync"):
        return

    source = tmp_path / "origem"
    destination = tmp_path / "destino"
    source.mkdir()
    destination.mkdir()
    for index in range(12):
        (source / f"foto-{index:03d}.jpg").write_bytes(b"foto" * 1024)

    first = BackupJob("rsync-first", source, destination, "update")
    first.run()
    second = BackupJob("rsync-second", source, destination, "update")
    second.run()

    assert first.status == "completed"
    assert second.status == "completed"
    assert second.engine == "rsync"
    assert second.copied_files == 0
    assert second.skipped_files == 12
    assert second.transferred_bytes == 0


def test_rsync_does_not_use_python_copyfile_for_regular_backup(
    tmp_path: Path, monkeypatch
) -> None:
    import shutil

    import backup_manager

    if not shutil.which("rsync"):
        return

    source = tmp_path / "origem"
    destination = tmp_path / "destino"
    source.mkdir()
    destination.mkdir()
    (source / "foto.jpg").write_bytes(b"imagem" * 1000)

    def fail_copyfile(*_args: object, **_kwargs: object) -> None:
        raise AssertionError(
            "copyfile não deve ser usado quando o rsync está disponível"
        )

    monkeypatch.setattr(backup_manager.shutil, "copyfile", fail_copyfile)

    job = BackupJob("job-native", source, destination, "update")
    job.run()

    assert job.status == "completed"
    assert job.engine == "rsync"
    assert (destination / "origem" / "foto.jpg").exists()


def test_rsync_overwrite_replaces_only_after_transfer_finishes(tmp_path: Path) -> None:
    import shutil

    if not shutil.which("rsync"):
        return

    source = tmp_path / "origem"
    destination = tmp_path / "destino"
    source.mkdir()
    destination.mkdir()
    source_file = source / "foto.jpg"
    source_file.write_bytes(b"conteudo-novo")

    target_root = destination / "origem"
    target_root.mkdir()
    target_file = target_root / "foto.jpg"
    target_file.write_bytes(b"conteudo-antigo")

    job = BackupJob("job-rsync-overwrite", source, destination, "overwrite")
    job.run()

    assert job.status == "completed"
    assert target_file.read_bytes() == b"conteudo-novo"
    assert not list(target_root.glob(".*.part"))
