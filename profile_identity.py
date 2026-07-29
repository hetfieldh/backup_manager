from __future__ import annotations

import json
import os
import platform
import plistlib
import subprocess
import uuid
from pathlib import Path, PurePosixPath
from typing import Any

from backup_validation import clean_text, normalize_existing_path
from storage_locations import available_roots, path_storage_status

MARKER_FILENAME = ".backup-manager-target.json"


def validate_profile_name(value: Any) -> str:
    name = clean_text(value)
    if not name:
        raise ValueError("Informe um nome para o perfil.")
    if len(name) > 60:
        raise ValueError("O nome do perfil deve ter no máximo 60 caracteres.")
    return name


def normalize_subdirectory(value: Any) -> str:
    text = clean_text(value).replace("\\", "/").strip("/")
    if not text:
        return ""
    path = PurePosixPath(text)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError("Informe apenas uma subpasta relativa, sem “..”.")
    if any(":" in part or "\x00" in part for part in path.parts):
        raise ValueError("A subpasta contém caracteres inválidos.")
    return "/".join(path.parts)


def _darwin_mountpoint(path: Path) -> Path:
    try:
        result = subprocess.run(
            ["df", "-P", str(path)],
            check=True,
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        fields = result.stdout.strip().splitlines()[-1].split()
        if len(fields) >= 6:
            return Path(" ".join(fields[5:])).resolve()
    except (OSError, subprocess.SubprocessError, IndexError):
        pass
    return Path(path.anchor or "/").resolve()


def storage_root(path: Path) -> Path:
    system = platform.system()
    resolved = path.resolve()
    if system == "Windows":
        return Path(resolved.anchor).resolve()
    if system == "Darwin":
        return _darwin_mountpoint(resolved)
    status = path_storage_status(resolved)
    mountpoint = clean_text(status.get("mountpoint"))
    return Path(mountpoint or resolved.anchor or "/").resolve()


def _windows_volume_id(root: Path) -> tuple[str, str]:
    try:
        import ctypes
        from ctypes import wintypes

        mount = str(root)
        if not mount.endswith("\\"):
            mount += "\\"
        volume_name = ctypes.create_unicode_buffer(1024)
        label = ctypes.create_unicode_buffer(261)
        serial = wintypes.DWORD()
        max_component = wintypes.DWORD()
        flags = wintypes.DWORD()
        filesystem = ctypes.create_unicode_buffer(261)
        kernel32 = ctypes.windll.kernel32
        kernel32.GetVolumeNameForVolumeMountPointW(mount, volume_name, len(volume_name))
        kernel32.GetVolumeInformationW(
            mount,
            label,
            len(label),
            ctypes.byref(serial),
            ctypes.byref(max_component),
            ctypes.byref(flags),
            filesystem,
            len(filesystem),
        )
        identifier = (
            f"volume-guid:{volume_name.value}"
            if volume_name.value
            else f"serial:{serial.value}"
        )
        return identifier, label.value
    except Exception:
        return f"path:{root}", root.drive


def _darwin_volume_info(path: Path) -> tuple[str, str, str]:
    try:
        result = subprocess.run(
            ["diskutil", "info", "-plist", str(path)],
            check=True,
            capture_output=True,
            timeout=3.0,
        )
        info = plistlib.loads(result.stdout)
        native_uuid = str(info.get("VolumeUUID") or info.get("DiskUUID") or "")
        device = str(info.get("DeviceIdentifier") or "")
        identifier = f"uuid:{native_uuid}" if native_uuid else f"device:{device or path}"
        return (
            identifier,
            str(info.get("VolumeName") or path.name),
            str(info.get("FilesystemName") or info.get("FilesystemType") or ""),
        )
    except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException):
        return f"path:{path}", path.name, ""


def _linux_volume_info(path: Path) -> tuple[str, str, str]:
    status = path_storage_status(path)
    device = clean_text(status.get("device"))
    filesystem = clean_text(status.get("filesystem"))
    if device:
        try:
            result = subprocess.run(
                ["lsblk", "--json", "--output", "UUID,LABEL,FSTYPE", device],
                check=True,
                capture_output=True,
                text=True,
                timeout=2.0,
            )
            payload = json.loads(result.stdout)
            nodes = payload.get("blockdevices") or []
            node = nodes[0] if nodes else {}
            native_uuid = clean_text(node.get("uuid"))
            label = clean_text(node.get("label"))
            detected_fs = clean_text(node.get("fstype")) or filesystem
            if native_uuid:
                return f"uuid:{native_uuid}", label, detected_fs
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
            pass
    return f"device:{device or storage_root(path)}", storage_root(path).name, filesystem


def _current_volume_id(path: Path) -> str:
    system = platform.system()
    root = storage_root(path)
    if system == "Windows":
        return _windows_volume_id(root)[0]
    if system == "Darwin":
        return _darwin_volume_info(path)[0]
    return _linux_volume_info(path)[0]


def _requires_native_match(volume_id: str) -> bool:
    return volume_id.startswith(("uuid:", "volume-guid:", "serial:"))


def inspect_destination(raw_path: str) -> dict[str, str]:
    path = normalize_existing_path(raw_path)
    if not path.is_dir():
        raise ValueError("O destino do perfil precisa ser uma pasta.")
    if not os.access(path, os.W_OK):
        raise ValueError("Sem permissão de gravação no destino do perfil.")

    root = storage_root(path)
    try:
        base_relative = path.relative_to(root).as_posix()
    except ValueError:
        root = path
        base_relative = ""

    system = platform.system()
    status = path_storage_status(path)
    if system == "Windows":
        volume_id, volume_label = _windows_volume_id(root)
        filesystem = clean_text(status.get("filesystem"))
    elif system == "Darwin":
        volume_id, volume_label, filesystem = _darwin_volume_info(path)
    else:
        volume_id, volume_label, filesystem = _linux_volume_info(path)

    return {
        "target_path": str(path),
        "storage_root": str(root),
        "base_relative": "" if base_relative == "." else base_relative,
        "volume_id": volume_id,
        "volume_label": volume_label,
        "filesystem": filesystem,
    }


def read_marker(path: Path) -> dict[str, Any] | None:
    marker_path = path / MARKER_FILENAME
    try:
        data = json.loads(marker_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def write_marker(path: Path, *, marker_id: str, profile_id: str, profile_name: str) -> None:
    existing = read_marker(path)
    if existing and existing.get("marker_id") not in {None, marker_id}:
        raise ValueError("Esta pasta já está vinculada a outro perfil do Backup Manager.")

    payload = {
        "schema_version": 1,
        "marker_id": marker_id,
        "profile_id": profile_id,
        "display_name": profile_name,
    }
    marker_path = path / MARKER_FILENAME
    temporary = path / f".{MARKER_FILENAME}.{uuid.uuid4().hex}.tmp"
    try:
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(marker_path)
        if platform.system() == "Windows":
            try:
                import ctypes

                FILE_ATTRIBUTE_HIDDEN = 0x02
                ctypes.windll.kernel32.SetFileAttributesW(str(marker_path), FILE_ATTRIBUTE_HIDDEN)
            except Exception:
                pass
    except OSError as exc:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise ValueError(f"Não foi possível registrar o perfil no destino: {exc}") from exc


def marker_matches(path: Path, marker_id: str) -> bool:
    marker = read_marker(path)
    return bool(marker and marker.get("marker_id") == marker_id)


def _candidate_from_root(root: str, base_relative: str) -> Path:
    candidate = Path(root)
    if base_relative:
        candidate = candidate.joinpath(*PurePosixPath(base_relative).parts)
    return candidate


def _candidate_matches(profile: dict[str, Any], candidate: Path) -> bool:
    marker_id = clean_text(profile.get("marker_id"))
    if not candidate.is_dir() or not marker_matches(candidate, marker_id):
        return False
    stored_volume_id = clean_text(profile.get("volume_id"))
    if not _requires_native_match(stored_volume_id):
        return True
    try:
        return _current_volume_id(candidate) == stored_volume_id
    except OSError:
        return False


def resolve_profile_path(profile: dict[str, Any]) -> Path | None:
    marker_id = clean_text(profile.get("marker_id"))
    if not marker_id:
        return None

    last_path = Path(clean_text(profile.get("target_path")))
    if _candidate_matches(profile, last_path):
        return last_path.resolve()

    base_relative = clean_text(profile.get("base_relative"))
    seen: set[str] = set()
    for root in available_roots():
        if root.get("mounted") is False or not root.get("path"):
            continue
        candidate = _candidate_from_root(str(root["path"]), base_relative)
        key = os.path.normcase(os.path.abspath(str(candidate)))
        if key in seen:
            continue
        seen.add(key)
        if _candidate_matches(profile, candidate):
            return candidate.resolve()
    return None


def profile_status(profile: dict[str, Any]) -> dict[str, Any]:
    resolved = resolve_profile_path(profile)
    if not resolved:
        return {
            "available": False,
            "writable": False,
            "resolved_path": "",
            "free_bytes": None,
            "size_bytes": None,
        }
    status = path_storage_status(resolved)
    return {
        "available": True,
        "writable": bool(status.get("writable")),
        "resolved_path": str(resolved),
        "free_bytes": status.get("free_bytes"),
        "size_bytes": status.get("size_bytes"),
    }


def backup_destination(profile: dict[str, Any], subdirectory: str, *, create: bool = False) -> Path:
    root = resolve_profile_path(profile)
    if not root:
        raise ValueError(f"O destino do perfil “{profile.get('name', 'selecionado')}” não foi encontrado.")
    if not os.access(root, os.W_OK):
        raise ValueError("O destino do perfil está sem permissão de gravação.")

    relative = normalize_subdirectory(subdirectory)
    destination = root.joinpath(*PurePosixPath(relative).parts) if relative else root
    if create:
        try:
            destination.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ValueError(f"Não foi possível criar a subpasta do backup: {exc}") from exc
    try:
        destination.resolve().relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError("A subpasta precisa permanecer dentro do destino do perfil.") from exc
    return destination.resolve()
