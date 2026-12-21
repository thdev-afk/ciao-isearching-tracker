"""Small no-hardware smoke tests for database and UUID configuration."""
import tempfile
import unittest
from pathlib import Path

from ciao_tracker.database import TrackerDatabase
from ciao_tracker.signal_lab import compare_capture_events, describe_capture
from ciao_tracker.button_events import (
    SINGLE_PRESS_UUID, BATTERY_UUID, BATTERY_SERVICE_UUID,
    ButtonPressSequencer, classify_button_notification, is_battery_notification,
)

BLE_BATTERY_UUID = BATTERY_UUID
TX_POWER_UUID = "00002a07-0000-1000-8000-00805f9b34fb"
WATCH_UUIDS = {
    SINGLE_PRESS_UUID,
    "0000ff03-0000-1000-8000-00805f9b34fb",
    "0000ae02-0000-1000-8000-00805f9b34fb",
}


class TrackerDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = TrackerDatabase(Path(self.temp.name) / "tracker.sqlite3")
        self.address = "AA:BB:CC:DD:EE:FF"
        self.db.add_tracker(self.address, "Test tag", "Test group")

    def tearDown(self):
        self.temp.cleanup()

    def test_reading_sighting_and_notification_persist(self):
        self.db.update_reading(self.address, battery=91, tx_power=-3, rssi=-58)
        self.db.record_sighting(
            self.address, 43.6, -84.7, 6.0, -58,
            source="gps", provider="gps", fix_timestamp="2025-01-01T12:00:00+00:00",
            altitude_m=240.0, speed_mps=1.5,
        )
        self.db.record_notification(self.address, "FFE1", b"\x01\x02")
        self.db.record_gatt_read(self.address, "FFE0", "FFE3", b"\x10\x20")

        tracker = self.db.get_tracker(self.address)
        self.assertEqual(tracker["battery"], 91)
        self.assertEqual(tracker["tx_power"], -3)
        self.assertEqual(self.db.sightings()[0]["latitude"], 43.6)
        latest = self.db.latest_sighting(self.address)
        self.assertEqual(latest["source"], "gps")
        self.assertEqual(latest["provider"], "gps")
        self.assertEqual(latest["altitude_m"], 240.0)
        self.assertEqual(latest["speed_mps"], 1.5)
        self.assertEqual(self.db.notifications()[0]["payload_hex"], "01 02")
        self.assertEqual(self.db.gatt_reads()[0]["payload_hex"], "10 20")

    def test_low_battery_alert_once_until_recovered(self):
        self.assertTrue(self.db.process_battery_reading(self.address, 19, threshold=20, alerts_enabled=True))
        self.assertFalse(self.db.process_battery_reading(self.address, 18, threshold=20, alerts_enabled=True))
        self.assertFalse(self.db.process_battery_reading(self.address, 24, threshold=20, alerts_enabled=True))
        # Recovery to 25% (threshold + 5) rearms the next low-battery event.
        self.assertFalse(self.db.process_battery_reading(self.address, 25, threshold=20, alerts_enabled=True))
        self.assertTrue(self.db.process_battery_reading(self.address, 20, threshold=20, alerts_enabled=True))
        self.assertEqual(self.db.get_tracker(self.address)["battery"], 20)

    def test_low_battery_alert_state_persists_after_database_reopen(self):
        self.assertTrue(self.db.process_battery_reading(self.address, 12, threshold=20, alerts_enabled=True))
        reopened = TrackerDatabase(self.db.path)
        self.assertFalse(reopened.process_battery_reading(self.address, 11, threshold=20, alerts_enabled=True))
        self.assertTrue(reopened.process_battery_reading(self.address, 25, threshold=20, alerts_enabled=True) is False)
        self.assertTrue(reopened.process_battery_reading(self.address, 19, threshold=20, alerts_enabled=True))

    def test_low_battery_disabled_does_not_alert(self):
        self.assertFalse(self.db.process_battery_reading(self.address, 10, threshold=20, alerts_enabled=False))
        self.assertEqual(self.db.get_tracker(self.address)["battery"], 10)
        # Turning alerts on while still low triggers the first alert.
        self.assertTrue(self.db.process_battery_reading(self.address, 10, threshold=20, alerts_enabled=True))


    def test_notifications_keep_service_context_and_precise_timestamp(self):
        service = "0000180f-0000-1000-8000-00805f9b34fb"
        self.db.record_notification(self.address, BLE_BATTERY_UUID, b"\x4b", service_uuid=service)
        row = self.db.notifications()[0]
        self.assertEqual(row["service_uuid"], service)
        self.assertEqual(row["payload_hex"], "4B")
        self.assertIn(".", row["received_at"])

    def test_button_capture_stores_ordered_signal_bytes(self):
        capture_id = self.db.start_button_capture(self.address, "double")
        self.db.record_button_capture_event(capture_id, "0000180f-0000-1000-8000-00805f9b34fb",
                                            BLE_BATTERY_UUID, b"\x41", 0)
        self.db.record_button_capture_event(capture_id, "0000ffe0-0000-1000-8000-00805f9b34fb",
                                            "0000ffe1-0000-1000-8000-00805f9b34fb", b"\x10\x20", 72)
        self.db.finish_button_capture(capture_id)
        capture = self.db.button_captures()[0]
        events = self.db.button_capture_events(capture_id)
        self.assertEqual(capture["mode"], "double")
        self.assertEqual(capture["event_count"], 2)
        self.assertEqual(events[0]["payload_hex"], "41")
        self.assertEqual(events[1]["elapsed_ms"], 72)

    def test_stale_connection_flags_clear_on_launch(self):
        self.db.set_connected(self.address, True)
        self.db.reset_connection_state()
        self.assertEqual(self.db.get_tracker(self.address)["connected"], 0)

    def test_signal_comparison_shows_repeated_ffe1_press_events(self):
        single = [{"characteristic": SINGLE_PRESS_UUID, "payload_hex": "10 20", "elapsed_ms": 0}]
        double = [
            {"characteristic": SINGLE_PRESS_UUID, "payload_hex": "10 20", "elapsed_ms": 0},
            {"characteristic": SINGLE_PRESS_UUID, "payload_hex": "10 20", "elapsed_ms": 220},
        ]
        report = compare_capture_events(single, double)
        self.assertIn("Only in the double-press capture", report)
        self.assertIn("FFE1 [10 20]", report)
        self.assertIn("+0 ms", describe_capture(single))

    def test_csv_export(self):
        self.db.record_sighting(self.address, None, None, None, -60)
        target = Path(self.temp.name) / "history.csv"
        self.db.export_csv(target)
        self.assertTrue(target.exists())
        self.assertIn("tracker_name", target.read_text(encoding="utf-8-sig"))


class ButtonGestureTests(unittest.TestCase):
    def setUp(self):
        self.sequencer = ButtonPressSequencer(window_ms=450)
        self.address = "AA:BB:CC:DD:EE:01"

    def test_one_ffe1_event_becomes_single_after_window(self):
        self.assertEqual(self.sequencer.feed(self.address, SINGLE_PRESS_UUID, b"\x10", now=10.0), [])
        self.assertEqual(self.sequencer.flush(now=10.449), [])
        events = self.sequencer.flush(now=10.451)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["action"], "single")
        self.assertEqual(events[0]["uuid"], SINGLE_PRESS_UUID)

    def test_two_ffe1_events_inside_window_become_double(self):
        self.sequencer.feed(self.address, SINGLE_PRESS_UUID, b"\x10", now=20.0)
        events = self.sequencer.feed(self.address, SINGLE_PRESS_UUID, b"\x11", now=20.32)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["action"], "double")
        self.assertEqual(events[0]["press_count"], 2)
        self.assertEqual(events[0]["uuid"], SINGLE_PRESS_UUID)
        self.assertEqual(events[0]["elapsed_ms"], 320)
        self.assertEqual(self.sequencer.flush(now=21.0), [])

    def test_2a19_never_becomes_a_button_press(self):
        self.assertEqual(self.sequencer.feed(self.address, BATTERY_UUID, b"\x4b", now=30.0), [])
        self.assertEqual(self.sequencer.flush(now=31.0), [])

    def test_tracker_sequences_are_independent(self):
        second = "AA:BB:CC:DD:EE:02"
        self.sequencer.feed(self.address, SINGLE_PRESS_UUID, b"\x01", now=40.0)
        self.sequencer.feed(second, SINGLE_PRESS_UUID, b"\x02", now=40.1)
        events = self.sequencer.feed(self.address, SINGLE_PRESS_UUID, b"\x03", now=40.2)
        self.assertEqual([event["action"] for event in events], ["double"])
        singles = self.sequencer.flush(now=40.6)
        self.assertEqual([event["address"] for event in singles], [second])


class BLEConfigurationTests(unittest.TestCase):
    def test_known_characteristics_and_user_button_mapping(self):
        self.assertTrue(BATTERY_UUID.endswith("2a19" + "-0000-1000-8000-00805f9b34fb"))
        self.assertTrue(TX_POWER_UUID.endswith("2a07" + "-0000-1000-8000-00805f9b34fb"))
        self.assertEqual(len(WATCH_UUIDS), 3)
        self.assertEqual(classify_button_notification(SINGLE_PRESS_UUID), "press")
        self.assertIsNone(classify_button_notification(BATTERY_UUID))
        self.assertTrue(is_battery_notification(BATTERY_UUID, BATTERY_SERVICE_UUID))
        self.assertFalse(is_battery_notification(SINGLE_PRESS_UUID, "0000ffe0-0000-1000-8000-00805f9b34fb"))
        self.assertIsNone(classify_button_notification("0000ff03-0000-1000-8000-00805f9b34fb"))


class DatabaseMigrationTests(unittest.TestCase):
    def test_existing_sightings_table_gets_location_metadata_columns(self):
        temp = tempfile.TemporaryDirectory()
        try:
            path = Path(temp.name) / "old_sightings.sqlite3"
            import sqlite3
            con = sqlite3.connect(path)
            con.executescript("""
                CREATE TABLE trackers (
                    address TEXT PRIMARY KEY, name TEXT NOT NULL,
                    group_name TEXT NOT NULL DEFAULT 'My trackers', added_at TEXT NOT NULL,
                    last_seen_at TEXT, battery INTEGER, tx_power INTEGER, rssi INTEGER,
                    connected INTEGER NOT NULL DEFAULT 0, paused INTEGER NOT NULL DEFAULT 0,
                    last_lat REAL, last_lon REAL, button_characteristic TEXT,
                    button_payload_hex TEXT
                );
                CREATE TABLE sightings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, address TEXT NOT NULL,
                    seen_at TEXT NOT NULL, latitude REAL, longitude REAL,
                    accuracy_m REAL, rssi INTEGER
                );
                CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT INTO trackers(address, name, added_at) VALUES('11:22:33:44:55:66', 'Old tag', '2025-01-01');
                INSERT INTO sightings(address, seen_at, latitude, longitude, accuracy_m, rssi)
                    VALUES('11:22:33:44:55:66', '2025-01-01T00:00:00+00:00', 43.6, -84.7, 12, -50);
            """)
            con.commit()
            con.close()

            migrated = TrackerDatabase(path)
            row = migrated.latest_sighting("11:22:33:44:55:66")
            self.assertEqual(row["latitude"], 43.6)
            self.assertEqual(row["source"], "unknown")
            self.assertIsNone(row["provider"])
            self.assertIn("speed_mps", row)
        finally:
            temp.cleanup()

    def test_v1_database_gets_low_battery_column_and_defaults(self):
        temp = tempfile.TemporaryDirectory()
        try:
            path = Path(temp.name) / "old_v1.sqlite3"
            import sqlite3
            con = sqlite3.connect(path)
            con.executescript("""
                CREATE TABLE trackers (
                    address TEXT PRIMARY KEY, name TEXT NOT NULL,
                    group_name TEXT NOT NULL DEFAULT 'My trackers', added_at TEXT NOT NULL,
                    last_seen_at TEXT, battery INTEGER, tx_power INTEGER, rssi INTEGER,
                    connected INTEGER NOT NULL DEFAULT 0, paused INTEGER NOT NULL DEFAULT 0,
                    last_lat REAL, last_lon REAL, button_characteristic TEXT,
                    button_payload_hex TEXT
                );
                CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT INTO trackers(address, name, added_at) VALUES('11:22:33:44:55:66', 'Old tag', '2025-01-01');
            """)
            con.commit()
            con.close()

            migrated = TrackerDatabase(path)
            tracker = migrated.get_tracker("11:22:33:44:55:66")
            self.assertEqual(tracker["name"], "Old tag")
            self.assertEqual(tracker["low_battery_alerted"], 0)
            self.assertEqual(migrated.setting("low_battery_threshold"), "20")
            self.assertEqual(migrated.setting("low_battery_alerts"), "on")
        finally:
            temp.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=2)
