"""SQLite persistence for Ciao iSearching Tracker v1."""
from __future__ import annotations

import csv
import logging
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class TrackerDatabase:
    def __init__(self, database_path: str | Path):
        self.path = Path(database_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.backup_path = self.path.with_name(
            self.path.stem + ".safety-backup" + self.path.suffix
        )
        self._backup_existing_database()
        self._initialize()

    @contextmanager
    def _connect(self):
        """Yield a configured connection and always close it after the operation."""
        connection = sqlite3.connect(str(self.path), timeout=15)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA journal_mode = WAL")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _backup_existing_database(self) -> None:
        """Snapshot the existing database before startup schema changes.

        SQLite's backup API includes committed WAL content; copying only the
        main DB file can omit recently saved tracker or location-history rows.
        """
        if not self.path.exists():
            return
        temporary = self.backup_path.with_name(self.backup_path.name + ".tmp")
        source = destination = None
        try:
            source = sqlite3.connect(str(self.path), timeout=15)
            destination = sqlite3.connect(str(temporary), timeout=15)
            source.backup(destination)
            destination.commit()
            destination.close()
            destination = None
            source.close()
            source = None
            temporary.replace(self.backup_path)
        except Exception:
            logging.exception("Could not create pre-update tracker database safety backup")
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        finally:
            if destination is not None:
                destination.close()
            if source is not None:
                source.close()

    def _initialize(self) -> None:
        with self._connect() as con:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS trackers (
                    address TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    group_name TEXT NOT NULL DEFAULT 'My trackers',
                    added_at TEXT NOT NULL,
                    last_seen_at TEXT,
                    battery INTEGER,
                    tx_power INTEGER,
                    rssi INTEGER,
                    connected INTEGER NOT NULL DEFAULT 0,
                    paused INTEGER NOT NULL DEFAULT 0,
                    last_lat REAL,
                    last_lon REAL,
                    button_characteristic TEXT,
                    button_payload_hex TEXT,
                    low_battery_alerted INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS sightings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    address TEXT NOT NULL,
                    seen_at TEXT NOT NULL,
                    latitude REAL,
                    longitude REAL,
                    accuracy_m REAL,
                    rssi INTEGER,
                    source TEXT NOT NULL DEFAULT 'unknown',
                    provider TEXT,
                    fix_timestamp TEXT,
                    altitude_m REAL,
                    speed_mps REAL,
                    FOREIGN KEY(address) REFERENCES trackers(address) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_sightings_address_time
                    ON sightings(address, seen_at DESC);

                CREATE TABLE IF NOT EXISTS notifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    address TEXT NOT NULL,
                    characteristic TEXT NOT NULL,
                    service_uuid TEXT,
                    payload_hex TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    FOREIGN KEY(address) REFERENCES trackers(address) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_notifications_time
                    ON notifications(received_at DESC);

                CREATE TABLE IF NOT EXISTS button_captures (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    address TEXT NOT NULL,
                    mode TEXT NOT NULL CHECK(mode IN ('single', 'double')),
                    started_at TEXT NOT NULL,
                    ended_at TEXT,
                    FOREIGN KEY(address) REFERENCES trackers(address) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_button_captures_time
                    ON button_captures(started_at DESC);

                CREATE TABLE IF NOT EXISTS button_capture_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    capture_id INTEGER NOT NULL,
                    service_uuid TEXT,
                    characteristic TEXT NOT NULL,
                    payload_hex TEXT NOT NULL,
                    elapsed_ms INTEGER NOT NULL,
                    received_at TEXT NOT NULL,
                    FOREIGN KEY(capture_id) REFERENCES button_captures(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_button_capture_events_capture
                    ON button_capture_events(capture_id, id);

                CREATE TABLE IF NOT EXISTS gatt_reads (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    address TEXT NOT NULL,
                    service_uuid TEXT,
                    characteristic_uuid TEXT NOT NULL,
                    payload_hex TEXT NOT NULL,
                    read_at TEXT NOT NULL,
                    FOREIGN KEY(address) REFERENCES trackers(address) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_gatt_reads_time
                    ON gatt_reads(read_at DESC);

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            # Migrate databases created by earlier V1 builds without losing tracker history.
            columns = {row[1] for row in con.execute("PRAGMA table_info(trackers)")}
            if "low_battery_alerted" not in columns:
                con.execute("ALTER TABLE trackers ADD COLUMN low_battery_alerted INTEGER NOT NULL DEFAULT 0")
            notification_columns = {row[1] for row in con.execute("PRAGMA table_info(notifications)")}
            if "service_uuid" not in notification_columns:
                con.execute("ALTER TABLE notifications ADD COLUMN service_uuid TEXT")

            # GPS history metadata was added after the first public V1 schema.
            sighting_columns = {row[1] for row in con.execute("PRAGMA table_info(sightings)")}
            for column, declaration in (
                ("source", "TEXT NOT NULL DEFAULT 'unknown'"),
                ("provider", "TEXT"),
                ("fix_timestamp", "TEXT"),
                ("altitude_m", "REAL"),
                ("speed_mps", "REAL"),
            ):
                if column not in sighting_columns:
                    con.execute(f"ALTER TABLE sightings ADD COLUMN {column} {declaration}")
            con.execute("INSERT OR IGNORE INTO settings(key, value) VALUES('low_battery_threshold', '20')")
            con.execute("INSERT OR IGNORE INTO settings(key, value) VALUES('low_battery_alerts', 'on')")

    def add_tracker(self, address: str, name: str, group_name: str = "My trackers") -> None:
        now = utc_now()
        with self._connect() as con:
            con.execute(
                """INSERT INTO trackers(address, name, group_name, added_at)
                   VALUES(?, ?, ?, ?)
                   ON CONFLICT(address) DO UPDATE SET name=excluded.name""",
                (address, name.strip() or "Ciao tracker", group_name.strip() or "My trackers", now),
            )

    def remove_tracker(self, address: str) -> None:
        with self._connect() as con:
            con.execute("DELETE FROM trackers WHERE address=?", (address,))

    def rename_tracker(self, address: str, name: str, group_name: str | None = None) -> None:
        with self._connect() as con:
            if group_name is None:
                con.execute("UPDATE trackers SET name=? WHERE address=?", (name.strip(), address))
            else:
                con.execute(
                    "UPDATE trackers SET name=?, group_name=? WHERE address=?",
                    (name.strip() or "Ciao tracker", group_name.strip() or "My trackers", address),
                )

    def set_paused(self, address: str, paused: bool) -> None:
        with self._connect() as con:
            con.execute("UPDATE trackers SET paused=? WHERE address=?", (int(paused), address))

    def set_connected(self, address: str, connected: bool) -> None:
        with self._connect() as con:
            con.execute("UPDATE trackers SET connected=? WHERE address=?", (int(connected), address))

    def reset_connection_state(self) -> None:
        """Clear stale connection flags left by an app shutdown or crash."""
        with self._connect() as con:
            con.execute("UPDATE trackers SET connected=0")

    def update_reading(self, address: str, *, battery: int | None = None,
                       tx_power: int | None = None, rssi: int | None = None) -> None:
        updates: list[str] = ["last_seen_at=?"]
        values: list[Any] = [utc_now()]
        if battery is not None:
            updates.append("battery=?")
            values.append(max(0, min(100, int(battery))))
        if tx_power is not None:
            updates.append("tx_power=?")
            values.append(int(tx_power))
        if rssi is not None:
            updates.append("rssi=?")
            values.append(int(rssi))
        values.append(address)
        with self._connect() as con:
            con.execute(f"UPDATE trackers SET {', '.join(updates)} WHERE address=?", values)

    def sync_battery_reading(self, address: str, battery: int, threshold: int = 20) -> None:
        """Store a native-background battery reading without raising a second alert.

        The Android foreground service owns the OS notification and persistent
        low-battery latch while the Kivy Activity is paused. This method keeps the
        SQLite display value in sync and rearms the UI-side latch after recovery.
        """
        value = max(0, min(100, int(battery)))
        limit = max(1, min(50, int(threshold)))
        with self._connect() as con:
            con.execute(
                "UPDATE trackers SET battery=?, last_seen_at=?, "
                "low_battery_alerted=CASE WHEN ? >= ? THEN 0 ELSE low_battery_alerted END "
                "WHERE address=?",
                (value, utc_now(), value, min(100, limit + 5), address),
            )

    def process_battery_reading(self, address: str, battery: int, threshold: int = 20,
                                alerts_enabled: bool = True) -> bool:
        """Persist a battery reading and return True once per low-battery episode.

        A 5-point recovery band prevents repeated alerts when a tracker hovers around
        the configured threshold. The episode state is persisted across app restarts.
        """
        value = max(0, min(100, int(battery)))
        limit = max(1, min(50, int(threshold)))
        should_alert = False
        with self._connect() as con:
            row = con.execute(
                "SELECT low_battery_alerted FROM trackers WHERE address=?", (address,)
            ).fetchone()
            if row is None:
                return False
            already_alerted = bool(row["low_battery_alerted"])
            if value >= min(100, limit + 5):
                already_alerted = False
            elif value <= limit and alerts_enabled and not already_alerted:
                should_alert = True
                already_alerted = True
            elif not alerts_enabled:
                already_alerted = False
            con.execute(
                "UPDATE trackers SET battery=?, last_seen_at=?, low_battery_alerted=? WHERE address=?",
                (value, utc_now(), int(already_alerted), address),
            )
        return should_alert

    def record_sighting(self, address: str, latitude: float | None,
                        longitude: float | None, accuracy_m: float | None,
                        rssi: int | None, *, source: str = "unknown",
                        provider: str | None = None, fix_timestamp: str | None = None,
                        altitude_m: float | None = None, speed_mps: float | None = None) -> None:
        now = utc_now()
        normalized_source = str(source or "unknown").strip().lower()
        with self._connect() as con:
            con.execute(
                """INSERT INTO sightings(
                       address, seen_at, latitude, longitude, accuracy_m, rssi,
                       source, provider, fix_timestamp, altitude_m, speed_mps
                   ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (address, now, latitude, longitude, accuracy_m, rssi, normalized_source,
                 provider, fix_timestamp, altitude_m, speed_mps),
            )
            con.execute(
                """UPDATE trackers SET last_seen_at=?, rssi=?,
                   last_lat=COALESCE(?, last_lat), last_lon=COALESCE(?, last_lon)
                   WHERE address=?""",
                (now, rssi, latitude, longitude, address),
            )

    def latest_sighting(self, address: str) -> dict[str, Any] | None:
        """Return the most recent sighting for one saved tracker."""
        with self._connect() as con:
            row = con.execute(
                "SELECT * FROM sightings WHERE address=? ORDER BY id DESC LIMIT 1",
                (address,),
            ).fetchone()
            return dict(row) if row else None

    def record_notification(self, address: str, characteristic: str, payload: bytes,
                            service_uuid: str | None = None) -> None:
        """Persist the exact BLE notification, retaining its service context."""
        with self._connect() as con:
            con.execute(
                "INSERT INTO notifications(address, characteristic, service_uuid, payload_hex, received_at) "
                "VALUES(?, ?, ?, ?, ?)",
                (address, characteristic.lower(), service_uuid.lower() if service_uuid else None,
                 bytes(payload).hex(" ").upper(), utc_now()),
            )

    def start_button_capture(self, address: str, mode: str) -> int:
        mode = str(mode).lower().strip()
        if mode not in {"single", "double"}:
            raise ValueError("Capture mode must be 'single' or 'double'.")
        with self._connect() as con:
            cursor = con.execute(
                "INSERT INTO button_captures(address, mode, started_at) VALUES(?, ?, ?)",
                (address, mode, utc_now()),
            )
            return int(cursor.lastrowid)

    def finish_button_capture(self, capture_id: int) -> None:
        with self._connect() as con:
            con.execute("UPDATE button_captures SET ended_at=? WHERE id=?",
                        (utc_now(), int(capture_id)))

    def record_button_capture_event(self, capture_id: int, service_uuid: str | None,
                                    characteristic: str, payload: bytes,
                                    elapsed_ms: int) -> None:
        with self._connect() as con:
            con.execute(
                "INSERT INTO button_capture_events(capture_id, service_uuid, characteristic, "
                "payload_hex, elapsed_ms, received_at) VALUES(?, ?, ?, ?, ?, ?)",
                (int(capture_id), service_uuid.lower() if service_uuid else None,
                 characteristic.lower(), bytes(payload).hex(" ").upper(),
                 max(0, int(elapsed_ms)), utc_now()),
            )

    def button_captures(self, limit: int = 12) -> list[dict[str, Any]]:
        with self._connect() as con:
            rows = con.execute(
                """SELECT c.*, t.name AS tracker_name,
                          (SELECT COUNT(*) FROM button_capture_events e WHERE e.capture_id=c.id) AS event_count
                   FROM button_captures c LEFT JOIN trackers t ON t.address=c.address
                   ORDER BY c.id DESC LIMIT ?""", (int(limit),)
            )
            return [dict(row) for row in rows]

    def button_capture_events(self, capture_id: int) -> list[dict[str, Any]]:
        with self._connect() as con:
            rows = con.execute(
                "SELECT * FROM button_capture_events WHERE capture_id=? ORDER BY id",
                (int(capture_id),),
            )
            return [dict(row) for row in rows]

    def record_gatt_read(self, address: str, service_uuid: str | None,
                         characteristic_uuid: str, payload: bytes) -> None:
        with self._connect() as con:
            con.execute(
                "INSERT INTO gatt_reads(address, service_uuid, characteristic_uuid, payload_hex, read_at) "
                "VALUES(?, ?, ?, ?, ?)",
                (address, service_uuid.lower() if service_uuid else None,
                 characteristic_uuid.lower(), bytes(payload).hex(" ").upper(), utc_now()),
            )

    def gatt_reads(self, limit: int = 25) -> list[dict[str, Any]]:
        with self._connect() as con:
            return [dict(row) for row in con.execute(
                """SELECT r.*, t.name AS tracker_name FROM gatt_reads r
                   LEFT JOIN trackers t ON t.address=r.address
                   ORDER BY r.id DESC LIMIT ?""", (int(limit),)
            )]

    def learn_button(self, address: str, characteristic: str, payload_hex: str) -> None:
        normalized = " ".join(payload_hex.strip().upper().split())
        with self._connect() as con:
            con.execute(
                "UPDATE trackers SET button_characteristic=?, button_payload_hex=? WHERE address=?",
                (characteristic.lower(), normalized, address),
            )

    def clear_button(self, address: str) -> None:
        with self._connect() as con:
            con.execute(
                "UPDATE trackers SET button_characteristic=NULL, button_payload_hex=NULL WHERE address=?",
                (address,),
            )

    def trackers(self) -> list[dict[str, Any]]:
        with self._connect() as con:
            return [dict(row) for row in con.execute("SELECT * FROM trackers ORDER BY name COLLATE NOCASE")]

    def get_tracker(self, address: str) -> dict[str, Any] | None:
        with self._connect() as con:
            row = con.execute("SELECT * FROM trackers WHERE address=?", (address,)).fetchone()
            return dict(row) if row else None

    def notifications(self, limit: int = 25) -> list[dict[str, Any]]:
        with self._connect() as con:
            return [dict(row) for row in con.execute(
                """SELECT n.*, t.name AS tracker_name FROM notifications n
                   LEFT JOIN trackers t ON t.address=n.address
                   ORDER BY n.id DESC LIMIT ?""", (int(limit),)
            )]

    def sightings(self, address: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        with self._connect() as con:
            if address:
                rows = con.execute(
                    """SELECT s.*, t.name AS tracker_name FROM sightings s
                       JOIN trackers t ON t.address=s.address
                       WHERE s.address=? ORDER BY s.id DESC LIMIT ?""",
                    (address, int(limit)),
                )
            else:
                rows = con.execute(
                    """SELECT s.*, t.name AS tracker_name FROM sightings s
                       JOIN trackers t ON t.address=s.address
                       ORDER BY s.id DESC LIMIT ?""", (int(limit),)
                )
            return [dict(row) for row in rows]

    def latest_sightings_by_tracker(self) -> list[dict[str, Any]]:
        """Return one row per saved tracker with its newest usable GPS position.

        Trackers with no usable coordinates are returned too, with null
        location columns, so the map can list every saved tag consistently.
        """
        with self._connect() as con:
            rows = con.execute(
                """SELECT t.address, t.name AS tracker_name, t.group_name,
                          s.id, s.seen_at, s.latitude, s.longitude,
                          s.accuracy_m, s.rssi, s.source, s.provider,
                          s.fix_timestamp
                   FROM trackers AS t
                   LEFT JOIN sightings AS s
                     ON s.id = (
                         SELECT s2.id
                         FROM sightings AS s2
                         WHERE s2.address = t.address
                           AND s2.latitude IS NOT NULL
                           AND s2.longitude IS NOT NULL
                         ORDER BY s2.id DESC
                         LIMIT 1
                     )
                   ORDER BY t.name COLLATE NOCASE"""
            )
            return [dict(row) for row in rows]

    def setting(self, key: str, default: str = "") -> str:
        with self._connect() as con:
            row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_setting(self, key: str, value: Any) -> None:
        with self._connect() as con:
            con.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )

    def export_csv(self, destination: str | Path, address: str | None = None) -> Path:
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        rows = self.sightings(address=address, limit=1000000)
        fieldnames = [
            "seen_at", "tracker_name", "address", "latitude", "longitude",
            "accuracy_m", "rssi", "source", "provider", "fix_timestamp",
            "altitude_m", "speed_mps",
        ]
        with destination.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            for row in rows:
                writer.writerow({key: row.get(key) for key in fieldnames})
        return destination
