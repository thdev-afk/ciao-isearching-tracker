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
        self.assertIn("if (!desiredAddresses.contains(address) || connectedAddresses.contains(address)", source)
        self.assertIn("beginConnection(address, true)", source)
        self.assertIn("reconnectDesiredAddresses()", source)

    def test_android_bridge_avoids_duplicate_gatt_connections(self):
        from pathlib import Path
        source = (Path(__file__).parents[1] / "android_src/com/ciaotracker/ble/BluetoothBridge.java").read_text(encoding="utf-8")
        self.assertIn("if (address != null && gatts.containsKey(address)) return;", source)

    def test_android_connection_notifications_use_saved_names(self):
        from pathlib import Path
        source = (Path(__file__).parents[1] / "android_src/com/ciaotracker/ble/TrackerForegroundService.java").read_text(encoding="utf-8")
        self.assertIn("postConnectionNotification(address, true)", source)
        self.assertIn("postConnectionNotification(address, false)", source)
        self.assertIn("CHANNEL_CONNECTIONS", source)
        self.assertIn("trackerDisplayName(address)", source)

    def test_android_retry_has_timeout_backoff_and_auto_connect(self):
        from pathlib import Path
        root = Path(__file__).parents[1]
        service = (root / "android_src/com/ciaotracker/ble/TrackerForegroundService.java").read_text(encoding="utf-8")
        bridge = (root / "android_src/com/ciaotracker/ble/BluetoothBridge.java").read_text(encoding="utf-8")
        self.assertIn("CONNECT_TIMEOUT_MS", service)
        self.assertIn("MAX_RECONNECT_DELAY_MS", service)
        self.assertIn("reconnectScheduledAddresses", service)
        self.assertIn("onConnectFailed(String address, String message)", bridge)
        self.assertIn("device.connectGatt(context, autoConnect, callback, BluetoothDevice.TRANSPORT_LE)", bridge)

    def test_map_markers_show_tracker_names_for_multiple_tags(self):
        from pathlib import Path
        source = (Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8")
        database = (Path(__file__).parents[1] / "ciao_tracker/database.py").read_text(encoding="utf-8")
        self.assertIn("class LabeledMapMarker", source)
        self.assertIn("TRACKER LOCATIONS", source)
        self.assertIn("latest_sightings_by_tracker", source)
        self.assertIn("self._set_map_marker(", source)
        self.assertIn("self._map_marker_offsets", source)
        self.assertIn("address_key = str(address).strip().casefold()", source)
        self.assertIn("def latest_sightings_by_tracker", database)

    def test_android_bridge_passes_tracker_names_to_notifications(self):
        from pathlib import Path
        source = (Path(__file__).parents[1] / "ciao_tracker/ble_android.py").read_text(encoding="utf-8")
        self.assertIn("def set_tracker_name", source)
        self.assertIn("self.service.setTrackerName", source)


    def test_tracker_ring_runs_until_explicit_cancel_on_android(self):
        from pathlib import Path
        root = Path(__file__).parents[1]
        native = (root / "android_src/com/ciaotracker/ble/BluetoothBridge.java").read_text(encoding="utf-8")
        ui = (root / "main.py").read_text(encoding="utf-8")
        native_ring = native[native.index("public void ringTracker(String address)"):native.index("private BluetoothGattCharacteristic alertCharacteristic")]
        self.assertIn("stopRingTracker(String address)", native)
        self.assertNotIn("postDelayed", native_ring)
        self.assertIn("STOP RING", ui)
        self.assertIn("self._ringing_addresses", ui)

    def test_android_service_survives_activity_task_removal(self):
        from pathlib import Path
        root = Path(__file__).parents[1]
        service = (root / "android_src/com/ciaotracker/ble/TrackerForegroundService.java").read_text(encoding="utf-8")
        manifest = (root / "android_manifest_application.xml").read_text(encoding="utf-8")
        self.assertIn('android:stopWithTask="false"', manifest)
        self.assertIn("START_STICKY", service)
        task_removed = service[service.index("public void onTaskRemoved"):service.index("public void onDestroy")]
        self.assertIn("ensureForeground(", task_removed)
        self.assertIn("reconnectDesiredAddresses()", task_removed)
        self.assertIn("STOP MONITORING", service)

    def test_update_installer_verifies_package_version_and_signer_before_install(self):
        from pathlib import Path
        root = Path(__file__).parents[1]
        service = (root / "android_src/com/ciaotracker/ble/TrackerForegroundService.java").read_text(encoding="utf-8")
        updater = (root / "ciao_tracker/github_updater.py").read_text(encoding="utf-8")
        app = (root / "main.py").read_text(encoding="utf-8")
        self.assertIn("validateUpdateApk", service)
        self.assertIn("getPackageArchiveInfo", service)
        self.assertIn("signingCertificateSet", service)
        self.assertIn("validate_apk_update", updater)
        self.assertIn("ACTION_INSTALL_PACKAGE", updater)
        self.assertIn("canRequestPackageInstalls", updater)
        self.assertIn("pending_update_install_uri", app)
        self.assertIn("_attempt_pending_update_install", app)

    def test_android_background_service_has_custom_options_and_boot_restore(self):
        from pathlib import Path
        root = Path(__file__).parents[1]
        service = (root / "android_src/com/ciaotracker/ble/TrackerForegroundService.java").read_text(encoding="utf-8")
        receiver = (root / "android_src/com/ciaotracker/ble/TrackerBootReceiver.java").read_text(encoding="utf-8")
        manifest = (root / "android_manifest_application.xml").read_text(encoding="utf-8")
        extra = (root / "android_manifest_extra.xml").read_text(encoding="utf-8")
        for setting in ("KEY_START_AT_BOOT", "KEY_KEEP_BACKGROUND", "KEY_CONNECTION_ALERTS",
                        "KEY_RECONNECT_MODE", "KEY_BATTERY_POLL_MINUTES"):
            self.assertIn(setting, service)
        self.assertIn("setServiceOptions", service)
        self.assertIn("KEY_AUTO_UPDATE_CHECKS", service)
        self.assertIn("checkForUpdatesInBackground", service)
        self.assertIn("scheduleBackgroundUpdateCheck", service)
        self.assertIn("ACTION_BOOT_RESTORE", receiver)
        self.assertIn("startForegroundService", receiver)
        self.assertIn("TrackerBootReceiver", manifest)
        self.assertIn("RECEIVE_BOOT_COMPLETED", extra)

    def test_update_notification_has_ignore_and_install_actions(self):
        from pathlib import Path
        root = Path(__file__).parents[1]
        service = (root / "android_src/com/ciaotracker/ble/TrackerForegroundService.java").read_text(encoding="utf-8")
        manager = (root / "ciao_tracker/ble_android.py").read_text(encoding="utf-8")
        app = (root / "main.py").read_text(encoding="utf-8")
        self.assertIn("notifyUpdateAvailable", service)
        self.assertIn("IGNORE VERSION", service)
        self.assertIn('"INSTALL"', service)
        self.assertIn("getIgnoredUpdateVersion", manager)
        self.assertIn("notify_update_available", app)
        self.assertIn("consume_pending_update_install", app)

    def test_feature_ideas_are_submitted_through_github_and_collected(self):
        from pathlib import Path
        root = Path(__file__).parents[1]
        helper = (root / "ciao_tracker/feature_suggestions.py").read_text(encoding="utf-8")
        workflow = (root / ".github/workflows/collect-feature-ideas.yml").read_text(encoding="utf-8")
        self.assertIn("build_feature_suggestion_url", helper)
        self.assertIn("issues/new", helper)
        self.assertIn("ideas.txt", workflow)
        self.assertIn("createOrUpdateFileContents", workflow)

if __name__ == "__main__":
    unittest.main(verbosity=2)
