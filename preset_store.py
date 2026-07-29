from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


class PresetStore:
    """Armazenamento JSON atômico para presets de backup.

    A estrutura atual usa ``sources`` como lista. Presets antigos que possuam
    apenas ``source`` continuam sendo aceitos e são normalizados na leitura.
    """

    def __init__(self, file_path: Path) -> None:
        self.file_path = file_path
        self._lock = threading.RLock()
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.file_path.exists():
            self._write([])

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _normalize_sources(item: dict[str, Any]) -> list[str]:
        raw_sources = item.get("sources")
        if isinstance(raw_sources, list):
            values = [str(value).strip() for value in raw_sources if str(value).strip()]
        else:
            legacy_source = str(item.get("source") or "").strip()
            values = [legacy_source] if legacy_source else []

        # Mantém a ordem informada e remove duplicidades literais.
        return list(dict.fromkeys(values))

    def _normalize_item(self, item: dict[str, Any]) -> dict[str, Any]:
        normalized = dict(item)
        sources = self._normalize_sources(normalized)
        normalized["sources"] = sources
        # Campo legado mantido para integrações antigas; representa a primeira origem.
        normalized["source"] = sources[0] if sources else ""
        return normalized

    def _read(self) -> list[dict[str, Any]]:
        try:
            content = self.file_path.read_text(encoding="utf-8")
            data = json.loads(content or "[]")
            if not isinstance(data, list):
                raise ValueError("O conteúdo precisa ser uma lista.")
            return [self._normalize_item(item) for item in data if isinstance(item, dict)]
        except FileNotFoundError:
            return []
        except (OSError, json.JSONDecodeError, ValueError):
            # Preserva o conteúdo problemático em vez de apagá-lo silenciosamente.
            timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            corrupt_copy = self.file_path.with_name(f"presets-corrompido-{timestamp}.json")
            try:
                if self.file_path.exists() and not corrupt_copy.exists():
                    self.file_path.replace(corrupt_copy)
                self._write([])
            except OSError:
                pass
            return []

    def _write(self, presets: list[dict[str, Any]]) -> None:
        serializable: list[dict[str, Any]] = []
        for item in presets:
            normalized = self._normalize_item(item)
            # O JSON novo grava apenas ``sources``; ``source`` é derivado na leitura.
            normalized.pop("source", None)
            serializable.append(normalized)

        temp = self.file_path.with_name(f".{self.file_path.name}.tmp")
        temp.write_text(
            json.dumps(serializable, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temp.replace(self.file_path)

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            return sorted(
                self._read(),
                key=lambda item: (item.get("updated_at") or item.get("created_at") or ""),
                reverse=True,
            )

    def get(self, preset_id: str) -> dict[str, Any] | None:
        with self._lock:
            return next((item for item in self._read() if item.get("id") == preset_id), None)

    def create(
        self,
        *,
        name: str,
        destination: str,
        mode: str,
        sources: Iterable[str] | None = None,
        source: str | None = None,
    ) -> dict[str, Any]:
        source_values = list(sources or ([] if source is None else [source]))
        normalized_sources = [str(value).strip() for value in source_values if str(value).strip()]

        with self._lock:
            items = self._read()
            now = self._now()
            preset = {
                "id": uuid.uuid4().hex,
                "name": name,
                "sources": list(dict.fromkeys(normalized_sources)),
                "destination": destination,
                "mode": mode,
                "created_at": now,
                "updated_at": now,
                "last_run_at": None,
                "last_status": None,
                "last_error": None,
            }
            items.append(preset)
            self._write(items)
            return self._normalize_item(preset)

    def update(
        self,
        preset_id: str,
        *,
        name: str,
        destination: str,
        mode: str,
        sources: Iterable[str] | None = None,
        source: str | None = None,
    ) -> dict[str, Any] | None:
        source_values = list(sources or ([] if source is None else [source]))
        normalized_sources = [str(value).strip() for value in source_values if str(value).strip()]

        with self._lock:
            items = self._read()
            for preset in items:
                if preset.get("id") == preset_id:
                    preset.update(
                        {
                            "name": name,
                            "sources": list(dict.fromkeys(normalized_sources)),
                            "destination": destination,
                            "mode": mode,
                            "updated_at": self._now(),
                        }
                    )
                    self._write(items)
                    return self._normalize_item(preset)
            return None

    def delete(self, preset_id: str) -> bool:
        with self._lock:
            items = self._read()
            filtered = [item for item in items if item.get("id") != preset_id]
            if len(filtered) == len(items):
                return False
            self._write(filtered)
            return True

    def duplicate(self, preset_id: str) -> dict[str, Any] | None:
        original = self.get(preset_id)
        if not original:
            return None
        return self.create(
            name=f"{original['name']} (cópia)",
            sources=original.get("sources") or [original.get("source", "")],
            destination=original["destination"],
            mode=original["mode"],
        )

    def mark_run(self, preset_id: str, *, status: str, error: str | None = None) -> None:
        with self._lock:
            items = self._read()
            for preset in items:
                if preset.get("id") == preset_id:
                    preset["last_run_at"] = self._now()
                    preset["last_status"] = status
                    preset["last_error"] = error
                    self._write(items)
                    return
