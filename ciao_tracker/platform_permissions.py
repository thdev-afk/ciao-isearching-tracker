"""Android runtime-permission planning and requests.

All feature permissions can be requested together during the first app launch.
Android still controls the system dialogs and users may grant or deny each
permission independently. Non-runtime/special access (such as APK install
authorization) must be handled by its own Android settings screen.
"""
from __future__ import annotations


BLUETOOTH_SCAN = "android.permission.BLUETOOTH_SCAN"
BLUETOOTH_CONNECT = "android.permission.BLUETOOTH_CONNECT"
FINE_LOCATION = "android.permission.ACCESS_FINE_LOCATION"
COARSE_LOCATION = "android.permission.ACCESS_COARSE_LOCATION"
CAMERA = "android.permission.CAMERA"
POST_NOTIFICATIONS = "android.permission.POST_NOTIFICATIONS"


def runtime_permissions_for_sdk(sdk_int: int) -> tuple[str, ...]:
    """Return every runtime permission used by the current app on this Android API."""
    sdk = int(sdk_int)
    permissions: list[str] = []

    if sdk >= 31:
        permissions.extend((BLUETOOTH_SCAN, BLUETOOTH_CONNECT))
        # Phone GPS is a separate feature from BLE scanning on Android 12+.
        permissions.extend((FINE_LOCATION, COARSE_LOCATION))
    elif sdk >= 23:
        # Android 6–11 require location permission to scan for BLE devices.
        permissions.extend((FINE_LOCATION, COARSE_LOCATION))

    if sdk >= 23:
        permissions.append(CAMERA)
    if sdk >= 33:
        permissions.append(POST_NOTIFICATIONS)

    return tuple(dict.fromkeys(permissions))


def _granted_value(result) -> bool:
    # python-for-android may return booleans or PackageManager integers.
    # Android uses 0 for GRANTED, so bool(0) must not be used.
    if isinstance(result, bool):
        return result
    try:
        return int(result) == 0
    except (TypeError, ValueError):
        return str(result).strip().lower() in {"granted", "true", "yes"}


def _permission_summary(sdk_int: int, statuses: dict[str, bool]) -> dict:
    permissions = runtime_permissions_for_sdk(sdk_int)
    denied = [permission for permission in permissions if not statuses.get(permission, False)]

    if int(sdk_int) >= 31:
        bluetooth_ready = (
            statuses.get(BLUETOOTH_SCAN, False)
            and statuses.get(BLUETOOTH_CONNECT, False)
        )
    else:
        # Legacy BLE scanning uses fine location permission.
        bluetooth_ready = statuses.get(FINE_LOCATION, False)

    location_ready = (
        statuses.get(FINE_LOCATION, False)
        or statuses.get(COARSE_LOCATION, False)
    ) if int(sdk_int) >= 23 else True

    return {
        "sdk_int": int(sdk_int),
        "requested": list(permissions),
        "granted": dict(statuses),
        "denied": denied,
        "bluetooth_ready": bool(bluetooth_ready),
        "location_ready": bool(location_ready),
        "camera_ready": statuses.get(CAMERA, True),
        "notifications_ready": statuses.get(POST_NOTIFICATIONS, True),
        "all_granted": not denied,
    }


def read_startup_permission_status() -> dict:
    """Read current grants without displaying any system permission prompt."""
    try:
        from android.permissions import check_permission
        from jnius import autoclass
        sdk_int = int(autoclass("android.os.Build$VERSION").SDK_INT)
    except Exception:
        # Desktop preview and non-Android tests have no Android permission gate.
        return _permission_summary(0, {})

    statuses: dict[str, bool] = {}
    for permission in runtime_permissions_for_sdk(sdk_int):
        try:
            statuses[permission] = bool(check_permission(permission))
        except Exception:
            statuses[permission] = False
    return _permission_summary(sdk_int, statuses)


def request_startup_permissions(callback=None):
    """Ask for all missing feature runtime permissions in one Android request.

    The callback receives a summary dictionary. A denied optional permission
    does not stop the app; the affected feature can ask again when used.
    """
    try:
        from android.permissions import request_permissions, check_permission
        from jnius import autoclass
        sdk_int = int(autoclass("android.os.Build$VERSION").SDK_INT)
    except Exception:
        result = _permission_summary(0, {})
        if callback:
            callback(result)
        return True

    permissions = runtime_permissions_for_sdk(sdk_int)
    statuses: dict[str, bool] = {}
    missing: list[str] = []
    for permission in permissions:
        try:
            granted = bool(check_permission(permission))
        except Exception:
            granted = False
        statuses[permission] = granted
        if not granted:
            missing.append(permission)

    if not missing:
        result = _permission_summary(sdk_int, statuses)
        if callback:
            callback(result)
        return True

    def _finished(returned_permissions, grants):
        for permission, grant in zip(returned_permissions, grants):
            statuses[str(permission)] = _granted_value(grant)
        # Re-read the full set, including permissions which were already granted
        # before this request. This also handles partial grants accurately.
        for permission in permissions:
            if permission not in statuses:
                try:
                    statuses[permission] = bool(check_permission(permission))
                except Exception:
                    statuses[permission] = False
        result = _permission_summary(sdk_int, statuses)
        if callback:
            callback(result)

    try:
        request_permissions(missing, _finished)
        return False
    except TypeError:
        # Compatibility with older python-for-android permission helpers that
        # expose a synchronous call signature.
        try:
            request_permissions(missing)
            for permission in missing:
                try:
                    statuses[permission] = bool(check_permission(permission))
                except Exception:
                    statuses[permission] = False
            result = _permission_summary(sdk_int, statuses)
            if callback:
                callback(result)
            return True
        except Exception:
            result = _permission_summary(sdk_int, statuses)
            if callback:
                callback(result)
            return False
    except Exception:
        result = _permission_summary(sdk_int, statuses)
        if callback:
            callback(result)
        return False


def ensure_android_permissions(feature: str, callback=None):
    """Request only the runtime permission set required by one feature."""
    try:
        from android.permissions import request_permissions, check_permission
        from jnius import autoclass
        sdk_int = int(autoclass("android.os.Build$VERSION").SDK_INT)
    except Exception:
        if callback:
            callback(True)
        return True

    if feature == "bluetooth":
        requested = (
            [BLUETOOTH_SCAN, BLUETOOTH_CONNECT] if sdk_int >= 31
            else [FINE_LOCATION]
        )
    elif feature == "camera":
        requested = [CAMERA]
    elif feature == "location":
        # Approximate location is still valid access on Android 12+.
        # Do not keep re-prompting for precise location if coarse was granted.
        try:
            if check_permission(FINE_LOCATION) or check_permission(COARSE_LOCATION):
                if callback:
                    callback(True)
                return True
        except Exception:
            pass
        requested = [FINE_LOCATION, COARSE_LOCATION]
    elif feature == "notifications":
        requested = [POST_NOTIFICATIONS] if sdk_int >= 33 else []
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
        by_permission = {
            str(permission): _granted_value(result)
            for permission, result in zip(permissions, grants)
        }
        granted = all(by_permission.get(permission, False) for permission in missing)
        if callback:
            callback(granted)

    try:
        request_permissions(missing, _finished)
        return False
    except TypeError:
        try:
            request_permissions(missing)
            if callback:
                callback(all(check_permission(permission) for permission in missing))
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
    """Compatibility alias; startup requests all Android runtime permissions."""
    return True
