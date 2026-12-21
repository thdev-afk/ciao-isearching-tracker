import unittest

from ciao_tracker.platform_permissions import (
    BLUETOOTH_CONNECT,
    BLUETOOTH_SCAN,
    CAMERA,
    COARSE_LOCATION,
    FINE_LOCATION,
    POST_NOTIFICATIONS,
    runtime_permissions_for_sdk,
)


class StartupPermissionPlanTests(unittest.TestCase):
    def test_android_8_to_11_requests_location_and_camera(self):
        permissions = runtime_permissions_for_sdk(30)
        self.assertIn(FINE_LOCATION, permissions)
        self.assertIn(COARSE_LOCATION, permissions)
        self.assertIn(CAMERA, permissions)
        self.assertNotIn(BLUETOOTH_SCAN, permissions)
        self.assertNotIn(POST_NOTIFICATIONS, permissions)

    def test_android_12_requests_nearby_devices_and_location(self):
        permissions = runtime_permissions_for_sdk(31)
        self.assertIn(BLUETOOTH_SCAN, permissions)
        self.assertIn(BLUETOOTH_CONNECT, permissions)
        self.assertIn(FINE_LOCATION, permissions)
        self.assertIn(COARSE_LOCATION, permissions)
        self.assertIn(CAMERA, permissions)
        self.assertNotIn(POST_NOTIFICATIONS, permissions)

    def test_android_13_and_newer_include_notifications(self):
        for sdk in (33, 34, 35, 36):
            with self.subTest(sdk=sdk):
                permissions = runtime_permissions_for_sdk(sdk)
                self.assertIn(POST_NOTIFICATIONS, permissions)

    def test_permission_list_has_no_duplicates(self):
        for sdk in (26, 30, 31, 33, 36):
            with self.subTest(sdk=sdk):
                permissions = runtime_permissions_for_sdk(sdk)
                self.assertEqual(len(permissions), len(set(permissions)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
