from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Iterable

# Montagens do sistema que não fazem sentido como destino de backup na tela
# inicial do explorador. Elas continuam acessíveis por "Sistema de arquivos".
_HIDDEN_MOUNT_PREFIXES = (
    "/boot",
    "/dev",
    "/proc",
    "/sys",
    "/snap",
    "/var/lib/docker",
    "/var/lib/containers",
    "/var/lib/snapd",
    "/run/credentials",
)
_PSEUDO_FILESYSTEMS = {
    "autofs",
    "bpf",
    "cgroup",
    "cgroup2",
    "configfs",
    "debugfs",
    "devpts",
    "devtmpfs",
    "efivarfs",
    "fusectl",
    "hugetlbfs",
    "mqueue",
    "overlay",
    "proc",
    "pstore",
    "securityfs",
    "squashfs",
    "sysfs",
    "tmpfs",
    "tracefs",
}
_NETWORK_FILESYSTEMS = {
    "cifs",
    "smb3",
    "nfs",
    "nfs4",
    "sshfs",
    "fuse.sshfs",
    "davfs",
    "davfs2",
}
_EXTERNAL_TRANSPORTS = {"usb", "mmc", "firewire", "sdio"}
_MOUNT_ESCAPE_RE = re.compile(r"\\([0-7]{3})")


def _decode_mount_field(value: str) -> str:
    """Decodifica escapes octais usados em /proc/self/mountinfo."""

    return _MOUNT_ESCAPE_RE.sub(lambda match: chr(int(match.group(1), 8)), value)


def _normalize_key(path: str | Path) -> str:
    try:
        return os.path.normcase(os.path.realpath(os.fspath(path)))
    except OSError:
        return os.path.normcase(os.path.abspath(os.fspath(path)))


def _is_below(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _safe_disk_usage(path: Path) -> tuple[int | None, int | None]:
    try:
        usage = shutil.disk_usage(path)
        return usage.total, usage.free
    except OSError:
        return None, None


def _is_writable(path: Path, *, read_only: bool = False) -> bool:
    return not read_only and path.is_dir() and os.access(path, os.W_OK)


def _friendly_name(
    *,
    label: str | None,
    model: str | None,
    mountpoint: str | None,
    device: str | None,
) -> str:
    for candidate in (label, model):
        cleaned = str(candidate or "").strip()
        if cleaned:
            return " ".join(cleaned.split())
    if mountpoint:
        name = Path(mountpoint).name.strip()
        if name:
            return name
    if device:
        return Path(device).name or device
    return "Disco"


def _should_show_mounted(
    mountpoint: str,
    *,
    home: Path,
    removable: bool,
    transport: str,
    filesystem: str,
) -> bool:
    if not mountpoint or mountpoint == "/":
        return False
    if filesystem.casefold() in _PSEUDO_FILESYSTEMS:
        return False

    path = Path(mountpoint)
    normalized = str(path)
    if normalized == str(home) or normalized == "/home":
        return False
    if any(normalized == prefix or normalized.startswith(prefix + "/") for prefix in _HIDDEN_MOUNT_PREFIXES):
        return False

    # Locais usados pelos ambientes desktop para dispositivos do usuário.
    if normalized.startswith(("/media/", "/run/media/", "/mnt/")):
        return True

    # Unidades externas podem ser montadas em outros locais personalizados.
    if removable or transport in _EXTERNAL_TRANSPORTS:
        return True

    # Compartilhamentos de rede devem aparecer mesmo fora de /media e /mnt.
    if filesystem.casefold() in _NETWORK_FILESYSTEMS or filesystem.casefold().startswith("fuse.sshfs"):
        return True

    # Também mostra pontos de montagem de dados personalizados, como /backup,
    # /dados ou /srv/backup, mas evita partições que abrigam a pasta pessoal.
    if normalized.startswith("/srv/") or path.parent == Path("/"):
        return not _is_below(home, path)

    return False


def _should_show_unmounted(node: dict[str, Any]) -> bool:
    filesystem = str(node.get("fstype") or "").casefold()
    if not filesystem or filesystem in {"swap", "crypto_luks", "linux_raid_member"}:
        return False

    node_type = str(node.get("type") or "")
    if node_type not in {"disk", "part", "rom"}:
        return False

    size = int(node.get("size") or 0)
    label = str(node.get("label") or "").casefold()
    transport = str(node.get("tran") or "").casefold()
    removable = bool(node.get("rm"))

    # Evita sugerir pequenas partições EFI/sistema como disco de backup.
    if filesystem in {"vfat", "fat", "fat32"} and size and size < 2 * 1024**3:
        return False
    if any(token in label for token in ("efi", "recovery", "reserved", "sistema")):
        return False

    return removable or transport in _EXTERNAL_TRANSPORTS or bool(node.get("label")) or size >= 8 * 1024**3


def _flatten_lsblk(nodes: Iterable[dict[str, Any]], inherited: dict[str, Any] | None = None) -> Iterable[dict[str, Any]]:
    inherited = inherited or {}
    for node in nodes:
        merged = dict(node)
        for field in ("model", "tran", "rm"):
            if merged.get(field) in (None, "") and inherited.get(field) not in (None, ""):
                merged[field] = inherited[field]
        yield merged
        children = node.get("children") or []
        if isinstance(children, list):
            yield from _flatten_lsblk(children, merged)


def _run_lsblk() -> dict[str, Any] | None:
    if not shutil.which("lsblk"):
        return None
    command = [
        "lsblk",
        "--json",
        "--bytes",
        "--output",
        "NAME,LABEL,UUID,PARTUUID,SERIAL,WWN,MOUNTPOINTS,FSTYPE,RM,SIZE,TYPE,MODEL,TRAN",
    ]
    try:
        result = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            timeout=2.5,
        )
        data = json.loads(result.stdout)
        return data if isinstance(data, dict) else None
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return None


def read_mountinfo(path: Path = Path("/proc/self/mountinfo")) -> list[dict[str, Any]]:
    """Lê montagens atuais sem exigir bibliotecas externas."""

    records: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return records

    for line in lines:
        try:
            left, right = line.split(" - ", 1)
            left_fields = left.split()
            right_fields = right.split()
            if len(left_fields) < 6 or len(right_fields) < 2:
                continue
            mountpoint = _decode_mount_field(left_fields[4])
            options = set(left_fields[5].split(","))
            records.append(
                {
                    "mountpoint": mountpoint,
                    "filesystem": right_fields[0],
                    "source": _decode_mount_field(right_fields[1]),
                    "read_only": "ro" in options,
                }
            )
        except (ValueError, IndexError):
            continue
    return records


def build_linux_locations(
    *,
    lsblk_data: dict[str, Any] | None,
    mount_records: list[dict[str, Any]],
    home: Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Monta as listas de volumes montados e dispositivos não montados.

    A função é separada da coleta do sistema para facilitar testes e manter a
    detecção previsível em diferentes distribuições Linux.
    """

    mounted: list[dict[str, Any]] = []
    unmounted: list[dict[str, Any]] = []
    seen_mounted: set[str] = set()
    seen_devices: set[str] = set()

    mount_by_path = {
        _normalize_key(record.get("mountpoint", "")): record
        for record in mount_records
        if record.get("mountpoint")
    }

    nodes = []
    if isinstance(lsblk_data, dict):
        raw_nodes = lsblk_data.get("blockdevices") or []
        if isinstance(raw_nodes, list):
            nodes = list(_flatten_lsblk(raw_nodes))

    for node in nodes:
        device_name = str(node.get("name") or "").strip()
        device = f"/dev/{device_name}" if device_name and not device_name.startswith("/dev/") else device_name
        filesystem = str(node.get("fstype") or "").strip()
        label = str(node.get("label") or "").strip() or None
        model = str(node.get("model") or "").strip() or None
        transport = str(node.get("tran") or "").casefold()
        removable = bool(node.get("rm"))
        size_bytes = int(node.get("size") or 0) or None
        mountpoints = node.get("mountpoints") or []
        if isinstance(mountpoints, str):
            mountpoints = [mountpoints]

        valid_mounts = [str(value) for value in mountpoints if value]
        if valid_mounts:
            for mountpoint in valid_mounts:
                record = mount_by_path.get(_normalize_key(mountpoint), {})
                fs_name = filesystem or str(record.get("filesystem") or "")
                if not _should_show_mounted(
                    mountpoint,
                    home=home,
                    removable=removable,
                    transport=transport,
                    filesystem=fs_name,
                ):
                    continue
                path = Path(mountpoint)
                if not path.is_dir():
                    continue
                key = _normalize_key(path)
                if key in seen_mounted:
                    continue
                total, free = _safe_disk_usage(path)
                read_only = bool(record.get("read_only"))
                external = removable or transport in _EXTERNAL_TRANSPORTS or mountpoint.startswith(("/media/", "/run/media/"))
                mounted.append(
                    {
                        "name": _friendly_name(label=label, model=model, mountpoint=mountpoint, device=device),
                        "path": str(path),
                        "group": "storage",
                        "icon": "usb" if external else "drive",
                        "kind": "external" if external else "disk",
                        "mounted": True,
                        "selectable": True,
                        "writable": _is_writable(path, read_only=read_only),
                        "read_only": read_only,
                        "filesystem": fs_name,
                        "device": device,
                        "uuid": str(node.get("uuid") or ""),
                        "partuuid": str(node.get("partuuid") or ""),
                        "serial": str(node.get("serial") or ""),
                        "wwn": str(node.get("wwn") or ""),
                        "transport": transport,
                        "size_bytes": size_bytes or total,
                        "free_bytes": free,
                    }
                )
                seen_mounted.add(key)
                if device:
                    seen_devices.add(device)
        elif _should_show_unmounted(node):
            if device and device in seen_devices:
                continue
            external = removable or transport in _EXTERNAL_TRANSPORTS
            unmounted.append(
                {
                    "name": _friendly_name(label=label, model=model, mountpoint=None, device=device),
                    "path": "",
                    "group": "unmounted",
                    "icon": "usb" if external else "drive",
                    "kind": "external" if external else "disk",
                    "mounted": False,
                    "selectable": False,
                    "writable": False,
                    "read_only": False,
                    "filesystem": filesystem,
                    "device": device,
                    "uuid": str(node.get("uuid") or ""),
                    "partuuid": str(node.get("partuuid") or ""),
                    "serial": str(node.get("serial") or ""),
                    "wwn": str(node.get("wwn") or ""),
                    "transport": transport,
                    "size_bytes": size_bytes,
                    "free_bytes": None,
                }
            )
            if device:
                seen_devices.add(device)

    # Complementa o lsblk com montagens de rede, FUSE e caminhos personalizados.
    for record in mount_records:
        mountpoint = str(record.get("mountpoint") or "")
        filesystem = str(record.get("filesystem") or "")
        if not _should_show_mounted(
            mountpoint,
            home=home,
            removable=False,
            transport="",
            filesystem=filesystem,
        ):
            continue
        path = Path(mountpoint)
        if not path.is_dir():
            continue
        key = _normalize_key(path)
        if key in seen_mounted:
            continue
        source = str(record.get("source") or "")
        total, free = _safe_disk_usage(path)
        network = filesystem.casefold() in _NETWORK_FILESYSTEMS or filesystem.casefold().startswith("fuse.sshfs")
        mounted.append(
            {
                "name": _friendly_name(label=None, model=None, mountpoint=mountpoint, device=source),
                "path": str(path),
                "group": "storage",
                "icon": "network" if network else "drive",
                "kind": "network" if network else "disk",
                "mounted": True,
                "selectable": True,
                "writable": _is_writable(path, read_only=bool(record.get("read_only"))),
                "read_only": bool(record.get("read_only")),
                "filesystem": filesystem,
                "device": source,
                "transport": "network" if network else "",
                "size_bytes": total,
                "free_bytes": free,
            }
        )
        seen_mounted.add(key)

    mounted.sort(key=lambda item: (item.get("kind") != "external", str(item.get("name", "")).casefold()))
    unmounted.sort(key=lambda item: str(item.get("name", "")).casefold())
    return mounted, unmounted


def linux_storage_locations() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    home = Path.home().resolve()
    return build_linux_locations(
        lsblk_data=_run_lsblk(),
        mount_records=read_mountinfo(),
        home=home,
    )


def available_roots() -> list[dict[str, Any]]:
    """Retorna locais amigáveis para o explorador em cada sistema."""

    system = platform.system()
    roots: list[dict[str, Any]] = []

    if system == "Windows":
        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            drive = f"{letter}:\\"
            if not os.path.exists(drive):
                continue
            path = Path(drive)
            total, free = _safe_disk_usage(path)
            roots.append(
                {
                    "name": drive,
                    "path": drive,
                    "group": "storage",
                    "icon": "drive",
                    "kind": "disk",
                    "mounted": True,
                    "selectable": True,
                    "writable": _is_writable(path),
                    "read_only": False,
                    "filesystem": "",
                    "device": drive,
                    "transport": "",
                    "size_bytes": total,
                    "free_bytes": free,
                }
            )
        return roots

    home = Path.home().resolve()
    home_total, home_free = _safe_disk_usage(home)
    roots.extend(
        [
            {
                "name": "Pasta pessoal",
                "path": str(home),
                "group": "main",
                "icon": "home",
                "kind": "home",
                "mounted": True,
                "selectable": True,
                "writable": _is_writable(home),
                "read_only": False,
                "filesystem": "",
                "device": "",
                "transport": "",
                "size_bytes": home_total,
                "free_bytes": home_free,
            },
            {
                "name": "Sistema de arquivos",
                "path": "/",
                "group": "main",
                "icon": "filesystem",
                "kind": "filesystem",
                "mounted": True,
                "selectable": True,
                "writable": os.access("/", os.W_OK),
                "read_only": False,
                "filesystem": "",
                "device": "",
                "transport": "",
                "size_bytes": _safe_disk_usage(Path("/"))[0],
                "free_bytes": _safe_disk_usage(Path("/"))[1],
            },
        ]
    )

    if system == "Linux":
        mounted, unmounted = linux_storage_locations()
        existing = {_normalize_key(item["path"]) for item in roots if item.get("path")}
        roots.extend(item for item in mounted if _normalize_key(item["path"]) not in existing)
        roots.extend(unmounted)

    if system == "Darwin":
        volumes = Path("/Volumes")
        if volumes.is_dir():
            existing = {_normalize_key(item["path"]) for item in roots if item.get("path")}
            try:
                candidates = sorted(volumes.iterdir(), key=lambda item: item.name.casefold())
            except OSError:
                candidates = []
            for path in candidates:
                try:
                    if not path.is_dir() or _normalize_key(path) in existing:
                        continue
                    total, free = _safe_disk_usage(path)
                    roots.append(
                        {
                            "name": path.name,
                            "path": str(path),
                            "group": "storage",
                            "icon": "usb",
                            "kind": "external",
                            "mounted": True,
                            "selectable": True,
                            "writable": _is_writable(path),
                            "read_only": not _is_writable(path),
                            "filesystem": "",
                            "device": str(path),
                            "transport": "external",
                            "size_bytes": total,
                            "free_bytes": free,
                        }
                    )
                    existing.add(_normalize_key(path))
                except OSError:
                    continue

    return roots


def path_storage_status(path: Path) -> dict[str, Any]:
    """Retorna informações do volume que contém o caminho aberto."""

    total, free = _safe_disk_usage(path)
    result: dict[str, Any] = {
        "writable": _is_writable(path),
        "read_only": False,
        "filesystem": "",
        "mountpoint": "",
        "device": "",
        "size_bytes": total,
        "free_bytes": free,
    }

    if platform.system() != "Linux":
        return result

    resolved = path.resolve()
    candidates: list[tuple[int, dict[str, Any]]] = []
    for record in read_mountinfo():
        mountpoint_text = str(record.get("mountpoint") or "")
        if not mountpoint_text:
            continue
        mountpoint = Path(mountpoint_text)
        if resolved == mountpoint or _is_below(resolved, mountpoint):
            candidates.append((len(mountpoint.parts), record))

    if candidates:
        _, record = max(candidates, key=lambda item: item[0])
        result.update(
            {
                "read_only": bool(record.get("read_only")),
                "filesystem": str(record.get("filesystem") or ""),
                "mountpoint": str(record.get("mountpoint") or ""),
                "device": str(record.get("source") or ""),
            }
        )
        result["writable"] = _is_writable(path, read_only=result["read_only"])
    return result
