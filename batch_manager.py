from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from backup_manager import BackupJob, MultiSourceBackupJob, TERMINAL_STATUSES

BATCH_TERMINAL_STATUSES = {"completed", "completed_with_errors", "cancelled", "failed"}

PresetLoader = Callable[[str], dict[str, Any] | None]
PresetPreparer = Callable[[dict[str, Any]], tuple[list[Path] | Path, Path, str]]
PresetMarker = Callable[..., None]


@dataclass
class BackupBatch:
    """Executa uma lista de presets em sequência dentro do servidor local."""

    batch_id: str
    preset_ids: list[str]
    load_preset: PresetLoader
    prepare_preset: PresetPreparer
    mark_preset_run: PresetMarker

    status: str = "queued"
    current_index: int = 0
    current_preset_id: str | None = None
    current_preset_name: str = ""
    current_job: BackupJob | MultiSourceBackupJob | None = None
    started_at: float | None = None
    finished_at: float | None = None
    results: list[dict[str, Any]] = field(default_factory=list)
    logs: list[str] = field(default_factory=list)
    error: str | None = None

    _cancel_event: threading.Event = field(default_factory=threading.Event)
    _lock: threading.RLock = field(default_factory=threading.RLock)

    def log(self, message: str) -> None:
        timestamp = time.strftime("%H:%M:%S")
        with self._lock:
            self.logs.append(f"[{timestamp}] {message}")
            self.logs = self.logs[-500:]

    def cancel(self) -> None:
        if self.status in BATCH_TERMINAL_STATUSES:
            return
        self._cancel_event.set()
        self.log("Cancelamento da fila solicitado pelo usuário.")
        with self._lock:
            job = self.current_job
        if job and job.status not in TERMINAL_STATUSES:
            job.cancel()

    def _record_result(
        self,
        *,
        preset_id: str,
        name: str,
        status: str,
        error: str | None = None,
        snapshot: dict[str, Any] | None = None,
    ) -> None:
        result = {
            "preset_id": preset_id,
            "name": name,
            "status": status,
            "error": error,
            "snapshot": snapshot,
        }
        with self._lock:
            self.results.append(result)

    def run(self) -> None:
        self.started_at = time.time()
        self.status = "running"
        self.log(f"Fila iniciada com {len(self.preset_ids)} backup(s).")

        try:
            for index, preset_id in enumerate(self.preset_ids, start=1):
                if self._cancel_event.is_set():
                    break

                with self._lock:
                    self.current_index = index
                    self.current_preset_id = preset_id
                    self.current_preset_name = ""
                    self.current_job = None

                preset = self.load_preset(preset_id)
                if not preset:
                    message = "Backup salvo não encontrado."
                    self.log(f"Item {index}: {message}")
                    self._record_result(
                        preset_id=preset_id,
                        name="Backup não encontrado",
                        status="failed",
                        error=message,
                    )
                    continue

                name = str(preset.get("name") or "Backup sem nome")
                with self._lock:
                    self.current_preset_name = name
                self.log(f"Iniciando {index}/{len(self.preset_ids)}: {name}")

                try:
                    prepared_sources, destination, mode = self.prepare_preset(preset)
                    sources = (
                        [prepared_sources]
                        if isinstance(prepared_sources, Path)
                        else list(prepared_sources)
                    )
                except Exception as exc:
                    message = str(exc)
                    self.mark_preset_run(preset_id, status="failed", error=message)
                    self._record_result(
                        preset_id=preset_id,
                        name=name,
                        status="failed",
                        error=message,
                    )
                    self.log(f"Não foi possível iniciar “{name}”: {message}")
                    continue

                job = MultiSourceBackupJob(
                    job_id=uuid.uuid4().hex,
                    sources=sources,
                    destination=destination,
                    mode=mode,
                )
                with self._lock:
                    self.current_job = job

                job.run()
                snapshot = job.snapshot()
                result_error = job.error or (
                    job.warnings[0] if job.failed_files and job.warnings else None
                )
                self.mark_preset_run(preset_id, status=job.status, error=result_error)
                self._record_result(
                    preset_id=preset_id,
                    name=name,
                    status=job.status,
                    error=result_error,
                    snapshot=snapshot,
                )
                with self._lock:
                    self.logs.extend(
                        f"[{name}] {line}"
                        for line in snapshot.get("logs", [])[-140:]
                    )
                    self.logs = self.logs[-500:]
                    self.current_job = None
                self.log(f"Finalizado “{name}”: {job.status}.")

                if self._cancel_event.is_set():
                    break

            with self._lock:
                self.current_job = None
                self.current_preset_id = None
                self.current_preset_name = ""

            if self._cancel_event.is_set():
                self.status = "cancelled"
                self.log("Fila cancelada. Backups ainda não iniciados foram mantidos sem alteração.")
            else:
                problematic = [
                    item for item in self.results
                    if item["status"] != "completed"
                ]
                self.status = "completed_with_errors" if problematic else "completed"
                if problematic:
                    self.log(f"Fila concluída com {len(problematic)} item(ns) que exigem atenção.")
                else:
                    self.log("Todos os backups da fila foram concluídos com sucesso.")

        except Exception as exc:
            self.error = str(exc)
            self.status = "failed"
            self.log(f"Erro inesperado na fila: {exc}")
        finally:
            self.finished_at = time.time()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            current_snapshot = self.current_job.snapshot() if self.current_job else None
            results = list(self.results)
            total = len(self.preset_ids)
            processed = len(results)
            current_fraction = 0.0
            if current_snapshot and current_snapshot.get("status") not in TERMINAL_STATUSES:
                current_fraction = float(current_snapshot.get("percent") or 0) / 100.0
            overall_percent = (
                min(100.0, ((processed + current_fraction) / total) * 100)
                if total
                else 100.0
            )
            if self.status in {"completed", "completed_with_errors"}:
                overall_percent = 100.0

            snapshots = [item.get("snapshot") for item in results if item.get("snapshot")]
            if current_snapshot and current_snapshot.get("status") not in TERMINAL_STATUSES:
                snapshots.append(current_snapshot)

            def total_metric(key: str) -> float:
                return sum(float(item.get(key) or 0) for item in snapshots)

            successful = sum(1 for item in results if item["status"] == "completed")
            attention = sum(1 for item in results if item["status"] != "completed")
            elapsed = (
                (self.finished_at or time.time()) - self.started_at
                if self.started_at
                else 0.0
            )

            combined_logs = list(self.logs)
            if current_snapshot:
                combined_logs.extend(
                    f"[{self.current_preset_name}] {line}"
                    for line in current_snapshot.get("logs", [])[-120:]
                )

            return {
                "batch_id": self.batch_id,
                "status": self.status,
                "preset_ids": list(self.preset_ids),
                "total_backups": total,
                "processed_backups": processed,
                "successful_backups": successful,
                "attention_backups": attention,
                "current_index": self.current_index,
                "current_preset_id": self.current_preset_id,
                "current_preset_name": self.current_preset_name,
                "current_job": current_snapshot,
                "results": results,
                "percent": round(overall_percent, 2),
                "elapsed_seconds": round(elapsed, 1),
                "processed_files": int(total_metric("processed_files")),
                "total_files": int(total_metric("total_files")),
                "copied_files": int(total_metric("copied_files")),
                "skipped_files": int(total_metric("skipped_files")),
                "failed_files": int(total_metric("failed_files")),
                "transferred_bytes": int(total_metric("transferred_bytes")),
                "transfer_total_bytes": int(total_metric("transfer_total_bytes")),
                "speed_bytes": float(current_snapshot.get("speed_bytes") or 0) if current_snapshot else 0.0,
                "logs": combined_logs[-500:],
                "error": self.error,
            }


class BatchRegistry:
    def __init__(self, max_batches: int = 20) -> None:
        self._batches: dict[str, BackupBatch] = {}
        self._lock = threading.RLock()
        self.max_batches = max_batches

    def add(self, batch: BackupBatch) -> None:
        with self._lock:
            self._cleanup()
            self._batches[batch.batch_id] = batch

    def get(self, batch_id: str) -> BackupBatch | None:
        with self._lock:
            return self._batches.get(batch_id)

    def active(self) -> BackupBatch | None:
        with self._lock:
            return next(
                (batch for batch in self._batches.values() if batch.status not in BATCH_TERMINAL_STATUSES),
                None,
            )

    def _cleanup(self) -> None:
        if len(self._batches) < self.max_batches:
            return
        finished = sorted(
            (
                batch for batch in self._batches.values()
                if batch.status in BATCH_TERMINAL_STATUSES
            ),
            key=lambda batch: batch.finished_at or 0,
        )
        while len(self._batches) >= self.max_batches and finished:
            oldest = finished.pop(0)
            self._batches.pop(oldest.batch_id, None)
