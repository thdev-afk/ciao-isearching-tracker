import sys
import types
import unittest
from unittest.mock import patch

from ciao_tracker.github_updater import APP_VERSION, is_newer_version, _is_github_url, _create_ssl_context, poll_apk_download


class GithubUpdaterTests(unittest.TestCase):
    def test_newer_release_is_detected(self):
        self.assertTrue(is_newer_version('1.8.4', '1.8.3'))

    def test_same_release_is_not_newer(self):
        self.assertFalse(is_newer_version('v1.8.3', '1.8.3'))

    def test_older_release_is_not_newer(self):
        self.assertFalse(is_newer_version('1.8.2', '1.8.3'))

    def test_patch_versions_compare_numerically(self):
        self.assertTrue(is_newer_version('1.10.0', '1.9.9'))

    def test_app_version_is_set(self):
        self.assertEqual(APP_VERSION, '1.12.1')

    def test_ssl_context_keeps_certificate_and_hostname_checks_enabled(self):
        context = _create_ssl_context()
        self.assertEqual(context.verify_mode, 2)
        self.assertTrue(context.check_hostname)

    def test_github_asset_urls_must_use_exact_https_host(self):
        self.assertTrue(_is_github_url("https://github.com/example/repo/releases/download/v1/app.apk"))
        self.assertFalse(_is_github_url("http://github.com/example/app.apk"))
        self.assertFalse(_is_github_url("https://github.com.attacker.example/app.apk"))
        self.assertFalse(_is_github_url("https://example.com/app.apk"))

    def test_download_status_uses_explicit_android_query_class(self):
        class FakeQuery:
            def setFilterById(self, download_id):
                self.download_id = download_id

        class FakeCursor:
            def moveToFirst(self):
                return True
            def getColumnIndex(self, name):
                return 1 if name == "status" else 2
            def getInt(self, column):
                return 2
            def close(self):
                self.closed = True

        cursor = FakeCursor()
        class FakeManager:
            def query(self, query):
                self.query_arg = query
                return cursor

        manager = FakeManager()
        activity = types.SimpleNamespace(
            getSystemService=lambda service: manager
        )
        calls = []
        def fake_autoclass(name):
            calls.append(name)
            if name == "org.kivy.android.PythonActivity":
                return types.SimpleNamespace(mActivity=activity)
            if name == "android.content.Context":
                return types.SimpleNamespace(DOWNLOAD_SERVICE="download")
            if name == "android.app.DownloadManager":
                return types.SimpleNamespace(COLUMN_STATUS="status", COLUMN_REASON="reason",
                    STATUS_SUCCESSFUL=8, STATUS_FAILED=16)
            if name == "android.app.DownloadManager$Query":
                return FakeQuery
            raise AssertionError("Unexpected Android class: " + name)

        fake_jnius = types.ModuleType("jnius")
        fake_jnius.autoclass = fake_autoclass
        with patch.dict(sys.modules, {"jnius": fake_jnius}):
            state = poll_apk_download(42)

        self.assertEqual(state, {"status": "pending"})
        self.assertEqual(manager.query_arg.download_id, 42)
        self.assertIn("android.app.DownloadManager$Query", calls)
        self.assertTrue(cursor.closed)


    def test_installer_uses_android_install_action_and_read_grant(self):
        from ciao_tracker.github_updater import launch_apk_installer

        class FakeIntent:
            ACTION_INSTALL_PACKAGE = "android.intent.action.INSTALL_PACKAGE"
            FLAG_ACTIVITY_NEW_TASK = 1
            FLAG_GRANT_READ_URI_PERMISSION = 2
            def __init__(self, action):
                self.action = action
                self.flags = 0
            def setData(self, uri):
                self.uri = uri
            def setClipData(self, clip):
                self.clip = clip
            def addFlags(self, flags):
                self.flags |= flags

        class FakeClipData:
            @staticmethod
            def newRawUri(label, uri):
                return (label, uri)

        class FakePackageManager:
            def canRequestPackageInstalls(self):
                return True

        activity = types.SimpleNamespace(
            getPackageManager=lambda: FakePackageManager(),
            startActivity=lambda intent: setattr(activity, "started_intent", intent),
        )
        def fake_autoclass(name):
            if name == "org.kivy.android.PythonActivity":
                return types.SimpleNamespace(mActivity=activity)
            if name == "android.os.Build":
                return types.SimpleNamespace(VERSION=types.SimpleNamespace(SDK_INT=35))
            if name == "android.content.Intent":
                return FakeIntent
            if name == "android.content.ClipData":
                return FakeClipData
            raise AssertionError("Unexpected Android class: " + name)

        fake_jnius = types.ModuleType("jnius")
        fake_jnius.autoclass = fake_autoclass
        with patch.dict(sys.modules, {"jnius": fake_jnius}):
            launch_apk_installer("content://downloads/my_downloads/42")

        intent = activity.started_intent
        self.assertEqual(intent.action, FakeIntent.ACTION_INSTALL_PACKAGE)
        self.assertEqual(intent.uri, "content://downloads/my_downloads/42")
        self.assertEqual(type(intent.uri), str)  # persisted URI strings are normalized to android.net.Uri
        self.assertTrue(intent.flags & FakeIntent.FLAG_GRANT_READ_URI_PERMISSION)
        self.assertEqual(intent.clip, ("Ciao Tracker update", "content://downloads/my_downloads/42"))

    def test_installer_refuses_to_launch_without_unknown_source_permission(self):
        from ciao_tracker.github_updater import launch_apk_installer

        activity = types.SimpleNamespace(
            getPackageManager=lambda: types.SimpleNamespace(canRequestPackageInstalls=lambda: False),
            startActivity=lambda intent: self.fail("Installer must not start without permission"),
        )
        def fake_autoclass(name):
            if name == "org.kivy.android.PythonActivity":
                return types.SimpleNamespace(mActivity=activity)
            if name == "android.os.Build":
                return types.SimpleNamespace(VERSION=types.SimpleNamespace(SDK_INT=35))
            raise AssertionError("Unexpected Android class: " + name)

        fake_jnius = types.ModuleType("jnius")
        fake_jnius.autoclass = fake_autoclass
        with patch.dict(sys.modules, {"jnius": fake_jnius}):
            with self.assertRaises(PermissionError):
                launch_apk_installer("content://downloads/my_downloads/42")


if __name__ == '__main__':
    unittest.main()
