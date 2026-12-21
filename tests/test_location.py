import unittest
from datetime import datetime, timezone

from ciao_tracker.location import (
    distance_m,
    location_age_seconds,
    location_is_fresh,
    location_is_usable,
    normalize_location,
    should_record_sighting,
)


class LocationValidationTests(unittest.TestCase):
    def test_rejects_invalid_or_non_finite_coordinates(self):
        self.assertIsNone(normalize_location(91, 0))
        self.assertIsNone(normalize_location(0, 181))
        self.assertIsNone(normalize_location(float("nan"), 0))
        self.assertIsNone(normalize_location(None, 0))

    def test_preserves_zero_accuracy_and_normalizes_sensor_values(self):
        fix = normalize_location(
            43.6, -84.7, 0, provider="gps", altitude_m=250,
            speed_mps=4.5, bearing_deg=370,
        )
        self.assertIsNotNone(fix)
        self.assertEqual(fix["accuracy_m"], 0.0)
        self.assertEqual(fix["bearing_deg"], 10.0)
        self.assertEqual(fix["altitude_m"], 250.0)
        self.assertEqual(fix["speed_mps"], 4.5)
        self.assertEqual(fix["source"], "gps")

    def test_gps_fix_expires_but_manual_location_does_not(self):
        stamp = datetime(2025, 1, 1, tzinfo=timezone.utc)
        gps_fix = normalize_location(43.6, -84.7, 8, timestamp=stamp)
        manual_fix = normalize_location(43.6, -84.7, source="manual", timestamp=stamp)
        now = stamp.timestamp() + 301
        self.assertFalse(location_is_fresh(gps_fix, max_age_s=300, now=now))
        self.assertTrue(location_is_fresh(manual_fix, max_age_s=300, now=now))
        self.assertEqual(location_age_seconds(gps_fix, now=now), 301)

    def test_low_quality_fix_is_not_used_for_sightings(self):
        good = normalize_location(43.6, -84.7, 20)
        weak = normalize_location(43.6, -84.7, 450)
        good_now = datetime.fromisoformat(good["timestamp"]).timestamp()
        weak_now = datetime.fromisoformat(weak["timestamp"]).timestamp()
        self.assertTrue(location_is_usable(good, now=good_now))
        self.assertFalse(location_is_usable(weak, max_accuracy_m=200, now=weak_now))

    def test_distance_uses_haversine(self):
        first = {"latitude": 43.6, "longitude": -84.7}
        second = {"latitude": 43.601, "longitude": -84.7}
        self.assertAlmostEqual(distance_m(first, second), 111.2, delta=1.0)

    def test_sighting_suppression_and_movement_trigger(self):
        now = datetime(2025, 1, 1, tzinfo=timezone.utc).timestamp()
        previous = {
            "seen_at": datetime.fromtimestamp(now - 30, timezone.utc).isoformat(),
            "latitude": 43.6, "longitude": -84.7,
        }
        nearby = {"latitude": 43.60005, "longitude": -84.7}
        moved = {"latitude": 43.602, "longitude": -84.7}
        self.assertFalse(should_record_sighting(previous, nearby, now=now, radius_m=50))
        self.assertTrue(should_record_sighting(previous, moved, now=now, radius_m=50))
        self.assertTrue(should_record_sighting(previous, nearby, now=now + 130, radius_m=50))

    def test_no_location_sightings_use_a_slower_refresh_interval(self):
        now = datetime(2025, 1, 1, tzinfo=timezone.utc).timestamp()
        previous = {
            "seen_at": datetime.fromtimestamp(now - 100, timezone.utc).isoformat(),
            "latitude": None, "longitude": None,
        }
        self.assertFalse(should_record_sighting(previous, None, now=now))
        self.assertTrue(should_record_sighting(previous, None, now=now + 310))


if __name__ == "__main__":
    unittest.main(verbosity=2)
