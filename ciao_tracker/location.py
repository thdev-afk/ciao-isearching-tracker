"""Optional phone GPS wrapper. Desktop users can enter a test coordinate manually."""
from __future__ import annotations
from typing import Callable, Any


class LocationProvider:
    def __init__(self, on_location: Callable[[dict[str, Any]], None], on_status=None):
        self.on_location = on_location
        self.on_status = on_status or (lambda _message: None)
        self._gps = None
        self.running = False

    def start(self) -> bool:
        try:
            from plyer import gps
            self._gps = gps
            gps.configure(on_location=self._location_callback,
                          on_status=self._status_callback)
            gps.start(minTime=1000, minDistance=1)
            self.running = True
            self.on_status("GPS requested. Waiting for a location fix…")
            return True
        except Exception as exc:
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
            data = {
                "latitude": float(kwargs["lat"]),
                "longitude": float(kwargs["lon"]),
                "accuracy_m": float(kwargs.get("accuracy") or kwargs.get("accuracy_m"))
                              if (kwargs.get("accuracy") or kwargs.get("accuracy_m")) is not None else None,
            }
            self.on_location(data)
            self.on_status(f"GPS fix: {data['latitude']:.6f}, {data['longitude']:.6f}")
        except Exception as exc:
            self.on_status(f"GPS data error: {exc}")

    def _status_callback(self, stype, status):
        self.on_status(f"GPS {stype}: {status}")
