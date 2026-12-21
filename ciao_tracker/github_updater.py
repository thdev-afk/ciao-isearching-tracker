"""Public GitHub Releases update checker for Ciao Tracker.

The app checks a public repository without requiring a GitHub token. Installation
is intentionally user-confirmed by Android's package installer; apps cannot
silently replace themselves through the normal Android install flow.
"""
from __future__ import annotations

import json
import re
import urllib.request
import webbrowser

APP_VERSION = "1.8.3"
GITHUB_REPOSITORY = "thdev-afk/ciao-isearching-tracker"
LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/releases/latest"


def _version_tuple(value: str) -> tuple[int, ...]:
    match = re.search(r"\\d+(?:\\.\\d+)*", str(value or ""))
    if not match:
        return (0,)
    return tuple(int(part) for part in match.group(0).split("."))


def is_newer_version(candidate: str, current: str = APP_VERSION) -> bool:
    left, right = _version_tuple(candidate), _version_tuple(current)
    width = max(len(left), len(right))
    return left + (0,) * (width - len(left)) > right + (0,) * (width - len(right))


def check_latest_release(timeout: float = 10.0) -> dict:
    request = urllib.request.Request(
        LATEST_RELEASE_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "CiaoTracker-Android-Updater",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        release = json.loads(response.read().decode("utf-8"))

    assets = release.get("assets") or []
    apk = next(
        (asset for asset in assets
         if str(asset.get("name", "")).lower().endswith(".apk")),
        None,
    )
    tag = str(release.get("tag_name") or "")
    version = tag.lstrip("vV")
    if not version:
        raise ValueError("The latest GitHub release has no version tag.")
    return {
        "version": version,
        "release_url": release.get("html_url"),
        "apk_url": (apk or {}).get("browser_download_url"),
        "apk_name": (apk or {}).get("name"),
    }


def open_release_url(url: str) -> None:
    if not str(url).startswith("https://github.com/"):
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
