"""Public GitHub Releases update checker for Ciao Tracker.

The app checks a public repository without requiring a GitHub token. Installation
is intentionally user-confirmed by Android's package installer; apps cannot
silently replace themselves through the normal Android install flow.
"""
from __future__ import annotations

import json
import re
import ssl
import urllib.request
import webbrowser
from urllib.parse import urlparse

APP_VERSION = "1.12.1"
GITHUB_REPOSITORY = "thdev-afk/ciao-isearching-tracker"
LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/releases/latest"


def _version_tuple(value: str) -> tuple[int, ...]:
    match = re.search(r"\d+(?:\.\d+)*", str(value or ""))
    if not match:
        return (0,)
    return tuple(int(part) for part in match.group(0).split("."))


def is_newer_version(candidate: str, current: str = APP_VERSION) -> bool:
    left, right = _version_tuple(candidate), _version_tuple(current)
    width = max(len(left), len(right))
    return left + (0,) * (width - len(left)) > right + (0,) * (width - len(right))


def _create_ssl_context():
    """Use certifi's CA bundle, which is packaged with Android builds."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except (ImportError, OSError, ssl.SSLError):
        return ssl.create_default_context()


def check_latest_release(timeout: float = 10.0) -> dict:
    request = urllib.request.Request(
        LATEST_RELEASE_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "CiaoTracker-Android-Updater",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout, context=_create_ssl_context()) as response:
        release = json.loads(response.read().decode("utf-8"))

    if not isinstance(release, dict):
        raise ValueError("GitHub returned an invalid release response.")
    assets = release.get("assets") or []
    apk = next(
        (asset for asset in assets
         if str(asset.get("name", "")).lower().endswith(".apk")
         and _is_github_url(asset.get("browser_download_url"))),
        None,
    )
    tag = str(release.get("tag_name") or "")
    version = tag.lstrip("vV")
    if not version or not re.search(r"^\d+(?:\.\d+){1,3}$", version):
        raise ValueError("The latest GitHub release has no valid version tag.")
    release_url = release.get("html_url")
    if not _is_github_url(release_url):
        raise ValueError("GitHub returned an unexpected release URL.")
    return {
        "version": version,
        "release_url": release_url,
        "apk_url": (apk or {}).get("browser_download_url"),
        "apk_name": (apk or {}).get("name"),
        "apk_size": (apk or {}).get("size"),
        "published_at": release.get("published_at"),
        "release_name": release.get("name") or tag,
        "prerelease": bool(release.get("prerelease", False)),
    }


def _is_github_url(url: str | None) -> bool:
    try:
        parsed = urlparse(str(url or ""))
        return parsed.scheme == "https" and parsed.hostname == "github.com"
    except Exception:
        return False


def open_release_url(url: str) -> None:
    if not _is_github_url(url):
        raise ValueError("Refusing to open a non-GitHub update URL.")
    try:
        from jnius import autoclass
        PythonActivity = autoclass("org.kivy.android.PythonActivity")
        Intent = autoclass("android.content.Intent")
        Uri = autoclass("android.net.Uri")
        activity = PythonActivity.mActivity
        intent = Intent(Intent.ACTION_VIEW, Uri.parse(url))
        activity.startActivity(intent)
    except Exception:
        # Desktop preview and devices without PyJNIus use the default browser.
        if not webbrowser.open(url):
            raise RuntimeError("No browser was available to open the GitHub release.")


def start_apk_download(url: str, filename: str) -> int:
    """Queue an APK download with Android DownloadManager."""
    if not _is_github_url(url):
        raise ValueError("Refusing to download from a non-GitHub URL.")
    if not urlparse(str(url)).path.lower().endswith(".apk"):
        raise ValueError("The latest release does not contain a downloadable APK asset.")
    filename = str(filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    if not filename.lower().endswith(".apk") or filename in {"", ".apk"}:
        raise ValueError("The update filename must be a valid APK filename.")
    from jnius import autoclass
    PythonActivity = autoclass("org.kivy.android.PythonActivity")
    Context = autoclass("android.content.Context")
    Uri = autoclass("android.net.Uri")
    DownloadManager = autoclass("android.app.DownloadManager")
    Request = autoclass("android.app.DownloadManager$Request")
    Environment = autoclass("android.os.Environment")
    activity = PythonActivity.mActivity
    manager = activity.getSystemService(Context.DOWNLOAD_SERVICE)
    request = Request(Uri.parse(url))
    request.setTitle("Ciao Tracker update")
    request.setDescription("Downloading the latest Ciao Tracker APK")
    request.setMimeType("application/vnd.android.package-archive")
    request.setNotificationVisibility(Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
    request.setDestinationInExternalFilesDir(activity, Environment.DIRECTORY_DOWNLOADS, filename)
    return int(manager.enqueue(request))


def poll_apk_download(download_id: int) -> dict:
    """Return DownloadManager state for an APK queued by start_apk_download."""
    from jnius import autoclass
    PythonActivity = autoclass("org.kivy.android.PythonActivity")
    Context = autoclass("android.content.Context")
    DownloadManager = autoclass("android.app.DownloadManager")
    Query = autoclass("android.app.DownloadManager$Query")
    activity = PythonActivity.mActivity
    manager = activity.getSystemService(Context.DOWNLOAD_SERVICE)
    query = Query()
    query.setFilterById(int(download_id))
    cursor = manager.query(query)
    try:
        if not cursor.moveToFirst():
            return {"status": "missing"}
        status_col = cursor.getColumnIndex(DownloadManager.COLUMN_STATUS)
        reason_col = cursor.getColumnIndex(DownloadManager.COLUMN_REASON)
        status = int(cursor.getInt(status_col))
        if status == DownloadManager.STATUS_SUCCESSFUL:
            return {"status": "complete", "uri": manager.getUriForDownloadedFile(int(download_id))}
        if status == DownloadManager.STATUS_FAILED:
            reason = int(cursor.getInt(reason_col)) if reason_col >= 0 else 0
            return {"status": "failed", "reason": reason}
        return {"status": "pending"}
    finally:
        cursor.close()


def validate_apk_update(uri) -> str:
    """Check package ID, signing certificate and version before calling Android's installer."""
    from jnius import autoclass
    PythonActivity = autoclass("org.kivy.android.PythonActivity")
    Service = autoclass("com.ciaotracker.ble.TrackerForegroundService")
    Uri = autoclass("android.net.Uri")
    activity = PythonActivity.mActivity
    # DownloadManager's Uri must be reparsed if it was saved as a string while
    # Android's settings screen was open and the app process was recreated.
    android_uri = Uri.parse(str(uri))
    return str(Service.validateUpdateApk(activity, android_uri))


def can_request_package_installs() -> bool:
    """Check Android's per-source permission before showing the package installer."""
    from jnius import autoclass
    PythonActivity = autoclass("org.kivy.android.PythonActivity")
    Build = autoclass("android.os.Build")
    activity = PythonActivity.mActivity
    if int(Build.VERSION.SDK_INT) < 26:
        return True
    return bool(activity.getPackageManager().canRequestPackageInstalls())


def open_install_permission_settings() -> None:
    """Open Android's app-specific 'Install unknown apps' settings screen."""
    from jnius import autoclass
    PythonActivity = autoclass("org.kivy.android.PythonActivity")
    Intent = autoclass("android.content.Intent")
    Settings = autoclass("android.provider.Settings")
    Uri = autoclass("android.net.Uri")
    activity = PythonActivity.mActivity
    intent = Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES)
    intent.setData(Uri.parse("package:" + str(activity.getPackageName())))
    intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
    activity.startActivity(intent)


def launch_apk_installer(uri) -> None:
    """Launch Android's package installer with the downloaded content URI."""
    if not can_request_package_installs():
        raise PermissionError(
            "Android has not allowed Ciao Tracker to install apps from this source. "
            "Enable 'Allow from this source' in Android settings and try again."
        )
    from jnius import autoclass
    PythonActivity = autoclass("org.kivy.android.PythonActivity")
    Intent = autoclass("android.content.Intent")
    ClipData = autoclass("android.content.ClipData")
    Uri = autoclass("android.net.Uri")
    activity = PythonActivity.mActivity
    android_uri = Uri.parse(str(uri))
    intent = Intent(Intent.ACTION_INSTALL_PACKAGE)
    intent.setData(android_uri)
    intent.setClipData(ClipData.newRawUri("Ciao Tracker update", android_uri))
    intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_GRANT_READ_URI_PERMISSION)
    activity.startActivity(intent)
