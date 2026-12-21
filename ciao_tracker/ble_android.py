"""Android BLE client backed by TrackerForegroundService.

The Java service owns BluetoothGatt connections, reconnects while the app is in
its background, and handles Find My Phone audio/vibration. Python receives a
small JSON event queue while the Kivy Activity is active.
"""
from __future__ import annotations

import json
from typing import Any, Callable

from kivy.clock import Clock


PROPERTY_NAMES = {
    0x02: "read",
    0x04: "write-without-response",
    0x08: "write",
    0x10: "notify",
    0x20: "indicate",
}


class AndroidBLEManager:
    ACTION_SCAN = "com.ciaotracker.action.SCAN"
    ACTION_SCAN_STOP = "com.ciaotracker.action.SCAN_STOP"
    ACTION_CONNECT = "com.ciaotracker.action.CONNECT"
    ACTION_DISCONNECT = "com.ciaotracker.action.DISCONNECT"
    ACTION_DISCONNECT_ALL = "com.ciaotracker.action.DISCONNECT_ALL"
    ACTION_RING = "com.ciaotracker.action.RING"
    ACTION_STOP_RING = "com.ciaotracker.action.STOP_RING"
    ACTION_STOP_ALARM = "com.ciaotracker.action.STOP_ALARM"
    ACTION_ATTACH = "com.ciaotracker.action.ATTACH"
    ACTION_SET_FIND_ENABLED = "com.ciaotracker.action.SET_FIND_ENABLED"
    ACTION_SET_BATTERY_ALERTS = "com.ciaotracker.action.SET_BATTERY_ALERTS"

    def __init__(self, emit: Callable[[dict[str, Any]], None]):
        self.emit = emit
        from jnius import autoclass

        PythonActivity = autoclass("org.kivy.android.PythonActivity")
        self.activity = PythonActivity.mActivity
        self.service = autoclass("com.ciaotracker.ble.TrackerForegroundService")
        self._poll_event = Clock.schedule_interval(self._poll_events, 0.20)
        self._detached = False
        self._attached = False
        # Settings may be loaded during app construction, before the Android
        # Nearby Devices permission dialog has completed. Cache them here so
        # no service (and no Bluetooth API) is touched prematurely.
        self._pending_find_phone_enabled = None
        self._pending_battery_alerts = None
        self._pending_tracker_names: dict[str, str] = {}

    def attach(self):
        """Start the native BLE service only after runtime permission is granted."""
        if self._attached:
            return True
        if not self._command(self.ACTION_ATTACH):
            return False
        self._attached = True
        if self._pending_find_phone_enabled is not None:
            self._command(self.ACTION_SET_FIND_ENABLED,
                          value=1 if self._pending_find_phone_enabled else 0)
        if self._pending_battery_alerts is not None:
            threshold, enabled = self._pending_battery_alerts
            encoded = max(1, min(50, int(threshold))) + (1000 if enabled else 0)
            self._command(self.ACTION_SET_BATTERY_ALERTS, value=encoded)
        for address, name in list(self._pending_tracker_names.items()):
            self.set_tracker_name(address, name)
        return True

    def _send(self, kind: str, **data: Any) -> None:
        try:
            self.emit({"type": kind, **data})
        except Exception:
            pass

    def _command(self, action: str, address: str = "", value: int = 0) -> None:
        try:
            self.service.command(self.activity, action, str(address or ""), int(value))
            return True
        except Exception as exc:
            self._send("error", message=f"Android background Bluetooth service: {exc}")
            return False

    def _poll_events(self, _dt):
        if self._detached:
            return True
        try:
            raw = str(self.service.drainEventsJson())
            if not raw or raw == "[]":
                return True
            events = json.loads(raw)
            if not isinstance(events, list):
                raise ValueError("Android Bluetooth service returned an invalid event list.")
        except Exception as exc:
            # Do not let a transient JNI/JSON problem escape the Kivy Clock callback.
            self._send("service_poll_error", message=str(exc))
            return True

        for event in events:
            if not isinstance(event, dict):
                continue
            try:
                if "value_hex" in event:
                    try:
                        event["value"] = bytes.fromhex(str(event.pop("value_hex")))
                    except (TypeError, ValueError):
                        event["value"] = b""
                if "services_text" in event:
                    rows = []
                    for line in str(event.pop("services_text") or "").splitlines():
                        fields = line.split("|")
                        if len(fields) != 3:
                            continue
                        service_uuid, characteristic_uuid, raw_props = fields
                        try:
                            bits = int(raw_props)
                        except ValueError:
                            bits = 0
                        props = [name for bit, name in PROPERTY_NAMES.items() if bits & bit]
                        rows.append({"service": service_uuid.lower(),
                                     "uuid": characteristic_uuid.lower(),
                                     "properties": props})
                    event["characteristics"] = rows
                self.emit(event)
            except Exception as exc:
                self._send("service_poll_error", message=f"Could not process a Bluetooth event: {exc}")
        return True

    def start_scan(self, seconds: int = 10):
        try:
            if not self._attached:
                raise RuntimeError("Bluetooth service is not attached; grant Nearby Devices permission first.")
            duration = max(3, min(30, int(seconds)))
            self._send("scan_started", seconds=duration)
            self._command(self.ACTION_SCAN, value=duration)
            return True
        except Exception as exc:
            self._send("error", message=f"Nearby scan could not be started: {exc}")
            self._send("scan_finished")
            return False

    def stop_scan(self):
        self._command(self.ACTION_SCAN_STOP)
        self._send("scan_stop_requested")

    def connect(self, address: str):
        if not self._attached:
            self._send("error", message="Nearby Devices permission is required before connecting.")
            return
        self._command(self.ACTION_CONNECT, address)

    def disconnect(self, address: str):
        self._command(self.ACTION_DISCONNECT, address)

    def disconnect_all(self):
        self._command(self.ACTION_DISCONNECT_ALL)

    def ring_tracker(self, address: str):
        """Start standard Immediate Alert until explicitly stopped."""
        self._command(self.ACTION_RING, address)

    def stop_ring_tracker(self, address: str):
        """Send Immediate Alert level 0 to cancel this tracker alert."""
        self._command(self.ACTION_STOP_RING, address)

    def stop_find_phone_alert(self):
        self._command(self.ACTION_STOP_ALARM)

    def set_tracker_name(self, address: str, name: str):
        """Share a saved display name with Android background notifications."""
        address = str(address or "").strip()
        name = str(name or "").strip() or "Ciao tracker"
        if not address:
            return False
        self._pending_tracker_names[address] = name
        if not self._attached:
            return True
        try:
            self.service.setTrackerName(self.activity, address, name)
            return True
        except Exception as exc:
            self._send("error", message=f"Could not update tracker notification name: {exc}")
            return False

    def set_find_phone_enabled(self, enabled: bool):
        self._pending_find_phone_enabled = bool(enabled)
        if self._attached:
            self._command(self.ACTION_SET_FIND_ENABLED, value=1 if enabled else 0)

    def set_battery_alerts(self, threshold: int, enabled: bool):
        self._pending_battery_alerts = (max(1, min(50, int(threshold))), bool(enabled))
        if self._attached:
            encoded = self._pending_battery_alerts[0] + (1000 if enabled else 0)
            self._command(self.ACTION_SET_BATTERY_ALERTS, value=encoded)

    def set_service_options(self, *, start_at_boot: bool, keep_background: bool,
                            connection_alerts: bool, reconnect_mode: str,
                            battery_poll_minutes: int, auto_update_checks: bool = True):
        """Persist Android-only background service customization options."""
        try:
            self.service.setServiceOptions(
                self.activity, bool(start_at_boot), bool(keep_background),
                bool(connection_alerts),
                "fast" if str(reconnect_mode).lower() == "fast" else "balanced",
                max(5, min(120, int(battery_poll_minutes))),
                bool(auto_update_checks),
            )
            return True
        except Exception as exc:
            self._send("error", message=f"Could not apply background service settings: {exc}")
            return False

    def notify_update_available(self, version: str, apk_url: str = "",
                                apk_name: str = "", release_url: str = ""):
        """Post an Android notification with Ignore Version and Install actions."""
        try:
            self.service.notifyUpdateAvailable(
                self.activity, str(version), str(apk_url or ""),
                str(apk_name or ""), str(release_url or ""),
            )
            return True
        except Exception as exc:
            self._send("error", message=f"Could not show the update notification: {exc}")
            return False

    def ignored_update_version(self) -> str:
        try:
            return str(self.service.getIgnoredUpdateVersion(self.activity) or "")
        except Exception:
            return ""

    def consume_pending_update_install(self):
        """Read the install request placed on the Activity by the update notification."""
        try:
            intent = self.activity.getIntent()
            if not intent or not intent.getBooleanExtra("ciao_update_install", False):
                return None
            result = {
                "version": str(intent.getStringExtra("ciao_update_version") or ""),
                "url": str(intent.getStringExtra("ciao_update_url") or ""),
                "apk_name": str(intent.getStringExtra("ciao_update_apk_name") or ""),
                "release_url": str(intent.getStringExtra("ciao_update_release_url") or ""),
            }
            intent.removeExtra("ciao_update_install")
            self.activity.setIntent(intent)
            return result if result["url"] else None
        except Exception:
            return None

    def shutdown(self):
        """Detach the UI poller without disconnecting the persistent service."""
        self._detached = True
        try:
            self._poll_event.cancel()
        except Exception:
            pass

    def resume(self):
        if self._detached:
            self._detached = False
            self._poll_event = Clock.schedule_interval(self._poll_events, 0.20)
