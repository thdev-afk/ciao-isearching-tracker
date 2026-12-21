import unittest

from ciao_tracker.github_updater import APP_VERSION, is_newer_version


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
        self.assertEqual(APP_VERSION, '1.8.3')


if __name__ == '__main__':
    unittest.main()
