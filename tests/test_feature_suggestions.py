import unittest
from urllib.parse import parse_qs, urlparse

from ciao_tracker.feature_suggestions import build_feature_suggestion_url


class FeatureSuggestionTests(unittest.TestCase):
    def test_url_prefills_issue_title_and_body_for_github_template(self):
        url = build_feature_suggestion_url("Map filters", "Let people filter map pins by tracker.")
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        self.assertEqual(parsed.netloc, "github.com")
        self.assertEqual(parsed.path, "/thdev-afk/ciao-isearching-tracker/issues/new")
        self.assertEqual(query["template"], ["feature_suggestion.md"])
        self.assertEqual(query["title"], ["[Feature Idea] Map filters"])
        self.assertIn("filter map pins", query["body"][0])

    def test_empty_and_oversized_suggestions_are_rejected(self):
        with self.assertRaises(ValueError):
            build_feature_suggestion_url("", "Some details")
        with self.assertRaises(ValueError):
            build_feature_suggestion_url("An idea", "")
        with self.assertRaises(ValueError):
            build_feature_suggestion_url("An idea", "x" * 5001)


if __name__ == "__main__":
    unittest.main()
