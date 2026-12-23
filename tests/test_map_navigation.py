import unittest

from ciao_tracker.map_navigation import clamp_zoom, fit_map_view


class MapNavigationTests(unittest.TestCase):
    def test_zoom_controls_can_reach_minimum_and_maximum(self):
        self.assertEqual(clamp_zoom(12, -30, 0, 19), 0)
        self.assertEqual(clamp_zoom(12, 30, 0, 19), 19)
        self.assertEqual(clamp_zoom(12, -1, 0, 19), 11)
        self.assertEqual(clamp_zoom("bad", 1, 0, 19), 1)

    def test_fit_map_centers_between_multiple_valid_points(self):
        view = fit_map_view([
            {"latitude": 43.6, "longitude": -84.8},
            {"latitude": 43.8, "longitude": -84.4},
            {"latitude": None, "longitude": None},
        ])
        self.assertAlmostEqual(view["latitude"], 43.7)
        self.assertAlmostEqual(view["longitude"], -84.6)
        self.assertGreaterEqual(view["zoom"], 0)
        self.assertLessEqual(view["zoom"], 19)

    def test_fit_map_handles_one_point_and_rejects_invalid_coordinates(self):
        view = fit_map_view([{"latitude": 43.6, "longitude": -84.7}])
        self.assertEqual(view["latitude"], 43.6)
        self.assertEqual(view["longitude"], -84.7)
        self.assertEqual(view["zoom"], 19)
        self.assertIsNone(fit_map_view([{"latitude": 95, "longitude": 0}]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
