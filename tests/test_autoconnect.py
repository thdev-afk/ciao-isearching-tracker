import unittest

from ciao_tracker.autoconnect import eligible_auto_connect_addresses


class AutoConnectPolicyTests(unittest.TestCase):
    def test_saved_unpaused_trackers_are_auto_connect_candidates(self):
        trackers = [
            {"address": "AA:BB:CC:DD:EE:01", "paused": 0},
            {"address": "AA:BB:CC:DD:EE:02", "paused": 0},
        ]
        self.assertEqual(
            eligible_auto_connect_addresses(trackers),
            ("AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02"),
        )

    def test_paused_trackers_are_not_auto_connected(self):
        trackers = [
            {"address": "AA:BB:CC:DD:EE:01", "paused": 0},
            {"address": "AA:BB:CC:DD:EE:02", "paused": 1},
        ]
        self.assertEqual(eligible_auto_connect_addresses(trackers), ("AA:BB:CC:DD:EE:01",))

    def test_manual_disconnect_suspends_until_app_session_ends(self):
        trackers = [
            {"address": "AA:BB:CC:DD:EE:01", "paused": 0},
            {"address": "AA:BB:CC:DD:EE:02", "paused": 0},
        ]
        self.assertEqual(
            eligible_auto_connect_addresses(trackers, {"aa:bb:cc:dd:ee:01"}),
            ("AA:BB:CC:DD:EE:02",),
        )

    def test_empty_and_duplicate_addresses_are_ignored(self):
        trackers = [
            {"address": "AA:BB:CC:DD:EE:01", "paused": 0},
            {"address": "aa:bb:cc:dd:ee:01", "paused": 0},
            {"address": "", "paused": 0},
        ]
        self.assertEqual(eligible_auto_connect_addresses(trackers), ("AA:BB:CC:DD:EE:01",))

    def test_tutorial_teaches_automatic_connection_after_add(self):
        from pathlib import Path
        source = (Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8")
        self.assertIn("Ciao Tracker then connects automatically", source)
        self.assertIn("use Pause on a tracker card to opt out", source)

    def test_android_service_keeps_desired_trackers_and_retries_disconnects(self):
        from pathlib import Path
        source = (Path(__file__).parents[1] / "android_src/com/ciaotracker/ble/TrackerForegroundService.java").read_text(encoding="utf-8")
        self.assertIn("desiredAddresses.add(address)", source)
        self.assertIn("if (desiredAddresses.contains(address)) scheduleReconnect(address)", source)
        self.assertIn("reconnectDesiredAddresses()", source)

    def test_android_bridge_avoids_duplicate_gatt_connections(self):
        from pathlib import Path
        source = (Path(__file__).parents[1] / "android_src/com/ciaotracker/ble/BluetoothBridge.java").read_text(encoding="utf-8")
        self.assertIn("if (address != null && gatts.containsKey(address)) return;", source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
