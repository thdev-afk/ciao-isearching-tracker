"""Request Android permissions only when a feature is first used.

Android's system permission sheets are mandatory for Bluetooth, camera, GPS and
notifications. The app does not show an additional Bluetooth enable dialog;
when Bluetooth is off, the connection page explains how to turn it on.
"""
from __future__ import annotations


def ensure_android_permissions(feature: str, callback=None):
    """Request only the runtime permission set required by this Android version.

    Android's permission prompt is the one mandatory system prompt; the app does
    not layer an extra in-app Bluetooth confirmation dialog on top of it.
    """
    try:
        from android.permissions import request_permissions, check_permission
        from jnius import autoclass
        sdk_int = int(autoclass("android.os.Build$VERSION").SDK_INT)
    except Exception:
        if callback:
            callback(True)
        return True

    optional = set()
    if feature == "bluetooth":
        if sdk_int >= 31:
            requested = [
                "android.permission.BLUETOOTH_SCAN",
                "android.permission.BLUETOOTH_CONNECT",
            ]
            if sdk_int >= 33:
                # Notifications improve background visibility but must not block BLE.
                requested.append("android.permission.POST_NOTIFICATIONS")
                optional.add("android.permission.POST_NOTIFICATIONS")
        else:
            # Android 6–11 require location permission to return BLE scan results.
            requested = ["android.permission.ACCESS_FINE_LOCATION"]
    elif feature == "camera":
        requested = ["android.permission.CAMERA"]
    elif feature == "location":
        requested = [
            "android.permission.ACCESS_FINE_LOCATION",
            "android.permission.ACCESS_COARSE_LOCATION",
        ]
    else:
        requested = []

    missing = []
    for permission in requested:
        try:
            if not check_permission(permission):
                missing.append(permission)
        except Exception:
            missing.append(permission)

    if not missing:
        if callback:
            callback(True)
        return True

    def _finished(permissions, grants):
        # python-for-android versions have reported permission results as either
        # booleans or Android PackageManager integers (0 = GRANTED, -1 = DENIED).
        # Do not use bool(0): it would incorrectly treat a successful grant as denied.
        def is_granted(result):
            if isinstance(result, bool):
                return result
            try:
                return int(result) == 0
            except (TypeError, ValueError):
                return str(result).strip().lower() in {"granted", "true", "yes"}

        by_permission = {
            str(permission): is_granted(result)
            for permission, result in zip(permissions, grants)
        }
        required = [permission for permission in missing if permission not in optional]
        granted = all(by_permission.get(permission, False) for permission in required)
        if callback:
            callback(granted)

    try:
        request_permissions(missing, _finished)
        return False
    except TypeError:
        # Compatibility fallback for older python-for-android permission APIs.
        try:
            request_permissions(missing)
            required = [permission for permission in missing if permission not in optional]
            if callback:
                callback(all(check_permission(permission) for permission in required))
            return True
        except Exception:
            if callback:
                callback(False)
            return False
    except Exception:
        if callback:
            callback(False)
        return False


def request_android_permissions():
    """Compatibility alias; startup deliberately requests nothing."""
    return True
