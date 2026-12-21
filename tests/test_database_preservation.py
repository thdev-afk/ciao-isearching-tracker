import sqlite3
import tempfile
import unittest
from pathlib import Path

from ciao_tracker.database import TrackerDatabase


class DatabasePreservationTests(unittest.TestCase):
    def test_reopen_preserves_tracker_settings_history_and_preupdate_backup(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "ciao_tracker.db"
            address = "AA:BB:CC:DD:EE:FF"

            original = TrackerDatabase(path)
            original.add_tracker(address, "Front Door", "Home")
            original.set_paused(address, True)
            original.update_reading(address, battery=83, rssi=-61)
            original.set_setting("location_radius_m", "75")
            original.record_sighting(
                address, 43.6, -84.7, 8.0, -61,
                source="gps", provider="gps",
            )

            # This is the same database path the app opens after an in-place update.
            updated = TrackerDatabase(path)

            tracker = updated.get_tracker(address)
            self.assertEqual(tracker["name"], "Front Door")
            self.assertEqual(tracker["group_name"], "Home")
            self.assertEqual(tracker["paused"], 1)
            self.assertEqual(tracker["battery"], 83)
            self.assertEqual(updated.setting("location_radius_m"), "75")
            self.assertEqual(len(updated.sightings(address=address)), 1)
            self.assertTrue(updated.backup_path.exists())

            with sqlite3.connect(str(updated.backup_path)) as backup:
                row = backup.execute(
                    "SELECT name, group_name, paused, battery FROM trackers WHERE address=?",
                    (address,),
                ).fetchone()
            self.assertEqual(row, ("Front Door", "Home", 1, 83))



    def test_map_query_returns_one_latest_location_per_tracker_and_keeps_unlocated_tags(self):
        with tempfile.TemporaryDirectory() as temporary:
            db = TrackerDatabase(Path(temporary) / "multi.sqlite3")
            db.add_tracker("AA:BB:CC:00:00:01", "Front Door", "Home")
            db.add_tracker("AA:BB:CC:00:00:02", "Back Door", "Home")
            db.add_tracker("AA:BB:CC:00:00:03", "Key Ring", "Keys")
            db.record_sighting("AA:BB:CC:00:00:01", 43.1, -84.1, 6, -50)
            db.record_sighting("AA:BB:CC:00:00:01", 43.2, -84.2, 4, -45)
            db.record_sighting("AA:BB:CC:00:00:02", 43.3, -84.3, 8, -60)

            locations = db.latest_sightings_by_tracker()
            self.assertEqual(len(locations), 3)
            by_name = {row["tracker_name"]: row for row in locations}
            self.assertEqual(by_name["Front Door"]["latitude"], 43.2)
            self.assertEqual(by_name["Back Door"]["latitude"], 43.3)
            self.assertIsNone(by_name["Key Ring"]["latitude"])

if __name__ == "__main__":
    unittest.main(verbosity=2)
