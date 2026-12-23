"""Small, testable map viewport helpers for the Ciao Tracker map page."""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping


def clamp_zoom(current: float, delta: int, min_zoom: int = 0, max_zoom: int = 19) -> int:
    """Apply a zoom step while respecting the active tile source limits."""
    low, high = sorted((int(min_zoom), int(max_zoom)))
    try:
        current_value = int(round(float(current)))
    except (TypeError, ValueError, OverflowError):
        current_value = low
    return max(low, min(high, current_value + int(delta)))


def fit_map_view(
    points: Iterable[Mapping],
    min_zoom: int = 0,
    max_zoom: int = 19,
) -> dict | None:
    """Return a center and zoom that should include all valid latitude/longitude points."""
    coordinates = []
    for point in points:
        try:
            latitude = float(point.get("latitude"))
            longitude = float(point.get("longitude"))
        except (AttributeError, TypeError, ValueError, OverflowError):
            continue
        if (not math.isfinite(latitude) or not math.isfinite(longitude)
                or not -90 <= latitude <= 90 or not -180 <= longitude <= 180):
            continue
        coordinates.append((latitude, longitude))

    if not coordinates:
        return None

    low_lat = min(value[0] for value in coordinates)
    high_lat = max(value[0] for value in coordinates)
    low_lon = min(value[1] for value in coordinates)
    high_lon = max(value[1] for value in coordinates)
    center_lat = (low_lat + high_lat) / 2.0
    center_lon = (low_lon + high_lon) / 2.0

    # Longitude distances shrink toward the poles in Web Mercator.
    longitude_scale = max(0.05, abs(math.cos(math.radians(center_lat))))
    latitude_span = max(high_lat - low_lat, 0.0001)
    longitude_span = max((high_lon - low_lon) * longitude_scale, 0.0001)
    span = max(latitude_span, longitude_span)
    suggested_zoom = int(round(math.log2(180.0 / span) - 1.0))
    low_zoom, high_zoom = sorted((int(min_zoom), int(max_zoom)))
    zoom = max(low_zoom, min(high_zoom, suggested_zoom))

    return {"latitude": center_lat, "longitude": center_lon, "zoom": zoom}
