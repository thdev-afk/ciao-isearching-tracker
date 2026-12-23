"""Regression tests for phone UI wiring and Android background BLE setup."""
from pathlib import Path
import ast
import sys
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class PhoneBuildRegressionTests(unittest.TestCase):
    def test_scan_button_handler_exists(self):
        tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
        methods = {
            node.name for cls in tree.body if isinstance(cls, ast.ClassDef)
            for node in cls.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertIn("_start_scan", methods)
        self.assertIn("_build_trackers", methods)

    def test_android_scan_can_be_stopped(self):
        manager = (ROOT / "ciao_tracker" / "ble_android.py").read_text(encoding="utf-8")
        service = (ROOT / "android_src/com/ciaotracker/ble/TrackerForegroundService.java").read_text(encoding="utf-8")
        bridge = (ROOT / "android_src/com/ciaotracker/ble/BluetoothBridge.java").read_text(encoding="utf-8")
        self.assertIn("ACTION_SCAN_STOP", manager)
        self.assertIn("ACTION_SCAN_STOP", service)
        self.assertIn("public void stopScan()", bridge)

    def test_connected_device_foreground_service_declared(self):
        manifest = (ROOT / "android_manifest_application.xml").read_text(encoding="utf-8")
        permissions = (ROOT / "android_manifest_extra.xml").read_text(encoding="utf-8")
        spec = (ROOT / "buildozer.spec").read_text(encoding="utf-8")
        self.assertIn('android:foregroundServiceType="connectedDevice"', manifest)
        self.assertIn("FOREGROUND_SERVICE_CONNECTED_DEVICE", permissions)
        self.assertIn("BLUETOOTH_CONNECT", spec)
        self.assertIn("fullscreen = 1", spec)
        self.assertIn('android:stopWithTask="false"', manifest)


    def test_android_bridge_preserves_actual_parent_service_uuid(self):
        bridge = (ROOT / "android_src/com/ciaotracker/ble/BluetoothBridge.java").read_text(encoding="utf-8")
        service = (ROOT / "android_src/com/ciaotracker/ble/TrackerForegroundService.java").read_text(encoding="utf-8")
        self.assertIn("characteristic.getService()", bridge)
        self.assertIn("String serviceUuid, String uuid", service)
        self.assertIn("UUID_BATTERY_SERVICE.equals(normalizedService)", service)
        self.assertIn("readCharacteristic(address, UUID_BATTERY_SERVICE, UUID_BATTERY)", service)
        self.assertIn("if (isNotify && UUID_SINGLE.equals(normalized))", service)
        self.assertIn("queueButtonPress(address, normalized, normalizedService, bytes)", service)
        self.assertIn("DOUBLE_PRESS_WINDOW_MS = 450L", service)
        self.assertNotIn("UUID_DOUBLE", service)

    def test_android_permissions_accept_package_manager_grant_integer(self):
        source = (ROOT / "ciao_tracker/platform_permissions.py").read_text(encoding="utf-8")
        self.assertIn("return int(result) == 0", source)
        self.assertIn("def _granted_value(result)", source)
        self.assertIn("_granted_value(grant)", source)

    def test_first_startup_requests_all_feature_permissions_together(self):
        from ciao_tracker.platform_permissions import request_startup_permissions

        android_module = types.ModuleType("android")
        permissions_module = types.ModuleType("android.permissions")
        requested_payload = {}

        def request_permissions(names, callback):
            requested_payload["names"] = list(names)
            callback(list(names), [0 if name != "android.permission.POST_NOTIFICATIONS" else -1
                                   for name in names])

        permissions_module.request_permissions = request_permissions
        permissions_module.check_permission = lambda _name: False
        android_module.permissions = permissions_module
        jnius_module = types.ModuleType("jnius")
        jnius_module.autoclass = lambda _name: types.SimpleNamespace(SDK_INT=35)
        callback_values = []

        with patch.dict(sys.modules, {
            "android": android_module,
            "android.permissions": permissions_module,
            "jnius": jnius_module,
        }):
            request_startup_permissions(callback_values.append)

        requested = requested_payload["names"]
        for permission in (
            "android.permission.BLUETOOTH_SCAN",
            "android.permission.BLUETOOTH_CONNECT",
            "android.permission.ACCESS_FINE_LOCATION",
            "android.permission.ACCESS_COARSE_LOCATION",
            "android.permission.CAMERA",
            "android.permission.POST_NOTIFICATIONS",
        ):
            self.assertIn(permission, requested)
        self.assertEqual(len(callback_values), 1)
        summary = callback_values[0]
        self.assertTrue(summary["bluetooth_ready"])
        self.assertTrue(summary["location_ready"])
        self.assertTrue(summary["camera_ready"])
        self.assertFalse(summary["notifications_ready"])

    def test_android_permission_callback_accepts_zero_and_optional_notification_denial(self):
        from ciao_tracker.platform_permissions import ensure_android_permissions

        android_module = types.ModuleType("android")
        permissions_module = types.ModuleType("android.permissions")
        requested_payload = {}

        def request_permissions(names, callback):
            requested_payload["names"] = list(names)
            # Android PackageManager.PERMISSION_GRANTED is 0. Notification is optional.
            callback(list(names), [0 if name != "android.permission.POST_NOTIFICATIONS" else -1
                                   for name in names])

        permissions_module.request_permissions = request_permissions
        permissions_module.check_permission = lambda _name: False
        android_module.permissions = permissions_module
        jnius_module = types.ModuleType("jnius")
        jnius_module.autoclass = lambda _name: types.SimpleNamespace(SDK_INT=35)
        callback_values = []

        with patch.dict(sys.modules, {
            "android": android_module,
            "android.permissions": permissions_module,
            "jnius": jnius_module,
        }):
            ensure_android_permissions("bluetooth", callback_values.append)

        self.assertIn("android.permission.BLUETOOTH_SCAN", requested_payload["names"])
        self.assertIn("android.permission.BLUETOOTH_CONNECT", requested_payload["names"])
        self.assertEqual(callback_values, [True])

    def test_android_button_alarm_is_not_started_twice(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("if self.is_android:\n                # The native foreground service already starts", source)




class MapAndFindPhoneRegressionTests(unittest.TestCase):
    def test_map_page_has_explicit_zoom_phone_and_tracker_navigation(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn('"ZOOM −"', source)
        self.assertIn('"ZOOM +"', source)
        self.assertIn('"MY PHONE"', source)
        self.assertIn('"ALL PINS"', source)
        self.assertIn('self._focus_tracker_location, tracker["address"]', source)
        self.assertIn('self._set_phone_map_marker(self.last_location)', source)

    def test_find_phone_temporarily_raises_and_restores_alarm_volume(self):
        service = (ROOT / "android_src/com/ciaotracker/ble/TrackerForegroundService.java").read_text(encoding="utf-8")
        self.assertIn("AudioManager.STREAM_ALARM", service)
        self.assertIn("raiseAlarmStreamVolume();", service)
        self.assertIn("restoreAlarmStreamVolume();", service)
        self.assertIn("restoreInterruptedAlarmVolume(preferences);", service)

class ButtonMappingRegressionTests(unittest.TestCase):
    def test_2a19_is_not_described_as_double_press(self):
        root = ROOT
        from ciao_tracker.button_events import BATTERY_UUID, SINGLE_PRESS_UUID, classify_button_notification
        self.assertIsNone(classify_button_notification(BATTERY_UUID))
        self.assertEqual(classify_button_notification(SINGLE_PRESS_UUID), "press")
        source = (root / "android_src/com/ciaotracker/ble/TrackerForegroundService.java").read_text(encoding="utf-8")
        self.assertIn("processBatteryAlert(address, bytes[0] & 0xff)", source)
        self.assertNotIn("UUID_DOUBLE", source)

    def test_tutorial_explains_double_press_as_two_ffe1_events(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("Two FFE1 notifications within 450 milliseconds", source)
        self.assertIn("2A19 is the standard battery-level characteristic, not a button event", source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
