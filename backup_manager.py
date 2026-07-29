from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import re
import select
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

# No Linux, o rsync é o motor principal. Ele faz a varredura e a cópia em
# código nativo, sem releitura, hash ou validação adicional por arquivo.
# Outros sistemas usam o fallback portátil com arquivo temporário.
COPY_RETRIES = 2
TERMINAL_STATUSES = {"completed", "completed_with_errors", "cancelled", "failed"}

RSYNC_PROGRESS_RE = re.compile(
    r"^\s*([\d,]+)\s+(\d+)%\s+([\d.]+)([kMGT]?B/s).*?"
    r"\(xfr#(\d+),\s+(?:to|ir)-chk=(\d+)/(\d+)\)"
)
RSYNC_SIMPLE_PROGRESS_RE = re.compile(r"^\s*[\d,]+\s+\d+%\s+[\d.]+[kMGT]?B/s")
RSYNC_INT_RE = re.compile(r"([\d,]+)")


class BackupCancelled(Exception):
    """Raised internally when a user requests cancellation."""


def source_backup_name(source: Path) -> str:
    """Nome seguro da pasta criada no destino para uma origem em diretório."""
    if source.name:
        return source.name
    drive = source.drive.rstrip("\\/:")
    if drive:
        candidate = drive.replace("\\", "/").split("/")[-1]
        if candidate:
            return candidate.replace(":", "")
    return "sistema"


def backup_target_root(source: Path, destination: Path) -> Path:
    return destination if source.is_file() else destination / source_backup_name(source)


@dataclass(frozen=True)
class PlannedFile:
    source: Path
    target: Path
    size: int
    should_copy: bool


@dataclass
class BackupJob:
    job_id: str
    source: Path
    destination: Path
    mode: str = "update"
    on_finish: Callable[["BackupJob"], None] | None = None

    status: str = "preparing"
    total_bytes: int = 0
    processed_bytes: int = 0
    transfer_total_bytes: int = 0
    transferred_bytes: int = 0
    total_files: int = 0
    processed_files: int = 0
    copied_files: int = 0
    skipped_files: int = 0
    failed_files: int = 0
    current_file: str = ""
    error: str | None = None
    started_at: float | None = None
    transfer_started_at: float | None = None
    finished_at: float | None = None
    logs: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    engine: str = "python"
    _native_percent: float | None = None

    _cancel_event: threading.Event = field(default_factory=threading.Event)
    _active_process: subprocess.Popen[bytes] | None = field(default=None, init=False, repr=False)
    _lock: threading.RLock = field(default_factory=threading.RLock)

    def log(self, message: str) -> None:
        timestamp = time.strftime("%H:%M:%S")
        with self._lock:
            self.logs.append(f"[{timestamp}] {message}")
            self.logs = self.logs[-300:]

    def warn(self, message: str) -> None:
        with self._lock:
            self.warnings.append(message)
            self.warnings = self.warnings[-100:]
        self.log(f"Aviso: {message}")

    def cancel(self) -> None:
        if self.status not in TERMINAL_STATUSES:
            self._cancel_event.set()
            self.log("Cancelamento solicitado pelo usuário.")

    def _check_cancelled(self) -> None:
        if self._cancel_event.is_set():
            raise BackupCancelled

    @property
    def backup_root(self) -> Path:
        return backup_target_root(self.source, self.destination)

    def _should_copy(
        self,
        source: Path,
        target: Path,
        source_stat: os.stat_result | None = None,
    ) -> bool:
        if self.mode == "overwrite":
            return True

        try:
            target_stat = target.stat()
        except FileNotFoundError:
            return True
        except OSError:
            return True

        if self.mode == "skip":
            return False

        try:
            source_stat = source_stat or source.stat()
            # A tolerância evita recópias por pequenas diferenças de precisão
            # de timestamp entre sistemas de arquivos.
            return (
                source_stat.st_size != target_stat.st_size
                or source_stat.st_mtime > target_stat.st_mtime + 1.0
            )
        except OSError:
            return True

    def _scan(self) -> tuple[list[PlannedFile], list[Path]]:
        planned: list[PlannedFile] = []
        target_directories: list[Path] = []

        if self.source.is_file():
            source_stat = self.source.stat()
            size = source_stat.st_size
            target = self.destination / self.source.name
            return [
                PlannedFile(
                    self.source,
                    target,
                    size,
                    self._should_copy(self.source, target, source_stat),
                )
            ], []

        backup_root = self.backup_root

        def on_walk_error(exc: OSError) -> None:
            location = getattr(exc, "filename", None) or "uma pasta da origem"
            with self._lock:
                self.failed_files += 1
            self.warn(f"Não foi possível acessar {location}: {exc.strerror or exc}")

        for root, dirs, names in os.walk(self.source, topdown=True, onerror=on_walk_error, followlinks=False):
            self._check_cancelled()
            root_path = Path(root)
            relative = root_path.relative_to(self.source)
            target_dir = backup_root / relative
            target_directories.append(target_dir)

            accessible_dirs: list[str] = []
            for name in dirs:
                candidate = root_path / name
                if candidate.is_symlink():
                    self.warn(f"Link simbólico ignorado: {candidate}")
                else:
                    accessible_dirs.append(name)
            dirs[:] = accessible_dirs

            for name in names:
                self._check_cancelled()
                source_file = root_path / name
                if source_file.is_symlink():
                    self.warn(f"Link simbólico ignorado: {source_file}")
                    continue
                try:
                    source_stat = source_file.stat()
                    size = source_stat.st_size
                except OSError as exc:
                    self.failed_files += 1
                    self.warn(f"Não foi possível ler {source_file}: {exc}")
                    continue

                target = target_dir / name
                planned.append(
                    PlannedFile(
                        source=source_file,
                        target=target,
                        size=size,
                        should_copy=self._should_copy(source_file, target, source_stat),
                    )
                )

        return planned, target_directories

    def _can_use_rsync(self) -> bool:
        """Usa rsync para cópias locais no Linux quando disponível."""
        return (
            type(self) is BackupJob
            and sys.platform.startswith("linux")
            and shutil.which("rsync") is not None
        )

    @staticmethod
    def _parse_rsync_int(text: str) -> int:
        match = RSYNC_INT_RE.search(text)
        return int(match.group(1).replace(",", "")) if match else 0

    def _rsync_command(self) -> list[str]:
        if self.source.is_file():
            self.destination.mkdir(parents=True, exist_ok=True)
            source_arg = str(self.source)
            target_arg = str(self.destination / self.source.name)
        else:
            self.backup_root.mkdir(parents=True, exist_ok=True)
            source_arg = f"{self.source}{os.sep}"
            target_arg = f"{self.backup_root}{os.sep}"

        command = [
            shutil.which("rsync") or "rsync",
            "-rt",
            "--whole-file",
            "--no-inc-recursive",
            "--omit-dir-times",
            "--modify-window=1",
            "--info=progress2,stats2,name0",
            "--protect-args",
        ]
        if self.mode == "skip":
            command.append("--ignore-existing")
        elif self.mode == "overwrite":
            command.append("--ignore-times")
        else:
            # Não substitui uma cópia do destino que seja mais recente.
            command.append("--update")

        command.extend(["--", source_arg, target_arg])
        return command

    def _terminate_native_process(self) -> None:
        process = self._active_process
        if not process or process.poll() is not None:
            return
        try:
            if os.name != "nt":
                os.killpg(process.pid, signal.SIGTERM)
            else:
                process.terminate()
            process.wait(timeout=3)
        except Exception:
            try:
                if os.name != "nt":
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
            except Exception:
                pass

    def _consume_rsync_record(self, record: str, stats: dict[str, int], messages: list[str]) -> None:
        line = record.strip()
        if not line:
            return

        progress = RSYNC_PROGRESS_RE.search(line)
        if progress:
            transferred = int(progress.group(1).replace(",", ""))
            percent = float(progress.group(2))
            copied = int(progress.group(5))
            remaining = int(progress.group(6))
            listed = int(progress.group(7))
            with self._lock:
                self.transferred_bytes = max(self.transferred_bytes, transferred)
                self.copied_files = max(self.copied_files, copied)
                # O total inclui diretórios. Ainda é útil para indicar atividade
                # durante a varredura nativa do rsync.
                self.total_files = max(self.total_files, listed)
                self.processed_files = max(self.processed_files, listed - remaining)
                self._native_percent = percent
            return

        stat_prefixes = {
            "Number of regular files transferred:": "copied_files",
            "Total file size:": "total_bytes",
            "Total transferred file size:": "transfer_total_bytes",
            "Literal data:": "transferred_bytes",
        }
        for prefix, key in stat_prefixes.items():
            if line.startswith(prefix):
                stats[key] = self._parse_rsync_int(line[len(prefix):])
                return

        if line.startswith("Number of files:"):
            regular = re.search(r"reg:\s*([\d,]+)", line)
            if regular:
                stats["total_files"] = int(regular.group(1).replace(",", ""))
            return

        if RSYNC_SIMPLE_PROGRESS_RE.search(line):
            return

        ignored = (
            "Number of created files:",
            "Number of deleted files:",
            "Matched data:",
            "File list size:",
            "File list generation time:",
            "File list transfer time:",
            "Total bytes sent:",
            "Total bytes received:",
            "sent ",
            "total size is ",
            "sending incremental file list",
        )
        if line.startswith(ignored):
            return
        messages.append(line)

    def _run_rsync(self) -> None:
        """Executa a cópia nativa sem reler ou validar cada arquivo.

        O rsync usa, por padrão, um arquivo temporário no mesmo diretório e o
        renomeia ao terminar. Como não usamos ``--inplace`` nem ``--partial``,
        uma interrupção não publica um arquivo final incompleto.
        """
        self.started_at = time.time()
        self.transfer_started_at = self.started_at
        self.status = "scanning"
        self.engine = "rsync"
        self.current_file = str(self.source)
        self.log("Preparando a cópia rápida com rsync...")
        stats: dict[str, int] = {}
        messages: list[str] = []

        try:
            self._check_cancelled()
            command = self._rsync_command()
            env = os.environ.copy()
            env["LC_ALL"] = "C"
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=True,
                bufsize=0,
            )
            self._active_process = process
            self.status = "running"
            self.log("Cópia em andamento com o motor nativo do sistema.")

            assert process.stdout is not None
            fd = process.stdout.fileno()
            pending = b""
            while True:
                if self._cancel_event.is_set():
                    self._terminate_native_process()
                    raise BackupCancelled

                ready, _, _ = select.select([fd], [], [], 0.2)
                if ready:
                    chunk = os.read(fd, 65536)
                    if chunk:
                        pending += chunk
                        parts = re.split(br"[\r\n]+", pending)
                        pending = parts.pop() if parts else b""
                        for part in parts:
                            self._consume_rsync_record(
                                part.decode("utf-8", errors="replace"), stats, messages
                            )
                    elif process.poll() is not None:
                        break
                elif process.poll() is not None:
                    break

            if pending:
                self._consume_rsync_record(
                    pending.decode("utf-8", errors="replace"), stats, messages
                )

            return_code = process.wait()
            with self._lock:
                self.total_files = stats.get("total_files", self.total_files)
                self.copied_files = stats.get("copied_files", self.copied_files)
                self.skipped_files = max(0, self.total_files - self.copied_files)
                self.processed_files = self.total_files
                self.total_bytes = stats.get("total_bytes", self.total_bytes)
                self.processed_bytes = self.total_bytes
                self.transfer_total_bytes = stats.get(
                    "transfer_total_bytes", self.transfer_total_bytes
                )
                self.transferred_bytes = stats.get(
                    "transferred_bytes", self.transferred_bytes
                )
                self._native_percent = 100.0 if return_code in {0, 23, 24} else self._native_percent
                self.current_file = ""

            if return_code == 0:
                self.status = "completed"
                self.log("Backup concluído com sucesso usando rsync.")
            elif return_code in {23, 24}:
                self.status = "completed_with_errors"
                self.failed_files = max(1, self.failed_files)
                detail = messages[-1] if messages else f"rsync finalizou com código {return_code}."
                self.warn(detail)
                self.log("Backup concluído, mas alguns arquivos exigem atenção.")
            else:
                detail = messages[-1] if messages else f"rsync finalizou com código {return_code}."
                raise OSError(detail)

            for message in messages[-20:]:
                if message not in self.warnings:
                    self.log(message)

        except BackupCancelled:
            self.status = "cancelled"
            self.current_file = ""
            self.log("Backup cancelado. O rsync não publicou arquivos incompletos.")
        except Exception as exc:
            self.status = "failed"
            self.error = str(exc)
            self.current_file = ""
            self.log(f"Erro fatal no rsync: {exc}")
        finally:
            self._terminate_native_process()
            self._active_process = None
            self.finished_at = time.time()
            if self.on_finish:
                try:
                    self.on_finish(self)
                except Exception as exc:
                    self.log(f"Não foi possível registrar o resultado da execução: {exc}")

    def _check_free_space(self, required_bytes: int) -> None:
        if required_bytes <= 0:
            return
        free_bytes = shutil.disk_usage(self.destination).free
        # Reserva pequena para metadados e variações durante a execução,
        # sem impedir backups pequenos em discos quase cheios.
        reserve = min(32 * 1024 * 1024, max(1024 * 1024, int(required_bytes * 0.02)))
        if free_bytes < required_bytes + reserve:
            needed = required_bytes + reserve - free_bytes
            raise OSError(
                f"Espaço insuficiente no destino. Faltam aproximadamente {self._format_bytes(needed)}."
            )

    @staticmethod
    def _format_bytes(value: int) -> str:
        units = ("B", "KB", "MB", "GB", "TB")
        amount = float(value)
        unit = units[0]
        for unit in units:
            if amount < 1024 or unit == units[-1]:
                break
            amount /= 1024
        return f"{amount:.1f} {unit}"

    def _copy_file_once(self, source: Path, target: Path) -> None:
        """Fallback portátil: cópia simples para temporário e troca atômica.

        Não há releitura, hash, comparação de amostras ou fsync. O retorno bem
        sucedido de ``shutil.copyfile`` é suficiente para publicar o arquivo.
        """
        target.parent.mkdir(parents=True, exist_ok=True)
        temp_target = target.with_name(f".{target.name}.{self.job_id}.part")
        temp_target.unlink(missing_ok=True)
        transferred_before = self.transferred_bytes

        try:
            self._check_cancelled()
            size = source.stat().st_size
            shutil.copyfile(source, temp_target)
            self._add_transferred_bytes(size)
            try:
                shutil.copystat(source, temp_target)
            except OSError as exc:
                self.warn(
                    f"Arquivo copiado, mas os metadados não puderam ser preservados: "
                    f"{source.name} ({exc})"
                )
            self._check_cancelled()
            os.replace(temp_target, target)
        except Exception:
            with self._lock:
                self.transferred_bytes = transferred_before
            temp_target.unlink(missing_ok=True)
            raise

    def _add_transferred_bytes(self, value: int) -> None:
        if value <= 0:
            return
        with self._lock:
            self.transferred_bytes += value

    def _copy_file(self, source: Path, target: Path) -> None:
        last_error: Exception | None = None
        transferred_before = self.transferred_bytes

        for attempt in range(1, COPY_RETRIES + 1):
            self._check_cancelled()
            try:
                self._copy_file_once(source, target)
                return
            except BackupCancelled:
                raise
            except Exception as exc:
                last_error = exc
                # Remove bytes da tentativa incompleta da métrica de transferência.
                with self._lock:
                    self.transferred_bytes = transferred_before
                if attempt < COPY_RETRIES:
                    self.log(f"Nova tentativa para {source.name} após erro: {exc}")
                    time.sleep(0.25)

        assert last_error is not None
        raise last_error

    def run(self) -> None:
        if self._can_use_rsync():
            self._run_rsync()
            return

        self.started_at = time.time()
        self.status = "scanning"
        self.log("Analisando a origem e planejando a cópia...")

        try:
            planned, target_directories = self._scan()
            transfer_total = sum(item.size for item in planned if item.should_copy)
            with self._lock:
                self.total_files = len(planned) + self.failed_files
                # Falhas encontradas durante a varredura já foram processadas,
                # embora não tenham tamanho conhecido para a barra de bytes.
                self.processed_files = self.failed_files
                self.total_bytes = sum(item.size for item in planned)
                self.transfer_total_bytes = transfer_total

            self._check_free_space(transfer_total)
            self._check_cancelled()

            # Preserva também pastas vazias no fallback portátil.
            for directory in target_directories:
                self._check_cancelled()
                try:
                    directory.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    with self._lock:
                        self.failed_files += 1
                        self.total_files += 1
                        self.processed_files += 1
                    self.warn(f"Não foi possível criar a pasta {directory}: {exc}")

            with self._lock:
                self.status = "running"
                self.transfer_started_at = time.time()
            self.log(
                f"Planejamento concluído: {len(planned)} arquivo(s), "
                f"{self._format_bytes(transfer_total)} para copiar."
            )

            for item in planned:
                self._check_cancelled()
                with self._lock:
                    self.current_file = str(item.source)

                if not item.should_copy:
                    with self._lock:
                        self.skipped_files += 1
                        self.processed_files += 1
                        self.processed_bytes += item.size
                        processed_files = self.processed_files
                    if processed_files % 250 == 0:
                        self.log(f"Progresso: {processed_files}/{self.total_files} arquivos processados.")
                    continue

                try:
                    self._copy_file(item.source, item.target)
                except BackupCancelled:
                    raise
                except Exception as exc:
                    with self._lock:
                        self.failed_files += 1
                        self.processed_files += 1
                        self.processed_bytes += item.size
                    self.warn(f"Falha ao copiar {item.source}: {exc}")
                    continue

                with self._lock:
                    self.copied_files += 1
                    self.processed_files += 1
                    self.processed_bytes += item.size
                    processed_files = self.processed_files
                if processed_files % 250 == 0:
                    self.log(f"Progresso: {processed_files}/{self.total_files} arquivos processados.")

            with self._lock:
                self.current_file = ""
                self.status = "completed_with_errors" if self.failed_files else "completed"
            if self.failed_files:
                self.log(f"Backup finalizado com {self.failed_files} falha(s).")
            else:
                self.log("Backup concluído com sucesso.")

        except BackupCancelled:
            with self._lock:
                self.status = "cancelled"
                self.current_file = ""
            self.log("Backup cancelado. Arquivos temporários incompletos foram removidos.")
        except Exception as exc:
            with self._lock:
                self.status = "failed"
                self.error = str(exc)
                self.current_file = ""
            self.log(f"Erro fatal: {exc}")
        finally:
            self.finished_at = time.time()
            if self.on_finish:
                try:
                    self.on_finish(self)
                except Exception as exc:
                    self.log(f"Não foi possível registrar o resultado da execução: {exc}")

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            percent = (
                self._native_percent
                if self._native_percent is not None
                else (
                    min(100.0, self.processed_bytes / self.total_bytes * 100)
                    if self.total_bytes
                    else (100.0 if self.status in {"completed", "completed_with_errors"} else 0.0)
                )
            )
            elapsed = (
                (self.finished_at or time.time()) - self.started_at
                if self.started_at
                else 0.0
            )
            transfer_elapsed = (
                (self.finished_at or time.time()) - self.transfer_started_at
                if self.transfer_started_at
                else 0.0
            )
            speed = self.transferred_bytes / transfer_elapsed if transfer_elapsed > 0 else 0.0
            return {
                "job_id": self.job_id,
                "status": self.status,
                "source": str(self.source),
                "destination": str(self.destination),
                "backup_root": str(self.backup_root),
                "mode": self.mode,
                "engine": self.engine,
                "total_bytes": self.total_bytes,
                "processed_bytes": self.processed_bytes,
                "transfer_total_bytes": self.transfer_total_bytes,
                "transferred_bytes": self.transferred_bytes,
                "total_files": self.total_files,
                "processed_files": self.processed_files,
                "copied_files": self.copied_files,
                "skipped_files": self.skipped_files,
                "failed_files": self.failed_files,
                "current_file": self.current_file,
                "error": self.error,
                "percent": round(percent, 2),
                "elapsed_seconds": round(elapsed, 1),
                "speed_bytes": speed,
                "logs": list(self.logs),
                "warnings": list(self.warnings),
            }


class MultiSourceBackupJob:
    """Executa várias origens em sequência para um único destino.

    Cada origem usa as mesmas regras de :class:`BackupJob` e é armazenada no
    destino com seu próprio nome. Dessa forma, por exemplo, ``Desktop`` e
    ``Documents`` são gravados como duas pastas irmãs no destino escolhido.
    """

    def __init__(
        self,
        job_id: str,
        sources: list[Path],
        destination: Path,
        mode: str = "update",
    ) -> None:
        self.job_id = job_id
        self.sources = list(sources)
        self.destination = destination
        self.mode = mode
        self.status = "preparing"
        self.current_index = 0
        self.current_source: Path | None = None
        self.current_job: BackupJob | None = None
        self.started_at: float | None = None
        self.finished_at: float | None = None
        self.results: list[dict[str, Any]] = []
        self.logs: list[str] = []
        self.error: str | None = None
        self._cancel_event = threading.Event()
        self._lock = threading.RLock()

    def log(self, message: str) -> None:
        timestamp = time.strftime("%H:%M:%S")
        with self._lock:
            self.logs.append(f"[{timestamp}] {message}")
            self.logs = self.logs[-500:]

    def cancel(self) -> None:
        if self.status in TERMINAL_STATUSES:
            return
        self._cancel_event.set()
        self.log("Cancelamento solicitado pelo usuário.")
        with self._lock:
            current = self.current_job
        if current and current.status not in TERMINAL_STATUSES:
            current.cancel()

    @property
    def warnings(self) -> list[str]:
        warnings: list[str] = []
        for item in self.results:
            snapshot = item.get("snapshot") or {}
            warnings.extend(snapshot.get("warnings") or [])
        with self._lock:
            current = self.current_job.snapshot() if self.current_job else None
        if current and current.get("status") not in TERMINAL_STATUSES:
            warnings.extend(current.get("warnings") or [])
        return warnings[-200:]

    @property
    def failed_files(self) -> int:
        return int(self.snapshot().get("failed_files") or 0)

    def run(self) -> None:
        self.started_at = time.time()
        self.status = "running"
        self.log(f"Backup iniciado com {len(self.sources)} origem(ns).")

        try:
            for index, source in enumerate(self.sources, start=1):
                if self._cancel_event.is_set():
                    break

                with self._lock:
                    self.current_index = index
                    self.current_source = source

                self.log(f"Origem {index}/{len(self.sources)}: {source}")
                job = BackupJob(
                    job_id=f"{self.job_id}-{index}",
                    source=source,
                    destination=self.destination,
                    mode=self.mode,
                )
                with self._lock:
                    self.current_job = job

                job.run()
                snapshot = job.snapshot()
                with self._lock:
                    self.results.append(
                        {
                            "source": str(source),
                            "status": job.status,
                            "error": job.error,
                            "snapshot": snapshot,
                        }
                    )
                    self.logs.extend(
                        f"[{source.name or source}] {line}"
                        for line in snapshot.get("logs", [])[-160:]
                    )
                    self.logs = self.logs[-500:]
                    self.current_job = None

                if job.status == "failed" and not self.error:
                    self.error = job.error or f"Falha ao processar {source}."
                self.log(f"Origem finalizada: {job.status}.")

                if self._cancel_event.is_set() or job.status == "cancelled":
                    self._cancel_event.set()
                    break

            with self._lock:
                self.current_job = None
                self.current_source = None

            if self._cancel_event.is_set():
                self.status = "cancelled"
                self.log("Backup cancelado. As origens ainda não iniciadas não foram processadas.")
            else:
                problematic = [item for item in self.results if item["status"] != "completed"]
                self.status = "completed_with_errors" if problematic else "completed"
                if problematic:
                    self.log(f"Backup concluído com atenção em {len(problematic)} origem(ns).")
                else:
                    self.log("Todas as origens foram concluídas com sucesso.")
        except Exception as exc:
            self.error = str(exc)
            self.status = "failed"
            self.log(f"Erro inesperado no backup com múltiplas origens: {exc}")
        finally:
            self.finished_at = time.time()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            current_snapshot = self.current_job.snapshot() if self.current_job else None
            results = list(self.results)
            total_sources = len(self.sources)
            processed_sources = len(results)

            current_fraction = 0.0
            if current_snapshot and current_snapshot.get("status") not in TERMINAL_STATUSES:
                current_fraction = float(current_snapshot.get("percent") or 0) / 100.0
            percent = (
                min(100.0, ((processed_sources + current_fraction) / total_sources) * 100)
                if total_sources
                else 100.0
            )
            if self.status in {"completed", "completed_with_errors"}:
                percent = 100.0

            snapshots = [item.get("snapshot") for item in results if item.get("snapshot")]
            if current_snapshot and current_snapshot.get("status") not in TERMINAL_STATUSES:
                snapshots.append(current_snapshot)

            def total_metric(key: str) -> float:
                return sum(float(item.get(key) or 0) for item in snapshots)

            elapsed = (
                (self.finished_at or time.time()) - self.started_at
                if self.started_at
                else 0.0
            )
            combined_logs = list(self.logs)
            if current_snapshot and self.current_source:
                combined_logs.extend(
                    f"[{self.current_source.name or self.current_source}] {line}"
                    for line in current_snapshot.get("logs", [])[-140:]
                )

            current_source = str(self.current_source) if self.current_source else ""
            current_file = current_snapshot.get("current_file", "") if current_snapshot else ""
            current_backup_root = current_snapshot.get("backup_root", "") if current_snapshot else ""
            warnings: list[str] = []
            for snapshot in snapshots:
                warnings.extend(snapshot.get("warnings") or [])

            return {
                "job_id": self.job_id,
                "status": self.status,
                "phase": current_snapshot.get("status") if current_snapshot else self.status,
                "source": current_source,
                "sources": [str(source) for source in self.sources],
                "source_count": total_sources,
                "processed_sources": processed_sources,
                "current_source_index": self.current_index,
                "current_source": current_source,
                "destination": str(self.destination),
                "backup_root": current_backup_root or str(self.destination),
                "mode": self.mode,
                "total_bytes": int(total_metric("total_bytes")),
                "processed_bytes": int(total_metric("processed_bytes")),
                "transfer_total_bytes": int(total_metric("transfer_total_bytes")),
                "transferred_bytes": int(total_metric("transferred_bytes")),
                "total_files": int(total_metric("total_files")),
                "processed_files": int(total_metric("processed_files")),
                "copied_files": int(total_metric("copied_files")),
                "skipped_files": int(total_metric("skipped_files")),
                "failed_files": int(total_metric("failed_files")),
                "current_file": current_file,
                "error": self.error or (current_snapshot.get("error") if current_snapshot else None),
                "percent": round(percent, 2),
                "elapsed_seconds": round(elapsed, 1),
                "speed_bytes": float(current_snapshot.get("speed_bytes") or 0) if current_snapshot else 0.0,
                "logs": combined_logs[-500:],
                "warnings": warnings[-200:],
                "source_results": results,
            }


class JobRegistry:
    def __init__(self, max_jobs: int = 30) -> None:
        self._jobs: dict[str, BackupJob] = {}
        self._lock = threading.RLock()
        self.max_jobs = max_jobs

    def add(self, job: BackupJob) -> None:
        with self._lock:
            self._cleanup()
            self._jobs[job.job_id] = job

    def get(self, job_id: str) -> BackupJob | None:
        with self._lock:
            return self._jobs.get(job_id)

    def active(self) -> BackupJob | None:
        with self._lock:
            return next(
                (job for job in self._jobs.values() if job.status not in TERMINAL_STATUSES),
                None,
            )

    def _cleanup(self) -> None:
        if len(self._jobs) < self.max_jobs:
            return
        finished = sorted(
            (job for job in self._jobs.values() if job.status in TERMINAL_STATUSES),
            key=lambda job: job.finished_at or 0,
        )
        while len(self._jobs) >= self.max_jobs and finished:
            oldest = finished.pop(0)
            self._jobs.pop(oldest.job_id, None)
