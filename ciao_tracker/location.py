"""Phone GPS helpers with validation, accuracy checks and freshness handling.

A Ciao tracker has no GPS receiver. These helpers describe the phone's location
when it detects a saved Bluetooth tracker; they never claim the tag itself has
GPS coordinates.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math
import time
from typing import Any, Callable


def _finite_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def utc_timestamp(value: Any = None) -> str:
    """Return a normalized UTC ISO timestamp."""
    if isinstance(value, datetime):
        parsed = value
    elif value is None or value == "":
        parsed = datetime.now(timezone.utc)
    else:
        numeric = _finite_float(value)
        if numeric is not None:
            # Some location providers expose Unix milliseconds; most use seconds.
            parsed = datetime.fromtimestamp(numeric / 1000.0 if numeric > 10_000_000_000 else numeric,
                                            tz=timezone.utc)
        else:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def normalize_location(
    latitude: Any,
    longitude: Any,
    accuracy_m: Any = None,
    *,
    timestamp: Any = None,
    provider: Any = None,
    altitude_m: Any = None,
    speed_mps: Any = None,
    bearing_deg: Any = None,
    source: str = "gps",
) -> dict[str, Any] | None:
    """Validate and normalize a location provider callback.

    Invalid/non-finite coordinates are rejected. Zero-metre accuracy is kept as
    a valid value (rather than treated as missing). Optional sensor fields are
    included only when numeric and finite.
    """
    lat = _finite_float(latitude)
    lon = _finite_float(longitude)
    if lat is None or lon is None or not (-90.0 <= lat <= 90.0) or not (-180.0 <= lon <= 180.0):
        return None

    accuracy = _finite_float(accuracy_m)
    if accuracy is not None and accuracy < 0:
        accuracy = None

    result: dict[str, Any] = {
        "latitude": lat,
        "longitude": lon,
        "accuracy_m": accuracy,
        "timestamp": utc_timestamp(timestamp),
        "source": str(source or "gps").lower(),
        "provider": str(provider).strip() if provider else None,
    }
    for input_name, output_name in (
        ("altitude_m", "altitude_m"),
        ("speed_mps", "speed_mps"),
        ("bearing_deg", "bearing_deg"),
    ):
        value = _finite_float({"altitude_m": altitude_m, "speed_mps": speed_mps,
                               "bearing_deg": bearing_deg}[input_name])
        if value is not None:
            if output_name == "speed_mps" and value < 0:
                continue
            if output_name == "bearing_deg":
                value %= 360.0
            result[output_name] = value
    return result


def location_age_seconds(location: dict[str, Any] | None, now: Any = None) -> float:
    """Return location age in seconds; unknown timestamps are considered stale."""
    if not location or not location.get("timestamp"):
        return float("inf")
    try:
        stamp = datetime.fromisoformat(str(location["timestamp"]).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        stamp_epoch = stamp.timestamp()
        if isinstance(now, datetime):
            now_epoch = now.timestamp()
        elif now is None:
            now_epoch = time.time()
        else:
            now_epoch = float(now)
        return max(0.0, now_epoch - stamp_epoch)
    except (TypeError, ValueError, OverflowError, OSError):
        return float("inf")


def location_is_fresh(location: dict[str, Any] | None, max_age_s: float = 300,
                       now: Any = None) -> bool:
    """Manual test coordinates remain available; live GPS fixes expire."""
    if not location:
        return False
    if str(location.get("source") or "").lower() == "manual":
        return True
    if str(location.get("source") or "").lower() != "gps":
        return False
    age = location_age_seconds(location, now=now)
    return 0 <= age <= max(1.0, float(max_age_s))


def location_is_usable(location: dict[str, Any] | None, *, max_age_s: float = 300,
                       max_accuracy_m: float = 200, now: Any = None) -> bool:
    """Whether a fix is fresh enough and precise enough for a tracker sighting."""
    if not location_is_fresh(location, max_age_s=max_age_s, now=now):
        return False
    accuracy = _finite_float(location.get("accuracy_m"))
    return accuracy is None or accuracy <= max(1.0, float(max_accuracy_m))


def distance_m(first: dict[str, Any] | None, second: dict[str, Any] | None) -> float | None:
    """Great-circle distance between two latitude/longitude mappings."""
    if not first or not second:
        return None
    lat1, lon1 = _finite_float(first.get("latitude")), _finite_float(first.get("longitude"))
    lat2, lon2 = _finite_float(second.get("latitude")), _finite_float(second.get("longitude"))
    if None in (lat1, lon1, lat2, lon2):
        return None
    radius = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return radius * 2 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def should_record_sighting(
    previous: dict[str, Any] | None,
    location: dict[str, Any] | None,
    *,
    now: Any = None,
    min_interval_s: float = 120,
    no_location_interval_s: float = 300,
    radius_m: float = 50,
) -> bool:
    """Record first detections, meaningful movement, or a timed refresh.

    Nearby repeated BLE advertisements no longer flood the history. A tracker is
    recorded again after moving beyond radius_m, after min_interval_s with a fix,
    or after a slower interval when no usable location is available.
    """
    if not previous:
        return True
    try:
        current_epoch = time.time() if now is None else (now.timestamp() if isinstance(now, datetime) else float(now))
        previous_time = datetime.fromisoformat(str(previous.get("seen_at") or "").replace("Z", "+00:00"))
        if previous_time.tzinfo is None:
            previous_time = previous_time.replace(tzinfo=timezone.utc)
        elapsed = max(0.0, current_epoch - previous_time.timestamp())
    except (TypeError, ValueError, OverflowError, OSError):
        return True

    previous_location = {
        "latitude": previous.get("latitude"),
        "longitude": previous.get("longitude"),
    }
    moved = distance_m(previous_location, location)
    has_current_fix = location is not None and location.get("latitude") is not None and location.get("longitude") is not None
    has_previous_fix = previous.get("latitude") is not None and previous.get("longitude") is not None

    if has_current_fix and not has_previous_fix:
        return True
    if has_current_fix and has_previous_fix and moved is not None and moved >= max(1.0, float(radius_m)):
        return True
    interval = min_interval_s if has_current_fix else no_location_interval_s
    return elapsed >= max(1.0, float(interval))


class LocationProvider:
    """Plyer GPS adapter that filters invalid and very inaccurate callbacks."""

    def __init__(self, on_location: Callable[[dict[str, Any]], None], on_status=None,
                 max_accuracy_m: float = 200):
        self.on_location = on_location
        self.on_status = on_status or (lambda _message: None)
        self.max_accuracy_m = max(1.0, float(max_accuracy_m))
        self._gps = None
        self.running = False
        self.last_fix: dict[str, Any] | None = None

    def start(self) -> bool:
        if self.running:
            self.on_status("GPS is already running.")
            return True
        try:
            from plyer import gps
            self._gps = gps
            gps.configure(on_location=self._location_callback,
                          on_status=self._status_callback)
            # A modest distance/time interval reduces battery drain while still
            # refreshing a moving phone often enough for tracker sightings.
            gps.start(minTime=2000, minDistance=3)
            self.running = True
            self.on_status("GPS requested. Waiting for a precise phone location fix…")
            return True
        except Exception as exc:
            self.running = False
            self.on_status(f"GPS unavailable on this device: {exc}")
            return False

    def stop(self) -> None:
        try:
            if self._gps is not None:
                self._gps.stop()
        except Exception:
            pass
        self.running = False
        self.on_status("GPS stopped.")

    def _location_callback(self, **kwargs):
        try:
            data = normalize_location(
                kwargs.get("lat"), kwargs.get("lon"),
                kwargs.get("accuracy") if kwargs.get("accuracy") is not None else kwargs.get("accuracy_m"),
                timestamp=kwargs.get("timestamp"),
                provider=kwargs.get("provider"),
                altitude_m=kwargs.get("altitude"),
                speed_mps=kwargs.get("speed"),
                bearing_deg=kwargs.get("bearing"),
            )
            if data is None:
                self.on_status("GPS update ignored: the device returned invalid coordinates.")
                return
            accuracy = data.get("accuracy_m")
            if accuracy is not None and accuracy > self.max_accuracy_m:
                self.on_status(
                    f"GPS fix is too imprecise (±{accuracy:.0f} m). Waiting for a better fix."
                )
                return
            self.last_fix = data
            self.on_location(data)
            if accuracy is None:
                self.on_status(f"GPS fix: {data['latitude']:.6f}, {data['longitude']:.6f} (accuracy unavailable)")
            else:
                grade = "excellent" if accuracy <= 10 else "good" if accuracy <= 30 else "fair"
                self.on_status(
                    f"GPS {grade} fix: ±{accuracy:.0f} m • "
                    f"{data['latitude']:.6f}, {data['longitude']:.6f}"
                )
        except Exception as exc:
            self.on_status(f"GPS data error: {exc}")

    def _status_callback(self, stype, status):
        self.on_status(f"GPS {stype}: {status}")
