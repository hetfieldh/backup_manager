from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


class BackupDatabase:
    """Persistência SQLite do aplicativo.

    Cada operação abre uma conexão curta. Isso evita compartilhar conexões
    entre as threads do Flask e da fila de backup.
    """

    def __init__(self, file_path: Path) -> None:
        self.file_path = Path(file_path)
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialize()

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.file_path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._lock, self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS profiles (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
                    target_path TEXT NOT NULL,
                    base_relative TEXT NOT NULL DEFAULT '',
                    marker_id TEXT NOT NULL UNIQUE,
                    volume_id TEXT,
                    volume_label TEXT,
                    filesystem TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS backup_presets (
                    id TEXT PRIMARY KEY,
                    profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    destination_subdirectory TEXT NOT NULL DEFAULT '',
                    mode TEXT NOT NULL CHECK (mode IN ('update', 'skip', 'overwrite')),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_run_at TEXT,
                    last_status TEXT,
                    last_error TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_backup_presets_profile
                ON backup_presets(profile_id, updated_at DESC);

                CREATE TABLE IF NOT EXISTS backup_sources (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    preset_id TEXT NOT NULL REFERENCES backup_presets(id) ON DELETE CASCADE,
                    position INTEGER NOT NULL,
                    source_path TEXT NOT NULL,
                    UNIQUE(preset_id, position)
                );

                CREATE TABLE IF NOT EXISTS backup_runs (
                    id TEXT PRIMARY KEY,
                    preset_id TEXT REFERENCES backup_presets(id) ON DELETE SET NULL,
                    profile_id TEXT REFERENCES profiles(id) ON DELETE SET NULL,
                    preset_name TEXT NOT NULL,
                    profile_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error TEXT,
                    finished_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_backup_runs_finished
                ON backup_runs(finished_at DESC);
                """
            )

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    # Perfis -----------------------------------------------------------------
    def list_profiles(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT p.*, COUNT(b.id) AS backup_count
                FROM profiles p
                LEFT JOIN backup_presets b ON b.profile_id = p.id
                GROUP BY p.id
                ORDER BY p.name COLLATE NOCASE
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def get_profile(self, profile_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT p.*, COUNT(b.id) AS backup_count
                FROM profiles p
                LEFT JOIN backup_presets b ON b.profile_id = p.id
                WHERE p.id = ?
                GROUP BY p.id
                """,
                (profile_id,),
            ).fetchone()
        return self._row(row)

    def create_profile(
        self,
        *,
        profile_id: str,
        name: str,
        target_path: str,
        base_relative: str,
        marker_id: str,
        volume_id: str = "",
        volume_label: str = "",
        filesystem: str = "",
    ) -> dict[str, Any]:
        now = self._now()
        try:
            with self._lock, self._connect() as connection:
                connection.execute(
                    """
                    INSERT INTO profiles (
                        id, name, target_path, base_relative, marker_id,
                        volume_id, volume_label, filesystem, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        profile_id,
                        name,
                        target_path,
                        base_relative,
                        marker_id,
                        volume_id,
                        volume_label,
                        filesystem,
                        now,
                        now,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError("Já existe um perfil com este nome ou destino vinculado.") from exc
        profile = self.get_profile(profile_id)
        if not profile:
            raise RuntimeError("Não foi possível criar o perfil.")
        return profile

    def update_profile(
        self,
        profile_id: str,
        *,
        name: str,
        target_path: str,
        base_relative: str,
        volume_id: str = "",
        volume_label: str = "",
        filesystem: str = "",
    ) -> dict[str, Any] | None:
        try:
            with self._lock, self._connect() as connection:
                cursor = connection.execute(
                    """
                    UPDATE profiles
                    SET name = ?, target_path = ?, base_relative = ?, volume_id = ?,
                        volume_label = ?, filesystem = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        name,
                        target_path,
                        base_relative,
                        volume_id,
                        volume_label,
                        filesystem,
                        self._now(),
                        profile_id,
                    ),
                )
                if cursor.rowcount == 0:
                    return None
        except sqlite3.IntegrityError as exc:
            raise ValueError("Já existe um perfil com este nome.") from exc
        return self.get_profile(profile_id)

    def delete_profile(self, profile_id: str) -> bool:
        with self._lock, self._connect() as connection:
            cursor = connection.execute("DELETE FROM profiles WHERE id = ?", (profile_id,))
            return cursor.rowcount > 0

    # Backups ----------------------------------------------------------------
    def _sources(self, connection: sqlite3.Connection, preset_id: str) -> list[str]:
        rows = connection.execute(
            "SELECT source_path FROM backup_sources WHERE preset_id = ? ORDER BY position",
            (preset_id,),
        ).fetchall()
        return [str(row["source_path"]) for row in rows]

    def _preset_from_row(self, connection: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        sources = self._sources(connection, str(item["id"]))
        item["sources"] = sources
        item["source"] = sources[0] if sources else ""
        return item

    def list(self, profile_id: str | None = None) -> list[dict[str, Any]]:
        query = """
            SELECT b.*, p.name AS profile_name, p.target_path AS profile_target_path,
                   p.marker_id AS profile_marker_id, p.base_relative AS profile_base_relative
            FROM backup_presets b
            JOIN profiles p ON p.id = b.profile_id
        """
        parameters: tuple[Any, ...] = ()
        if profile_id:
            query += " WHERE b.profile_id = ?"
            parameters = (profile_id,)
        query += " ORDER BY b.updated_at DESC, b.name COLLATE NOCASE"
        with self._connect() as connection:
            rows = connection.execute(query, parameters).fetchall()
            return [self._preset_from_row(connection, row) for row in rows]

    def get(self, preset_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT b.*, p.name AS profile_name, p.target_path AS profile_target_path,
                       p.marker_id AS profile_marker_id, p.base_relative AS profile_base_relative
                FROM backup_presets b
                JOIN profiles p ON p.id = b.profile_id
                WHERE b.id = ?
                """,
                (preset_id,),
            ).fetchone()
            return self._preset_from_row(connection, row) if row else None

    @staticmethod
    def _normalized_sources(sources: Iterable[str]) -> list[str]:
        values = [str(value).strip() for value in sources if str(value).strip()]
        return list(dict.fromkeys(values))

    def create(
        self,
        *,
        profile_id: str,
        name: str,
        destination_subdirectory: str,
        mode: str,
        sources: Iterable[str],
    ) -> dict[str, Any]:
        preset_id = uuid.uuid4().hex
        now = self._now()
        normalized_sources = self._normalized_sources(sources)
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                INSERT INTO backup_presets (
                    id, profile_id, name, destination_subdirectory, mode,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (preset_id, profile_id, name, destination_subdirectory, mode, now, now),
            )
            connection.executemany(
                "INSERT INTO backup_sources (preset_id, position, source_path) VALUES (?, ?, ?)",
                [(preset_id, index, source) for index, source in enumerate(normalized_sources)],
            )
        preset = self.get(preset_id)
        if not preset:
            raise RuntimeError("Não foi possível criar o backup.")
        return preset

    def update(
        self,
        preset_id: str,
        *,
        profile_id: str,
        name: str,
        destination_subdirectory: str,
        mode: str,
        sources: Iterable[str],
    ) -> dict[str, Any] | None:
        normalized_sources = self._normalized_sources(sources)
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE backup_presets
                SET profile_id = ?, name = ?, destination_subdirectory = ?,
                    mode = ?, updated_at = ?
                WHERE id = ?
                """,
                (profile_id, name, destination_subdirectory, mode, self._now(), preset_id),
            )
            if cursor.rowcount == 0:
                return None
            connection.execute("DELETE FROM backup_sources WHERE preset_id = ?", (preset_id,))
            connection.executemany(
                "INSERT INTO backup_sources (preset_id, position, source_path) VALUES (?, ?, ?)",
                [(preset_id, index, source) for index, source in enumerate(normalized_sources)],
            )
        return self.get(preset_id)

    def delete(self, preset_id: str) -> bool:
        with self._lock, self._connect() as connection:
            cursor = connection.execute("DELETE FROM backup_presets WHERE id = ?", (preset_id,))
            return cursor.rowcount > 0

    def duplicate(self, preset_id: str) -> dict[str, Any] | None:
        original = self.get(preset_id)
        if not original:
            return None
        return self.create(
            profile_id=str(original["profile_id"]),
            name=f"{original['name']} (cópia)",
            sources=original.get("sources") or [],
            destination_subdirectory=str(original.get("destination_subdirectory") or ""),
            mode=str(original["mode"]),
        )

    def mark_run(self, preset_id: str, *, status: str, error: str | None = None) -> None:
        now = self._now()
        with self._lock, self._connect() as connection:
            row = connection.execute(
                """
                SELECT b.name AS preset_name, b.profile_id, p.name AS profile_name
                FROM backup_presets b JOIN profiles p ON p.id = b.profile_id
                WHERE b.id = ?
                """,
                (preset_id,),
            ).fetchone()
            if not row:
                return
            connection.execute(
                """
                UPDATE backup_presets
                SET last_run_at = ?, last_status = ?, last_error = ?
                WHERE id = ?
                """,
                (now, status, error, preset_id),
            )
            connection.execute(
                """
                INSERT INTO backup_runs (
                    id, preset_id, profile_id, preset_name, profile_name,
                    status, error, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uuid.uuid4().hex,
                    preset_id,
                    row["profile_id"],
                    row["preset_name"],
                    row["profile_name"],
                    status,
                    error,
                    now,
                ),
            )

    def history(self, *, profile_id: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 200))
        query = "SELECT * FROM backup_runs"
        parameters: list[Any] = []
        if profile_id:
            query += " WHERE profile_id = ?"
            parameters.append(profile_id)
        query += " ORDER BY finished_at DESC LIMIT ?"
        parameters.append(limit)
        with self._connect() as connection:
            rows = connection.execute(query, tuple(parameters)).fetchall()
        return [dict(row) for row in rows]
