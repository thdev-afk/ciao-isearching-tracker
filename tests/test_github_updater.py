import unittest

from ciao_tracker.github_updater import APP_VERSION, is_newer_version, _is_github_url, _create_ssl_context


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
        self.assertEqual(APP_VERSION, '1.8.9')

    def test_ssl_context_keeps_certificate_and_hostname_checks_enabled(self):
        context = _create_ssl_context()
        self.assertEqual(context.verify_mode, 2)
        self.assertTrue(context.check_hostname)

    def test_github_asset_urls_must_use_exact_https_host(self):
        self.assertTrue(_is_github_url("https://github.com/example/repo/releases/download/v1/app.apk"))
        self.assertFalse(_is_github_url("http://github.com/example/app.apk"))
        self.assertFalse(_is_github_url("https://github.com.attacker.example/app.apk"))
        self.assertFalse(_is_github_url("https://example.com/app.apk"))


if __name__ == '__main__':
    unittest.main()
