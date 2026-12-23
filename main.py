"""Ciao iSearching Tracker — improved GPS history, BLE monitoring and update checks."""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from functools import partial
import time
import threading
import logging

from ciao_tracker.github_updater import (APP_VERSION, check_latest_release, is_newer_version,
    open_release_url, start_apk_download, poll_apk_download, launch_apk_installer,
    validate_apk_update, can_request_package_installs, open_install_permission_settings)
from ciao_tracker.feature_suggestions import build_feature_suggestion_url

from kivy.app import App
from kivy.clock import Clock
from kivy.metrics import dp, sp
from kivy.core.window import Window
from kivy.graphics import Color, RoundedRectangle
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.gridlayout import GridLayout
from kivy.uix.scrollview import ScrollView
from kivy.uix.label import Label
from kivy.uix.button import Button
from kivy.uix.textinput import TextInput
from kivy.uix.spinner import Spinner
from kivy.uix.popup import Popup
from kivy.uix.widget import Widget

from ciao_tracker.database import TrackerDatabase
from ciao_tracker.autoconnect import eligible_auto_connect_addresses
from ciao_tracker.ble_manager import create_ble_manager
TX_POWER_UUID = "00002a07-0000-1000-8000-00805f9b34fb"
from ciao_tracker.location import (LocationProvider, location_is_usable,
    location_age_seconds, should_record_sighting)
from ciao_tracker.platform_permissions import (ensure_android_permissions, request_android_permissions,
    request_startup_permissions, read_startup_permission_status)
from ciao_tracker.signal_lab import describe_capture, compare_capture_events, short_uuid
from ciao_tracker.button_events import (
    SINGLE_PRESS_UUID, ButtonPressSequencer,
    classify_button_notification, is_battery_notification,
    button_mapping_description,
)
from ciao_tracker.map_navigation import clamp_zoom, fit_map_view

try:
    from kivy_garden.mapview import MapView, MapMarker
    MAPVIEW_AVAILABLE = True
except Exception:
    MapView = MapMarker = None
    MAPVIEW_AVAILABLE = False


if MAPVIEW_AVAILABLE:
    class LabeledMapMarker(MapMarker):
        """Map pin with a persistent tracker-name chip."""
        def __init__(self, *, lat, lon, label_text, label_offset=(0, 0),
                     label_color=None, label_background=None, **kwargs):
            super().__init__(lat=lat, lon=lon, **kwargs)
            self.label_offset = label_offset
            self.name_label = Label(
                text=str(label_text or "Tracker"),
                size_hint=(None, None), size=(dp(136), dp(25)),
                color=label_color or TEXT, bold=True, font_size=sp(9),
                halign="left", valign="middle",
                shorten=True, shorten_from="right",
                text_size=(dp(124), dp(23)), padding=(dp(7), dp(2)),
            )
            with self.name_label.canvas.before:
                Color(*(label_background or PANEL_ALT))
                self._name_bg = RoundedRectangle(
                    pos=self.name_label.pos, size=self.name_label.size,
                    radius=[dp(7)],
                )
            self.name_label.bind(
                pos=self._sync_name_background,
                size=self._sync_name_background,
            )
            self.add_widget(self.name_label)
            self.bind(pos=self._position_name_label, size=self._position_name_label)
            self._position_name_label()

        def _position_name_label(self, *_):
            offset_x, offset_y = self.label_offset
            self.name_label.pos = (
                self.right + dp(3) + offset_x,
                self.y + (self.height - self.name_label.height) / 2 + offset_y,
            )

        def _sync_name_background(self, *_):
            self._name_bg.pos = self.name_label.pos
            self._name_bg.size = self.name_label.size
else:
    LabeledMapMarker = None


# Consistent dark palette. These are intentionally soft rather than high-contrast
# neon colors, making the phone app easier to read for long sessions.
BG = (0.035, 0.047, 0.073, 1)
HEADER = (0.055, 0.071, 0.105, 1)
PANEL = (0.075, 0.095, 0.135, 1)
PANEL_ALT = (0.095, 0.12, 0.17, 1)
PANEL_HOVER = (0.13, 0.17, 0.23, 1)
ACCENT = (0.22, 0.66, 0.91, 1)
ACCENT_DARK = (0.12, 0.34, 0.50, 1)
GREEN = (0.20, 0.69, 0.49, 1)
ORANGE = (0.91, 0.58, 0.22, 1)
RED = (0.86, 0.29, 0.32, 1)
TEXT = (0.92, 0.95, 0.98, 1)
MUTED = (0.60, 0.68, 0.77, 1)
DARK_TEXT = (0.025, 0.045, 0.065, 1)

TABS = ["Trackers", "Camera", "Map", "History", "Settings"]
TUTORIAL_STEPS = [
    ("Welcome to Ciao Tracker",
     "This app is a companion for compatible iSearching Bluetooth tags. It is built around five sections: Trackers, Camera, Map, History and Settings.\n\nUse the bottom navigation to move between them. The Help button in the header opens this guide whenever you need it."),
    ("1. Find and add your tracker",
     "Keep Bluetooth on and the tag nearby. Open Trackers and tap Scan nearby. When your tag appears under Nearby devices, tap Add. Ciao Tracker then connects automatically. Saved, unpaused tags reconnect when they return to range; use Pause on a tracker card to opt out.\n\nAndroid may show its Nearby devices permission the first time. That is the required system permission; Ciao Tracker does not open a second Bluetooth confirmation window."),
    ("2. Battery and low-battery alerts",
     "When the tracker exposes the standard Battery Level characteristic, its percentage appears on the tracker card. You can choose the warning threshold in Settings.\n\nAn alert is raised once when a tracker falls to or below that threshold. It rearms after the battery climbs at least five percentage points above the threshold, preventing repeated popups around the limit."),
    ("3. Map and location history",
     "The tracker does not contain GPS. A sighting records the phone's location at the time the phone detects the Bluetooth tracker. The Map and History sections show those phone-based sightings.\n\n"),
    ("4. Camera remote and tracker button",
     "Your tracker sends an FFE1 notification when its button is pressed. One press takes a picture when Camera is open and Wireless Shutter is enabled. Two FFE1 notifications within 450 milliseconds are recognized as a double press and start Find My Phone.\n\n2A19 is the standard battery-level characteristic, not a button event. The app listens for notifications and does not send vendor-specific writes."),
    ("5. Troubleshooting and safety",
     "If a tracker does not appear, check that Bluetooth is on, the tracker battery is good, and it is not already connected to another phone. Try a fresh scan and move the tracker closer.\n\nIf it connects but battery is unavailable, that tracker may not expose Battery Level. Use Settings to inspect raw notification and readable-characteristic logs. Only standard Bluetooth Immediate Alert is used for the Ring tracker action."),
]


def ui_label(text, *, size=sp(13), color=TEXT, height=dp(28), bold=False,
             halign="left", valign="middle", **kwargs):
    """Create a consistently styled label while allowing normal Kivy sizing options."""
    widget = Label(
        text=str(text), color=color, font_size=size, bold=bold,
        halign=halign, valign=valign, size_hint_y=None, height=height,
        shorten=False, **kwargs,
    )
    widget.bind(size=lambda instance, value: setattr(instance, "text_size", (max(0, value[0]), value[1])))
    return widget


class RoundedButton(Button):
    """A predictable button with our own drawing instead of platform theme skins."""
    def __init__(self, text, callback=None, *, tone="primary", height=dp(42),
                 font_size=sp(12), **kwargs):
        self.tone = tone
        self._tone_colors = {
            "primary": ACCENT,
            "success": GREEN,
            "warning": ORANGE,
            "danger": RED,
            "secondary": PANEL_ALT,
            "quiet": PANEL,
        }
        self._base = self._tone_colors.get(tone, ACCENT)
        super().__init__(
            text=text, size_hint_y=None, height=height,
            background_normal="", background_down="", background_color=(0, 0, 0, 0),
            color=DARK_TEXT if tone in {"primary", "success", "warning", "danger"} else TEXT,
            bold=True, font_size=font_size, halign="center", valign="middle",
            padding=(dp(8), dp(7)), **kwargs,
        )
        self.bind(size=self._redraw, pos=self._redraw, state=self._redraw,
                  disabled=self._redraw)
        with self.canvas.before:
            self._bg_color = Color(*self._base)
            self._bg_rect = RoundedRectangle(pos=self.pos, size=self.size, radius=[dp(10)])
        if callback is not None:
            self.bind(on_release=callback)
        self._redraw()

    def _redraw(self, *_):
        if not hasattr(self, "_bg_rect"):
            return
        if self.disabled:
            color = (0.17, 0.20, 0.25, 1)
        elif self.state == "down":
            color = tuple(max(0, component * 0.78) for component in self._base[:3]) + (1,)
        else:
            color = self._base
        self._bg_color.rgba = color
        self._bg_rect.pos = self.pos
        self._bg_rect.size = self.size
        self.text_size = (max(dp(10), self.width - dp(12)), self.height - dp(4))
        self.color = MUTED if self.disabled else (
            DARK_TEXT if self.tone in {"primary", "success", "warning", "danger"} else TEXT
        )


class Panel(BoxLayout):
    def __init__(self, *, fill=PANEL, radius=dp(14), padding=dp(13), spacing=dp(8), **kwargs):
        super().__init__(padding=padding, spacing=spacing, **kwargs)
        with self.canvas.before:
            self._fill_color = Color(*fill)
            self._shape = RoundedRectangle(pos=self.pos, size=self.size, radius=[radius])
        self.bind(pos=self._sync_shape, size=self._sync_shape)

    def _sync_shape(self, *_):
        self._shape.pos = self.pos
        self._shape.size = self.size


class BatteryMeter(Widget):
    """Small battery bar used in the tracker cards."""
    def __init__(self, value=None, **kwargs):
        super().__init__(size_hint_y=None, height=dp(8), **kwargs)
        self.value = value
        with self.canvas:
            self.track_color = Color(*PANEL_ALT)
            self.track = RoundedRectangle(pos=self.pos, size=self.size, radius=[dp(4)])
            self.fill_color = Color(*GREEN)
            self.fill = RoundedRectangle(pos=self.pos, size=(0, self.height), radius=[dp(4)])
        self.bind(pos=self._draw, size=self._draw)
        self._draw()

    def set_value(self, value):
        self.value = value
        self._draw()

    def _draw(self, *_):
        self.track.pos = self.pos
        self.track.size = self.size
        pct = max(0, min(100, int(self.value))) if self.value is not None else 0
        self.fill.size = (self.width * pct / 100.0, self.height)
        self.fill.pos = self.pos
        self.fill_color.rgba = RED if pct <= 10 else ORANGE if pct <= 20 else GREEN


class CiaoTrackerApp(App):
    title = "Ciao Tracker"

    def build(self):
        Window.clearcolor = BG
        self.is_android = bool(os.environ.get("ANDROID_ARGUMENT"))
        self.is_mobile = self.is_android or Window.width < dp(560)
        try:
            if self.is_android:
                # Use the complete phone display. Kivy handles the keyboard resize
                # separately so the bottom navigation stays reachable while typing.
                Window.fullscreen = True
                Window.softinput_mode = "adjust_resize"
        except Exception:
            pass
        # Android runtime permissions are requested together after the UI is ready.

        self.data_dir = Path(self.user_data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db = TrackerDatabase(self.data_dir / "ciao_tracker.db")
        self._pending_update_installer_uri = self.db.setting("pending_update_install_uri", "") or None
        self._install_permission_popup = None
        # A saved connection flag cannot prove that a radio link survived app exit.
        # Clear stale flags at launch; live GATT callbacks set them again.
        self.db.reset_connection_state()
        self.ble = create_ble_manager(self._ble_event_from_thread)
        if self.is_android and hasattr(self.ble, "set_tracker_name"):
            for saved_tracker in self.db.trackers():
                self.ble.set_tracker_name(saved_tracker["address"], saved_tracker["name"])
        try:
            self.ble.set_find_phone_enabled(self.db.setting("find_phone_alerts", "on").lower() == "on")
            self.ble.set_battery_alerts(int(self.db.setting("low_battery_threshold", "20")),
                                        self.db.setting("low_battery_alerts", "on").lower() == "on")
            self._apply_service_settings(refresh_running=False)
        except Exception:
            logging.exception("Could not initialize Android service preferences")
        self.gps = LocationProvider(
            self._gps_update_from_thread,
            self._gps_status_from_thread,
            max_accuracy_m=float(self.db.setting("location_max_accuracy_m", "200")),
        )

        self.current_tab = "Trackers"
        self.scan_results: dict[str, dict] = {}
        self.selected_addresses: set[str] = set()
        self._ringing_addresses: set[str] = set()
        self._connecting_addresses: set[str] = set()
        # A manual Disconnect suppresses automatic reconnect until the user
        # presses Connect/Resume or restarts the app. PAUSE is the persistent opt-out.
        self._auto_connect_suspended: set[str] = set()
        self._connection_notice = ""
        self._scan_active = False
        self._scan_permission_pending = False
        self._scan_ui_refresh_pending = False
        self._startup_permissions_complete = not self.is_android
        self._startup_permissions_pending = False
        self._startup_permission_state = {
            "bluetooth_ready": not self.is_android,
            "location_ready": not self.is_android,
            "camera_ready": not self.is_android,
            "notifications_ready": not self.is_android,
            "denied": [],
        }
        self._button_sequencer = ButtonPressSequencer(window_ms=450)
        self._button_sequence_event = None
        self._camera_permission_pending = False
        self._camera_permission_ready = not self.is_android
        self.last_location = self._load_last_location()
        self.gps_status = "GPS not started"
        self.camera_widget = None
        self.map_widget = None
        self._map_markers_by_address: dict[str, object] = {}
        self._map_marker_offsets: dict[str, tuple[float, float]] = {}
        self._map_locations_by_address: dict[str, dict] = {}
        self._phone_map_marker = None
        self._map_focus_mode = "phone"
        self._map_min_zoom = 0
        self._map_max_zoom = 19
        self._last_sighting_time: dict[str, float] = {}
        self._status = "Ready"
        self._update_check_running = False
        self._latest_release_url = None
        self._latest_release_version = None
        self._latest_apk_url = None
        self._latest_apk_name = None
        self._latest_release_page_url = None
        self._update_status_text = (
            f"Installed version {APP_VERSION}. Automatic update checks are "
            f"{'ON' if self._auto_update_enabled() else 'OFF'}."
        )
        self.map_location_label = None
        self.gps_autostart_toggle = None
        self.auto_update_toggle = None
        self.startup_service_toggle = None
        self.background_keep_toggle = None
        self.connection_alerts_toggle = None
        self.reconnect_mode_toggle = None
        self.battery_poll_toggle = None
        self._camera_index = 0
        self._camera_capture_path = self.data_dir / "photos"
        self._camera_capture_path.mkdir(parents=True, exist_ok=True)
        self._active_popup = None
        self._tutorial_popup = None
        self._tutorial_index = 0
        self._refresh_event = None
        self._active_signal_capture_id = None
        self._active_signal_capture_address = None
        self._active_signal_capture_started = 0.0
        self._signal_capture_timeout = None
        self.signal_capture_status = None
        self.signal_target_spinner = None
        self._signal_target_map = {}
        self._last_button_event_at = {}
        self._find_phone_alarm_active = False
        self._find_phone_alarm_event = None
        self._find_phone_alarm_popup = None
        self._find_phone_sound = None
        self.remote_shutter_toggle = None
        self.find_phone_toggle = None

        root = BoxLayout(orientation="vertical",
                         spacing=dp(5 if self.is_mobile else 8),
                         padding=(dp(5) if self.is_mobile else dp(10),
                                  dp(4) if self.is_mobile else dp(8)))
        self.header = BoxLayout(orientation="horizontal", size_hint_y=None,
                                height=dp(60 if self.is_mobile else 68),
                                padding=(dp(12), dp(6)), spacing=dp(8))
        with self.header.canvas.before:
            Color(*HEADER)
            self._header_shape = RoundedRectangle(pos=self.header.pos, size=self.header.size, radius=[dp(14)])
        self.header.bind(pos=self._sync_header, size=self._sync_header)

        brand = BoxLayout(orientation="vertical", spacing=dp(1))
        brand.add_widget(ui_label("CIAO  /  iSEARCHING", size=sp(14 if self.is_mobile else 16), bold=True, height=dp(25)))
        self.header_status = ui_label("Ready  •  waiting for trackers", size=sp(9 if self.is_mobile else 10), color=MUTED, height=dp(19))
        brand.add_widget(self.header_status)
        self.header.add_widget(brand)
        self.header.add_widget(RoundedButton("HELP", self.show_tutorial, tone="secondary", size_hint_x=None, width=dp(76), height=dp(40), font_size=sp(11)))
        root.add_widget(self.header)

        self.content = BoxLayout(orientation="vertical", padding=(dp(1), dp(1)), size_hint_y=1)
        root.add_widget(self.content)

        self.nav = GridLayout(cols=5, size_hint_y=None,
                              height=dp(70 if self.is_mobile else 61),
                              spacing=dp(4 if self.is_mobile else 5), padding=(dp(1), dp(1)))
        self.nav_buttons = {}
        nav_labels = {"Trackers": "TAGS", "Camera": "CAMERA", "Map": "MAP",
                      "History": "HISTORY", "Settings": "MORE"}
        for tab in TABS:
            label = nav_labels[tab] if self.is_mobile else tab.upper()
            btn = RoundedButton(label, partial(self.show_tab, tab),
                                tone="primary" if tab == self.current_tab else "quiet",
                                height=dp(62 if self.is_mobile else 52),
                                font_size=sp(9 if self.is_mobile else 10))
            self.nav_buttons[tab] = btn
            self.nav.add_widget(btn)
        root.add_widget(self.nav)

        self.show_tab("Trackers")
        Clock.schedule_interval(self._refresh_header, 2.0)
        self._button_sequence_event = Clock.schedule_interval(self._flush_button_sequences, 0.05)
        # Ask for every feature runtime permission together on the first
        # Android launch. The callback starts automatic connections/GPS only
        # after Android has finished displaying its system permission sheets.
        if self.is_android:
            Clock.schedule_once(self._request_startup_permissions, 0.8)
        else:
            self._finish_startup_permissions(self._startup_permission_state)
        # Public-release checks are network-only and run on a worker thread.
        # The default is once per day; a Settings switch can disable them.
        Clock.schedule_once(self._startup_auto_update_check, 4.0)
        if self.is_android:
            Clock.schedule_once(lambda _dt: self._consume_update_install_request(), 1.5)
        self._auto_update_interval_event = Clock.schedule_interval(
            self._periodic_auto_update_check, 3600.0
        )
        return root

    def _request_startup_permissions(self, _dt=0):
        """Ask Android for all permissions needed by app features on first launch."""
        if not self.is_android or self._startup_permissions_pending:
            return
        # Always re-check and request only permissions that are currently missing.
        # The persisted flag from older builds could hide a Bluetooth request.
        self._startup_permissions_pending = True
        self._set_status("Requesting app permissions…")

        def completed(state):
            # Always return to the Kivy UI thread before changing application state.
            Clock.schedule_once(
                lambda _clock_dt: self._finish_startup_permissions(state), 0
            )

        try:
            request_startup_permissions(completed)
        except Exception as exc:
            self._startup_permissions_pending = False
            self._set_status("Could not request startup permissions")
            self._connection_notice = f"Android permission request failed: {exc}"
            self._finish_startup_permissions(read_startup_permission_status())

    def _finish_startup_permissions(self, state):
        self._startup_permissions_pending = False
        self._startup_permissions_complete = True
        self._startup_permission_state = dict(state or {})
        if self.is_android:
            self.db.set_setting("startup_permissions_requested", "yes")
            self._camera_permission_ready = bool(
                self._startup_permission_state.get("camera_ready", False)
            )

        denied_features = []
        if not self._startup_permission_state.get("bluetooth_ready", not self.is_android):
            denied_features.append("Nearby Devices / Bluetooth")
        if not self._startup_permission_state.get("location_ready", not self.is_android):
            denied_features.append("Location")
        if not self._startup_permission_state.get("camera_ready", not self.is_android):
            denied_features.append("Camera")
        if not self._startup_permission_state.get("notifications_ready", not self.is_android):
            denied_features.append("Notifications")

        if denied_features:
            self._connection_notice = (
                "Some permissions were not granted: " + ", ".join(denied_features)
                + ". Those features may ask again when you open them."
            )
            self._set_status("Some app permissions were declined")
            if self.current_tab == "Trackers":
                Clock.schedule_once(lambda _dt: self.show_tab("Trackers"), 0)
        else:
            self._connection_notice = "App permissions checked. You can change them any time in Android Settings."
            self._set_status("App permissions ready")

        # Attach the native Bluetooth service only after Nearby Devices permission.
        if self.is_android and self._startup_permission_state.get("bluetooth_ready", False):
            try:
                self.ble.attach()
            except Exception as exc:
                self._connection_notice = f"Bluetooth service could not start: {exc}"
                self._set_status("Bluetooth service unavailable")
        Clock.schedule_once(self._start_saved_auto_connect, 0.25)
        if self.db.setting("gps_auto_start", "off").lower() == "on":
            if self._startup_permission_state.get("location_ready", not self.is_android):
                Clock.schedule_once(self._auto_start_saved_gps, 0.5)
            else:
                self.gps_status = "Location permission was declined. Tap START GPS to review access."
        if self.db.setting("tutorial_completed", "no") != "yes":
            Clock.schedule_once(lambda _dt: self.show_tutorial(first_run=True), 0.8)

    def _sync_header(self, *_):
        self._header_shape.pos = self.header.pos
        self._header_shape.size = self.header.size

    def _refresh_header(self, _dt):
        try:
            trackers = self.db.trackers()
            connected = sum(1 for tracker in trackers if tracker["connected"])
            low = sum(1 for tracker in trackers if tracker["battery"] is not None and
                      tracker["battery"] <= int(self.db.setting("low_battery_threshold", "20")))
            status = self._status
            suffix = f"{connected} connected  •  {len(trackers)} saved"
            if low:
                suffix += f"  •  {low} low battery"
            self.header_status.text = f"{status}  •  {suffix}"
        except Exception:
            pass

    def _set_status(self, value):
        self._status = str(value)
        self._refresh_header(0)

    def show_tab(self, tab, *_):
        if tab == "Camera" and self.is_android and not self._camera_permission_ready:
            self.current_tab = "Camera"
            self.content.clear_widgets()
            waiting = Panel(orientation="vertical", padding=dp(16), spacing=dp(10),
                            size_hint_y=None, height=dp(190))
            waiting.add_widget(ui_label("CAMERA PERMISSION", size=sp(15), bold=True, height=dp(30)))
            waiting.add_widget(ui_label("Allow camera access to use the live preview and tracker shutter. This permission is only requested when you open Camera.", size=sp(11), color=MUTED, height=dp(65)))
            waiting.add_widget(RoundedButton("REQUEST CAMERA ACCESS", self._request_camera_permission,
                                             tone="primary", height=dp(46)))
            self.content.add_widget(waiting)
            for name, btn in self.nav_buttons.items():
                btn._base = btn._tone_colors["primary" if name == tab else "quiet"]
                btn.tone = "primary" if name == tab else "quiet"
                btn._redraw()
            if not self._camera_permission_pending:
                self._request_camera_permission()
            return
        if self.current_tab == "Camera" and self.camera_widget is not None:
            try:
                self.camera_widget.play = False
            except Exception:
                pass
        self.current_tab = tab
        self.content.clear_widgets()
        self.map_widget = None
        self._phone_map_marker = None
        self._map_locations_by_address = {}
        self.camera_widget = None
        for name, btn in self.nav_buttons.items():
            btn._base = btn._tone_colors["primary" if name == tab else "quiet"]
            btn.tone = "primary" if name == tab else "quiet"
            btn._redraw()
        builders = {
            "Trackers": self._build_trackers,
            "Camera": self._build_camera,
            "Map": self._build_map,
            "History": self._build_history,
            "Settings": self._build_settings,
        }
        try:
            builders[tab]()
        except Exception as exc:
            logging.exception("Could not build %s page", tab)
            self.content.clear_widgets()
            error_panel = Panel(orientation="vertical", size_hint_y=None,
                                height=dp(190), fill=PANEL_ALT, padding=dp(14))
            error_panel.add_widget(ui_label(f"{tab.upper()} PAGE ERROR",
                                            size=sp(15), color=RED, bold=True, height=dp(30)))
            error_panel.add_widget(ui_label(
                "The page hit an error, but Ciao Tracker is still running. "
                "Return to Trackers or Settings and try again.",
                size=sp(10), color=MUTED, height=dp(48)))
            error_panel.add_widget(ui_label(str(exc)[:240], size=sp(9),
                                            color=TEXT, height=dp(54)))
            error_panel.add_widget(RoundedButton(
                "RETURN TO TRACKERS", partial(self.show_tab, "Trackers"),
                tone="primary", height=dp(42)))
            self.content.add_widget(error_panel)
            self._set_status(f"{tab} page failed safely")
        self._refresh_header(0)

    def _page(self, title, subtitle):
        scroll = ScrollView(do_scroll_x=False, bar_width=dp(5), scroll_type=["bars", "content"])
        layout = GridLayout(cols=1, spacing=dp(11), size_hint_y=None,
                            padding=(dp(4), dp(6), dp(4), dp(18)))
        layout.bind(minimum_height=layout.setter("height"))
        intro = BoxLayout(orientation="vertical", size_hint_y=None, height=dp(72 if self.is_mobile else 67), spacing=dp(3))
        intro.add_widget(ui_label(title, size=sp(20), bold=True, height=dp(31)))
        intro.add_widget(ui_label(subtitle, size=sp(11), color=MUTED, height=dp(33)))
        layout.add_widget(intro)
        scroll.add_widget(layout)
        self.content.add_widget(scroll)
        return layout

    def _section(self, parent, title, subtitle=None):
        block = BoxLayout(orientation="vertical", size_hint_y=None,
                          height=dp(51 if subtitle else 34), spacing=dp(2))
        block.add_widget(ui_label(title, size=sp(15), bold=True, height=dp(27)))
        if subtitle:
            block.add_widget(ui_label(subtitle, size=sp(10), color=MUTED, height=dp(19)))
        parent.add_widget(block)

    def _tracker_summary(self, tracker):
        connected = "CONNECTED" if tracker["connected"] else "OFFLINE"
        paused = "  /  PAUSED" if tracker["paused"] else ""
        return f"{connected}{paused}  •  {tracker['group_name']}"

    def _low_battery_trackers(self):
        threshold = int(self.db.setting("low_battery_threshold", "20"))
        return [t for t in self.db.trackers() if t["battery"] is not None and t["battery"] <= threshold]

    def _request_camera_permission(self, *_):
        if not self.is_android:
            self._camera_permission_ready = True
            self.show_tab("Camera")
            return
        if self._camera_permission_pending:
            return
        self._camera_permission_pending = True
        def finished(granted):
            self._camera_permission_pending = False
            self._camera_permission_ready = bool(granted)
            if granted:
                Clock.schedule_once(lambda _dt: self.show_tab("Camera"), 0)
            else:
                self._set_status("Camera permission was not granted")
        ensure_android_permissions("camera", finished)

    def _start_scan(self, *_):
        """Start or stop a nearby scan without letting permission/JNI errors escape."""
        if self._scan_active:
            try:
                self.ble.stop_scan()
            except Exception as exc:
                self._connection_notice = f"Could not stop scan: {exc}"
            self._scan_active = False
            self._connection_notice = "Scan stopped."
            self._set_status("Bluetooth scan stopped")
            self.show_tab("Trackers")
            return
        if self._scan_permission_pending:
            return

        self.scan_results.clear()
        self._connection_notice = "Searching nearby. Keep the tracker awake and close to your phone."

        def begin(granted=True):
            self._scan_permission_pending = False
            if not granted:
                self._scan_active = False
                self._connection_notice = (
                    "Nearby Devices permission is required. Allow it in Android app permissions, "
                    "then tap Nearby Scan again."
                )
                self._set_status("Nearby Devices permission not granted")
                self.show_tab("Trackers")
                return
            try:
                if self.is_android and hasattr(self.ble, "attach"):
                    self.ble.attach()
                self.ble.start_scan(12)
                self._scan_active = True
                self._set_status("Scanning for nearby trackers…")
            except Exception as exc:
                self._scan_active = False
                self._connection_notice = f"Bluetooth scan could not start: {exc}"
                self._set_status("Nearby scan failed safely")
            try:
                self.show_tab("Trackers")
            except Exception:
                logging.exception("Could not refresh tracker screen after starting scan")

        if self.is_android:
            self._scan_permission_pending = True

            def permission_result(granted):
                # Android permission callbacks are not guaranteed to originate
                # from Kivy's UI thread. Always resume the scan on the Clock.
                Clock.schedule_once(lambda _dt: begin(bool(granted)), 0)

            try:
                ensure_android_permissions("bluetooth", permission_result)
            except Exception as exc:
                self._scan_permission_pending = False
                self._scan_active = False
                self._connection_notice = f"Could not request Nearby Devices permission: {exc}"
                self._set_status("Nearby Devices permission request failed")
                self.show_tab("Trackers")
        else:
            begin(True)

    def _eligible_auto_connect_addresses(self):
        return eligible_auto_connect_addresses(
            self.db.trackers(), self._auto_connect_suspended
        )

    def _sync_auto_connect_targets(self):
        """Android stores connection intent in the native foreground service."""
        setter = getattr(self.ble, "set_auto_connect_targets", None)
        if callable(setter):
            setter(self._eligible_auto_connect_addresses())

    def _maybe_auto_connect(self, address, *, reason="nearby"):
        tracker = self.db.get_tracker(address)
        if not tracker or tracker.get("paused"):
            return False
        if str(address).casefold() in {item.casefold() for item in self._auto_connect_suspended}:
            return False
        address_key = str(address).strip().casefold()
        if tracker.get("connected") or address_key in self._connecting_addresses:
            return False
        self._connecting_addresses.add(address_key)
        name = tracker.get("name") or "saved tracker"
        if self.is_android and hasattr(self.ble, "set_tracker_name"):
            self.ble.set_tracker_name(address, name)
        self._connection_notice = f"Found {name}. Connecting automatically…"
        self._set_status(f"Auto-connecting to {name}…")
        try:
            self.ble.connect(address)
        except Exception as exc:
            self._connecting_addresses.discard(str(address).strip().casefold())
            self._connection_notice = f"Automatic connection failed: {exc}"
            self._set_status("Auto-connect failed")
            return False
        if self.current_tab == "Trackers":
            self.show_tab("Trackers")
        return True

    def _start_saved_auto_connect(self, _dt=0):
        """Start auto-reconnect for every saved, unpaused tracker."""
        targets = self._eligible_auto_connect_addresses()
        if not targets:
            return
        if not self.is_android:
            self._sync_auto_connect_targets()
            self._set_status(f"Auto-connect monitoring {len(targets)} saved tracker(s)")
            return

        if not self._startup_permissions_complete:
            Clock.schedule_once(self._start_saved_auto_connect, 0.5)
            return
        if not self._startup_permission_state.get("bluetooth_ready", False):
            self._connection_notice = (
                "Allow Nearby Devices / Bluetooth access to automatically reconnect saved trackers. "
                "You can grant it in Android Settings or by starting a scan."
            )
            self._set_status("Auto-connect is waiting for Bluetooth permission")
            if self.current_tab == "Trackers":
                self.show_tab("Trackers")
            return
        for address in self._eligible_auto_connect_addresses():
            self._maybe_auto_connect(address, reason="app start")

    def _build_trackers(self):
        """Full-width phone connection hub with inline scan and connection states."""
        layout = self._page("My trackers", "Connect your tags and keep them monitored.")
        trackers = self.db.trackers()
        connected_count = sum(1 for item in trackers if item["connected"])
        low_trackers = self._low_battery_trackers()
        now = time.monotonic()
        nearby = [
            (address, item) for address, item in self.scan_results.items()
            if not self.db.get_tracker(address)
            and now - item.get("_seen_monotonic", now) <= 25.0
        ]
        nearby.sort(key=lambda pair: pair[1].get("rssi") if pair[1].get("rssi") is not None else -999,
                    reverse=True)

        # Connection center: one obvious action; scan state is shown in the page,
        # not in a separate Bluetooth popup.
        center = Panel(orientation="vertical", size_hint_y=None,
                       height=dp(139 if self.is_mobile else 132), fill=PANEL,
                       padding=dp(12), spacing=dp(6))
        top = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(25), spacing=dp(5))
        top.add_widget(ui_label("CONNECTION CENTER", size=sp(12), bold=True, height=dp(24)))
        state_text = "SCANNING" if self._scan_active else "BACKGROUND ACTIVE" if self.is_android and connected_count else "MONITORING" if connected_count else "READY TO CONNECT"
        state_color = ORANGE if self._scan_active else GREEN if connected_count else MUTED
        top.add_widget(ui_label("● " + state_text, size=sp(8), color=state_color,
                                height=dp(24), halign="right"))
        center.add_widget(top)
        if self.is_android:
            helper = "Saved tags auto-connect and retry in the background when back in range. PAUSE to opt out."
        else:
            helper = "Saved tags auto-connect when found nearby while this app is open. PAUSE to opt out."
        center.add_widget(ui_label(helper, size=sp(10), color=MUTED,
                                   height=dp(37 if self.is_mobile else 34)))
        controls = GridLayout(cols=2, size_hint_y=None, height=dp(47), spacing=dp(8))
        scan_text = "STOP SCANNING" if self._scan_active else "SCAN NEARBY"
        controls.add_widget(RoundedButton(
            scan_text, self._start_scan, tone="warning" if self._scan_active else "primary",
            height=dp(45), font_size=sp(10)))
        controls.add_widget(RoundedButton(
            "HOW TO CONNECT", self.show_tutorial, tone="secondary",
            height=dp(45), font_size=sp(9)))
        center.add_widget(controls)
        layout.add_widget(center)

        # A slim inline message replaces the old repeated Bluetooth popup pattern.
        if self._connection_notice:
            notice_color = ORANGE if any(word in self._connection_notice.lower()
                                         for word in ("permission", "could not", "failed", "error")) else ACCENT
            notice = Panel(orientation="horizontal", size_hint_y=None,
                           height=dp(54 if self.is_mobile else 43), fill=PANEL_ALT, padding=(dp(10), dp(6)), spacing=dp(6))
            notice.add_widget(ui_label("•", size=sp(15), color=notice_color, height=dp(28),
                                       size_hint_x=None, width=dp(16)))
            notice.add_widget(ui_label(self._connection_notice, size=sp(9), color=TEXT, height=dp(30)))
            layout.add_widget(notice)

        stats = GridLayout(cols=3, size_hint_y=None, height=dp(66), spacing=dp(6))
        stat_rows = [
            ("SAVED", len(trackers), ACCENT),
            ("CONNECTED", connected_count, GREEN),
            ("LOW BATTERY", len(low_trackers), RED if low_trackers else MUTED),
        ]
        for label_text, value, color in stat_rows:
            tile = Panel(orientation="vertical", fill=PANEL_ALT, padding=dp(5), spacing=dp(0))
            tile.add_widget(ui_label(str(value), size=sp(18), color=color, bold=True,
                                     height=dp(28), halign="center"))
            tile.add_widget(ui_label(label_text, size=sp(8), color=MUTED,
                                     height=dp(17), halign="center"))
            stats.add_widget(tile)
        layout.add_widget(stats)

        if low_trackers:
            low_names = ", ".join(f"{item['name']} {item['battery']}%" for item in low_trackers)
            low_panel = Panel(orientation="vertical", size_hint_y=None, height=dp(53),
                              fill=(0.25, 0.13, 0.13, 1), padding=dp(8), spacing=dp(0))
            low_panel.add_widget(ui_label("LOW BATTERY WARNING", size=sp(9), bold=True,
                                           color=(1, 0.70, 0.53, 1), height=dp(17)))
            low_panel.add_widget(ui_label(low_names, size=sp(9), color=TEXT, height=dp(22)))
            layout.add_widget(low_panel)

        self._section(layout, "Nearby devices", "New Bluetooth tags appear here while scanning.")
        if nearby:
            for address, device in nearby:
                item = Panel(orientation="horizontal", size_hint_y=None,
                             height=dp(70), fill=PANEL, padding=dp(9), spacing=dp(8))
                details = BoxLayout(orientation="vertical", spacing=dp(1))
                details.add_widget(ui_label(device.get("name") or "Unnamed tracker",
                                            size=sp(11), bold=True, height=dp(23)))
                rssi = device.get("rssi")
                signal = f"Signal {rssi} dBm" if rssi is not None else "Signal not reported"
                details.add_widget(ui_label(f"{address}  ·  {signal}", size=sp(8),
                                            color=MUTED, height=dp(19)))
                item.add_widget(details)
                item.add_widget(RoundedButton(
                    "ADD", partial(self._add_scanned, address), tone="success",
                    size_hint_x=None, width=dp(78), height=dp(42), font_size=sp(9)))
                layout.add_widget(item)
        elif self._scan_active:
            scanning = Panel(orientation="vertical", size_hint_y=None, height=dp(66),
                             fill=PANEL_ALT, padding=dp(10), spacing=dp(2))
            scanning.add_widget(ui_label("SEARCHING FOR TRACKERS…", size=sp(10),
                                          color=ACCENT, bold=True, height=dp(22)))
            scanning.add_widget(ui_label("Keep the tag close and press its button if it is asleep.",
                                          size=sp(9), color=MUTED, height=dp(22)))
            layout.add_widget(scanning)
        else:
            layout.add_widget(ui_label(
                "Nothing new found. Tap SCAN NEARBY to search again.",
                size=sp(9), color=MUTED, height=dp(27)))

        self._section(layout, "Saved trackers", "Battery, signal and connection controls.")
        if not trackers:
            empty = Panel(orientation="vertical", fill=PANEL_ALT,
                          size_hint_y=None, height=dp(92), padding=dp(12), spacing=dp(3))
            empty.add_widget(ui_label("No trackers added yet", size=sp(14), bold=True,
                                      height=dp(26), halign="center"))
            empty.add_widget(ui_label("Scan nearby, then tap ADD on your tag.", size=sp(9),
                                      color=MUTED, height=dp(25), halign="center"))
            layout.add_widget(empty)
        else:
            for tracker in trackers:
                address = tracker["address"]
                battery = tracker["battery"]
                threshold = int(self.db.setting("low_battery_threshold", "20"))
                is_low = battery is not None and battery <= threshold
                connecting = str(address).strip().casefold() in self._connecting_addresses
                is_connected = bool(tracker["connected"])
                is_paused = bool(tracker["paused"])
                state_label = "CONNECTED" if is_connected else "CONNECTING" if connecting else "PAUSED" if is_paused else "AUTO-READY"
                state_color = GREEN if is_connected else ORANGE if connecting or is_low else ACCENT if not is_paused else MUTED

                card = Panel(orientation="vertical", size_hint_y=None,
                             height=dp(188 if self.is_mobile else 180), fill=PANEL,
                             padding=dp(10), spacing=dp(4))
                heading = BoxLayout(orientation="horizontal", size_hint_y=None,
                                    height=dp(25), spacing=dp(5))
                heading.add_widget(ui_label(tracker["name"], size=sp(12), bold=True, height=dp(24)))
                heading.add_widget(ui_label("● " + state_label, size=sp(8), bold=True,
                                             color=state_color, height=dp(24), halign="right"))
                card.add_widget(heading)
                card.add_widget(ui_label(f"{tracker['group_name']}  ·  {address}",
                                         size=sp(8), color=MUTED, height=dp(16)))
                metrics = GridLayout(cols=2, size_hint_y=None, height=dp(23), spacing=dp(4))
                battery_text = "Battery unavailable" if battery is None else f"Battery  {battery}%"
                battery_color = MUTED if battery is None else RED if battery <= 10 else ORANGE if is_low else GREEN
                metrics.add_widget(ui_label(battery_text, size=sp(9), color=battery_color,
                                            bold=is_low, height=dp(22)))
                rssi = tracker["rssi"]
                if rssi is None:
                    signal_text = "Signal —"
                else:
                    quality = "Strong" if rssi >= -60 else "Good" if rssi >= -75 else "Weak"
                    signal_text = f"{quality}  {rssi} dBm"
                metrics.add_widget(ui_label(signal_text, size=sp(9), color=MUTED,
                                            height=dp(22), halign="right"))
                card.add_widget(metrics)
                card.add_widget(BatteryMeter(value=battery))

                primary = GridLayout(cols=2, size_hint_y=None, height=dp(40), spacing=dp(7))
                primary.add_widget(RoundedButton(
                    "DISCONNECT" if is_connected else "CONNECTING…" if connecting else "CONNECT",
                    partial(self._toggle_connect, tracker),
                    tone="warning" if is_connected else "success", height=dp(39),
                    font_size=sp(9), disabled=connecting or (is_paused and not is_connected)))
                is_ringing = address in self._ringing_addresses
                primary.add_widget(RoundedButton(
                    "STOP RING" if is_ringing else "RING TAG",
                    partial(self._ring_tracker, tracker),
                    tone="danger" if is_ringing else "primary",
                    height=dp(39), font_size=sp(9), disabled=not is_connected))
                card.add_widget(primary)

                secondary = GridLayout(cols=3, size_hint_y=None, height=dp(31), spacing=dp(5))
                secondary.add_widget(RoundedButton("EDIT", partial(self._rename_tracker, tracker),
                                                    tone="quiet", height=dp(30), font_size=sp(8)))
                secondary.add_widget(RoundedButton(
                    "RESUME" if is_paused else "PAUSE", partial(self._toggle_pause, tracker),
                    tone="secondary", height=dp(30), font_size=sp(8)))
                secondary.add_widget(RoundedButton("REMOVE", partial(self._remove_tracker, tracker),
                                                    tone="quiet", height=dp(30), font_size=sp(8)))
                card.add_widget(secondary)
                layout.add_widget(card)

        if trackers and self.selected_addresses:
            bulk = Panel(orientation="vertical", size_hint_y=None, height=dp(82),
                         fill=PANEL_ALT, padding=dp(8), spacing=dp(4))
            bulk.add_widget(ui_label(f"{len(self.selected_addresses)} selected", size=sp(9),
                                     color=MUTED, height=dp(17)))
            row = GridLayout(cols=2, size_hint_y=None, height=dp(40), spacing=dp(6))
            row.add_widget(RoundedButton("CONNECT SELECTED", self._bulk_connect,
                                         tone="success", height=dp(39), font_size=sp(8)))
            row.add_widget(RoundedButton("DISCONNECT SELECTED", self._bulk_disconnect,
                                         tone="secondary", height=dp(39), font_size=sp(8)))
            bulk.add_widget(row)
            layout.add_widget(bulk)

    def _add_scanned(self, address, *_):
        device = self.scan_results.get(address, {})
        name = device.get("name") or "Ciao tracker"
        self.db.add_tracker(address, name)
        self._auto_connect_suspended.discard(address)
        self._sync_auto_connect_targets()
        self._connection_notice = f"Saved {name}. Connecting automatically…"
        self._set_status(f"Saved {name}; starting automatic connection")
        self._maybe_auto_connect(address, reason="newly saved")
        self.show_tab("Trackers")

    def _toggle_selected(self, address, *_):
        if address in self.selected_addresses:
            self.selected_addresses.remove(address)
        else:
            self.selected_addresses.add(address)
        self.show_tab("Trackers")

    def _bulk_connect(self, *_):
        if not self.selected_addresses:
            self._connection_notice = "Select one or more tracker cards first."
            self.show_tab("Trackers")
            return
        count = 0
        for address in list(self.selected_addresses):
            self._auto_connect_suspended.discard(address)
            tracker = self.db.get_tracker(address)
            if tracker and not tracker["paused"] and not tracker["connected"]:
                if self._maybe_auto_connect(address, reason="bulk connect"):
                    count += 1
        self._sync_auto_connect_targets()
        self._connection_notice = f"Starting {count} selected connection(s)…"
        self._set_status(f"Connecting to {count} selected tracker(s)…")
        self.show_tab("Trackers")

    def _bulk_disconnect(self, *_):
        if not self.selected_addresses:
            self._connection_notice = "Select one or more tracker cards first."
            self.show_tab("Trackers")
            return
        for address in list(self.selected_addresses):
            self._auto_connect_suspended.add(address)
            self.ble.disconnect(address)
        self._sync_auto_connect_targets()
        self._connection_notice = "Disconnecting selected trackers. Auto-connect is paused for this session; use CONNECT to resume."
        self.show_tab("Trackers")

    def _toggle_connect(self, tracker, *_):
        address = tracker["address"]
        if tracker["connected"]:
            self._auto_connect_suspended.add(address)
            self._sync_auto_connect_targets()
            self.ble.disconnect(address)
            self._connecting_addresses.discard(str(address).strip().casefold())
            self._connection_notice = f"Disconnecting {tracker['name']}. Use CONNECT to resume automatic monitoring."
            self._set_status(f"Disconnecting {tracker['name']}…")
            self.show_tab("Trackers")
            return
        if tracker["paused"]:
            self._connection_notice = "This tracker is paused. Tap RESUME before connecting."
            self.show_tab("Trackers")
            return
        def connect_now(granted=True):
            if not granted:
                self._connection_notice = "Bluetooth permission is required to connect. Allow Nearby devices access in Android Settings."
            else:
                if self.is_android and hasattr(self.ble, "attach"):
                    self.ble.attach()
                self._auto_connect_suspended.discard(address)
                self._sync_auto_connect_targets()
                self._maybe_auto_connect(address, reason="manual connect")
            self.show_tab("Trackers")
        if self.is_android:
            ensure_android_permissions("bluetooth", connect_now)
        else:
            connect_now(True)

    def _toggle_pause(self, tracker, *_):
        address = tracker["address"]
        paused = not bool(tracker["paused"])
        self.db.set_paused(address, paused)
        if paused:
            self._auto_connect_suspended.add(address)
            self._sync_auto_connect_targets()
            self._connecting_addresses.discard(str(address).strip().casefold())
            self.ble.disconnect(address)
            self._set_status("Tracker monitoring paused")
            self._connection_notice = f"{tracker['name']} is paused. Resume it to reconnect."
            self.show_tab("Trackers")
            return

        def reconnect(granted=True):
            if granted:
                if self.is_android and hasattr(self.ble, "attach"):
                    self.ble.attach()
                self._auto_connect_suspended.discard(address)
                self._sync_auto_connect_targets()
                self._maybe_auto_connect(address, reason="resumed")
                self._connection_notice = f"Resuming {tracker['name']}; automatic connection enabled."
            else:
                self._connection_notice = "Nearby devices permission is needed to resume monitoring."
            self._set_status("Tracker resumed")
            self.show_tab("Trackers")

        if self.is_android:
            ensure_android_permissions("bluetooth", reconnect)
        else:
            reconnect(True)

    def _ring_tracker(self, tracker, *_):
        address = tracker["address"]
        name = tracker.get("name") or address
        if address in self._ringing_addresses:
            try:
                self.ble.stop_ring_tracker(address)
                self._ringing_addresses.discard(address)
                self._set_status(f"Stopping {name}…")
            except Exception as exc:
                self._set_status(f"Could not stop {name}: {exc}")
        else:
            try:
                self._ringing_addresses.add(address)
                self.ble.ring_tracker(address)
                self._set_status(f"{name} is ringing. Press STOP RING to cancel.")
            except Exception as exc:
                self._ringing_addresses.discard(address)
                self._set_status(f"Could not ring {name}: {exc}")
        if self.current_tab == "Trackers":
            self.show_tab("Trackers")

    def _rename_tracker(self, tracker, *_):
        body = BoxLayout(orientation="vertical", padding=dp(15), spacing=dp(9))
        name = self._styled_input(tracker["name"], "Tracker name")
        group = self._styled_input(tracker["group_name"], "Group")
        body.add_widget(ui_label("DISPLAY NAME", size=sp(9), color=MUTED, height=dp(18), bold=True))
        body.add_widget(name)
        body.add_widget(ui_label("GROUP", size=sp(9), color=MUTED, height=dp(18), bold=True))
        body.add_widget(group)
        buttons = GridLayout(cols=2, size_hint_y=None, height=dp(43), spacing=dp(8))
        popup = Popup(title="Edit tracker", content=body, size_hint=(0.88, None), height=dp(270), auto_dismiss=True)
        buttons.add_widget(RoundedButton("SAVE", lambda *_: self._save_tracker_edit(tracker["address"], name.text, group.text, popup), tone="success", height=dp(42)))
        buttons.add_widget(RoundedButton("CANCEL", lambda *_: popup.dismiss(), tone="secondary", height=dp(42)))
        body.add_widget(buttons)
        popup.open()

    def _save_tracker_edit(self, address, name, group, popup):
        clean_name = str(name or "").strip() or "Ciao tracker"
        self.db.rename_tracker(address, clean_name, group)
        if self.is_android and hasattr(self.ble, "set_tracker_name"):
            self.ble.set_tracker_name(address, clean_name)
        popup.dismiss()
        self.show_tab("Trackers")

    def _remove_tracker(self, tracker, *_):
        address = tracker["address"]
        self._auto_connect_suspended.add(address)
        self._sync_auto_connect_targets()
        self.ble.disconnect(address)
        self.db.remove_tracker(address)
        self.selected_addresses.discard(address)
        self._sync_auto_connect_targets()
        self.show_tab("Trackers")

    def _build_camera(self):
        layout = self._page("Camera remote", "Open this page to use the tracker’s single-press wireless shutter.")
        note = Panel(orientation="vertical", size_hint_y=None, height=dp(105), fill=PANEL_ALT)
        note.add_widget(ui_label("BUTTON MAPPING CONFIRMED FROM YOUR TEST", size=sp(11), bold=True, color=GREEN, height=dp(25)))
        note.add_widget(ui_label("One FFE1 press takes a picture here. Two FFE1 presses within 450 ms trigger Find My Phone. 2A19 is battery only.", size=sp(10), color=MUTED, height=dp(43)))
        layout.add_widget(note)

        preview = Panel(orientation="vertical", size_hint_y=None, height=dp(350), fill=(0.015, 0.022, 0.035, 1), padding=dp(8))
        camera_available = False
        try:
            # Import the camera module only when the Camera page is opened.
            # This keeps optional hardware-provider probing out of normal app startup.
            from kivy.uix.camera import Camera

            self.camera_widget = Camera(
                play=True, resolution=(1280, 720), index=self._camera_index
            )
            preview.add_widget(self.camera_widget)
            camera_available = True
        except Exception as exc:
            self.camera_widget = None
            preview.add_widget(ui_label(
                f"Camera preview unavailable\n{exc}", size=sp(11), color=ORANGE,
                height=dp(100), halign="center"
            ))
        layout.add_widget(preview)

        controls = Panel(orientation="vertical", size_hint_y=None, height=dp(158), fill=PANEL)
        row = GridLayout(cols=2, size_hint_y=None, height=dp(44), spacing=dp(8))
        row.add_widget(RoundedButton("TAKE PICTURE", self._capture_photo, tone="success", height=dp(43), disabled=not camera_available))
        row.add_widget(RoundedButton("SWITCH CAMERA", self._switch_camera, tone="secondary", height=dp(43), disabled=not camera_available))
        controls.add_widget(row)
        shutter_on = self.db.setting("remote_shutter_enabled", "on").lower() == "on"
        self.remote_shutter_toggle = RoundedButton(
            "WIRELESS SHUTTER: " + ("ON" if shutter_on else "OFF"),
            self._toggle_remote_shutter, tone="success" if shutter_on else "secondary",
            height=dp(37), font_size=sp(10),
        )
        controls.add_widget(self.remote_shutter_toggle)
        controls.add_widget(RoundedButton("VIEW BLE BUTTON LOG", lambda *_: self.show_tab("Settings"), tone="quiet", height=dp(37), font_size=sp(10)))
        layout.add_widget(controls)
        layout.add_widget(ui_label(f"Photos are saved locally in: {self._camera_capture_path}", size=sp(9), color=MUTED, height=dp(33)))

    def _capture_photo(self, *_, remote=False):
        camera = self.camera_widget
        if camera is None or camera.texture is None:
            message = "No camera frame is available. Check Android camera permission and ensure another app is not using the camera."
            if remote:
                self._set_status("FFE1 single press received, but the camera has no frame")
            else:
                self._popup("Camera unavailable", message)
            return
        try:
            filename = self._camera_capture_path / f"ciao_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
            camera.texture.save(str(filename), flipped=False)
            self._set_status("Wireless shutter captured a photo" if remote else "Photo captured")
            if not remote:
                self._popup("Photo saved", f"Your picture was saved here:\n{filename}")
        except Exception as exc:
            if remote:
                self._set_status(f"Wireless photo failed: {exc}")
            else:
                self._popup("Photo failed", str(exc))

    def _remote_shutter_enabled(self):
        return self.db.setting("remote_shutter_enabled", "on").lower() == "on"

    def _toggle_remote_shutter(self, *_):
        value = "off" if self._remote_shutter_enabled() else "on"
        self.db.set_setting("remote_shutter_enabled", value)
        if self.remote_shutter_toggle is not None:
            self.remote_shutter_toggle.text = "WIRELESS SHUTTER: " + value.upper()
            self.remote_shutter_toggle.tone = "success" if value == "on" else "secondary"
            self.remote_shutter_toggle._base = self.remote_shutter_toggle._tone_colors[self.remote_shutter_toggle.tone]
            self.remote_shutter_toggle._redraw()
        self._set_status("Wireless shutter " + value)

    def _switch_camera(self, *_):
        self._camera_index = 1 - self._camera_index
        self.show_tab("Camera")

    def _set_map_marker(self, address, latitude, longitude, label_text):
        """Replace a tracker's old pin with its labeled latest phone-based sighting."""
        if not MAPVIEW_AVAILABLE or self.map_widget is None:
            return
        self._map_locations_by_address[address] = {
            "latitude": float(latitude), "longitude": float(longitude),
        }
        previous = self._map_markers_by_address.pop(address, None)
        if previous is not None:
            try:
                self.map_widget.remove_marker(previous)
            except Exception:
                pass
        if address not in self._map_marker_offsets:
            index = len(self._map_marker_offsets)
            # Separate labels for tags whose last sightings share a phone location.
            self._map_marker_offsets[address] = (
                dp((index % 3) * 14),
                dp((index // 3 % 6) * 18),
            )
        marker = LabeledMapMarker(
            lat=float(latitude), lon=float(longitude),
            label_text=label_text or "Tracker",
            label_offset=self._map_marker_offsets[address],
        )
        self.map_widget.add_marker(marker)
        self._map_markers_by_address[address] = marker

    def _set_phone_map_marker(self, location):
        """Show the phone's own last GPS fix separately from tracker sighting pins."""
        if not MAPVIEW_AVAILABLE or self.map_widget is None or not location:
            return
        try:
            latitude = float(location.get("latitude"))
            longitude = float(location.get("longitude"))
            if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
                return
        except (TypeError, ValueError, OverflowError):
            return
        try:
            is_current = location_age_seconds(location) <= 300
        except Exception:
            is_current = False
        label = "THIS PHONE" if is_current else "LAST KNOWN PHONE"
        marker = self._phone_map_marker
        if marker is None:
            marker = LabeledMapMarker(
                lat=latitude, lon=longitude,
                label_text=label,
                label_offset=(dp(3), dp(28)),
                label_color=GREEN,
                label_background=(0.055, 0.20, 0.15, 1),
            )
            self.map_widget.add_marker(marker)
            self._phone_map_marker = marker
        else:
            marker.lat = latitude
            marker.lon = longitude
            marker.name_label.text = label

    def _map_zoom_step(self, delta):
        if self.map_widget is None:
            return
        self.map_widget.zoom = clamp_zoom(
            self.map_widget.zoom, delta,
            getattr(self, "_map_min_zoom", 0),
            getattr(self, "_map_max_zoom", 19),
        )

    def _focus_tracker_location(self, address, *_):
        if self.map_widget is None:
            return
        location = self._map_locations_by_address.get(address)
        if not location:
            self._popup("Location unavailable", "This tracker has no saved GPS sighting yet.")
            return
        self._map_focus_mode = str(address)
        self.map_widget.zoom = clamp_zoom(
            max(int(self.map_widget.zoom), 15), 0,
            self._map_min_zoom, self._map_max_zoom,
        )
        self.map_widget.center_on(location["latitude"], location["longitude"])

    def _focus_map_on_phone(self, *_):
        location = self.last_location
        if not location:
            self._popup("Phone location unavailable", "Start GPS in Settings to get the phone's current location.")
            return
        self._map_focus_mode = "phone"
        self.map_widget.zoom = clamp_zoom(
            max(int(self.map_widget.zoom), 15), 0,
            self._map_min_zoom, self._map_max_zoom,
        )
        self.map_widget.center_on(location["latitude"], location["longitude"])

    def _fit_map_to_all_locations(self, *_):
        if self.map_widget is None:
            return
        points = list(self._map_locations_by_address.values())
        if self.last_location:
            points.append(self.last_location)
        view = fit_map_view(points, self._map_min_zoom, self._map_max_zoom)
        if not view:
            self._popup("No map locations", "Connect a tracker and allow phone GPS to create a map location.")
            return
        self._map_focus_mode = "all"
        self.map_widget.zoom = view["zoom"]
        self.map_widget.center_on(view["latitude"], view["longitude"])

    def _build_map(self):
        layout = self._page(
            "Location map",
            "Tracker pins show where your phone detected each tag. The green pin marks this phone's GPS location.",
        )
        trackers = self.db.trackers()
        latest_locations = self.db.latest_sightings_by_tracker()
        locations_by_address = {
            row["address"]: row for row in latest_locations
            if row.get("latitude") is not None and row.get("longitude") is not None
        }

        info = Panel(orientation="vertical", size_hint_y=None, height=dp(90), fill=PANEL_ALT)
        info.add_widget(ui_label(
            f"{len(locations_by_address)} OF {len(trackers)} TRACKERS HAVE MAP PINS",
            size=sp(12), bold=True, height=dp(24),
        ))
        info.add_widget(ui_label(
            "Tap a tracker name below to jump to its latest sighting. Use − / + to zoom or ALL PINS to fit the locations.",
            size=sp(10), color=MUTED, height=dp(42),
        ))
        layout.add_widget(info)

        self.map_widget = None
        self._map_markers_by_address = {}
        self._map_marker_offsets = {}
        self._map_locations_by_address = {}
        self._phone_map_marker = None
        self._map_focus_mode = "phone" if self.last_location else "all"

        if MAPVIEW_AVAILABLE:
            lat = (self.last_location or {}).get("latitude", 43.5978)
            lon = (self.last_location or {}).get("longitude", -84.7675)
            try:
                self.map_widget = MapView(
                    zoom=12, lat=lat, lon=lon,
                    double_tap_zoom=True,
                    size_hint_y=None, height=dp(390),
                )
                try:
                    self._map_min_zoom = int(self.map_widget.map_source.get_min_zoom())
                    self._map_max_zoom = int(self.map_widget.map_source.get_max_zoom())
                except Exception:
                    self._map_min_zoom, self._map_max_zoom = 0, 19

                for sighting in latest_locations:
                    latitude = sighting.get("latitude")
                    longitude = sighting.get("longitude")
                    if latitude is None or longitude is None:
                        continue
                    self._set_map_marker(
                        sighting["address"], latitude, longitude,
                        sighting.get("tracker_name") or "Tracker",
                    )
                self._set_phone_map_marker(self.last_location)

                map_controls = GridLayout(
                    cols=4, size_hint_y=None, height=dp(42), spacing=dp(5),
                )
                map_controls.add_widget(RoundedButton(
                    "ZOOM −", lambda *_: self._map_zoom_step(-1),
                    tone="secondary", height=dp(40), font_size=sp(9),
                ))
                map_controls.add_widget(RoundedButton(
                    "ZOOM +", lambda *_: self._map_zoom_step(1),
                    tone="secondary", height=dp(40), font_size=sp(9),
                ))
                map_controls.add_widget(RoundedButton(
                    "MY PHONE", self._focus_map_on_phone,
                    tone="success", height=dp(40), font_size=sp(9),
                ))
                map_controls.add_widget(RoundedButton(
                    "ALL PINS", self._fit_map_to_all_locations,
                    tone="primary", height=dp(40), font_size=sp(9),
                ))
                layout.add_widget(map_controls)
                layout.add_widget(self.map_widget)
            except Exception as exc:
                self.map_widget = None
                self._map_markers_by_address = {}
                self._map_locations_by_address = {}
                self._phone_map_marker = None
                layout.add_widget(ui_label(
                    f"Map could not initialize: {exc}",
                    color=ORANGE, height=dp(55),
                ))
        else:
            missing = Panel(orientation="vertical", size_hint_y=None, height=dp(100), fill=PANEL_ALT)
            missing.add_widget(ui_label("Map component not installed", size=sp(13), bold=True, height=dp(27)))
            missing.add_widget(ui_label("Install kivy-garden.mapview from requirements.txt to enable the map view.", size=sp(10), color=MUTED, height=dp(36)))
            layout.add_widget(missing)

        self._section(
            layout, "TRACKER LOCATIONS",
            "Tap any saved tracker name to center the map on its newest usable phone-based sighting.",
        )
        for tracker in trackers:
            sighting = locations_by_address.get(tracker["address"])
            row = BoxLayout(
                orientation="horizontal", size_hint_y=None,
                height=dp(55), spacing=dp(6),
            )
            details = BoxLayout(orientation="vertical", spacing=dp(1))
            details.add_widget(RoundedButton(
                tracker["name"],
                partial(self._focus_tracker_location, tracker["address"]),
                tone="secondary", height=dp(28), font_size=sp(10),
                disabled=not bool(sighting),
            ))
            location_text = (
                f"{sighting['latitude']:.5f}, {sighting['longitude']:.5f}"
                if sighting else "No usable phone GPS sighting yet"
            )
            details.add_widget(ui_label(
                location_text, size=sp(9), color=MUTED, height=dp(19),
            ))
            status = "PIN ON MAP" if sighting else "WAITING FOR GPS"
            row.add_widget(details)
            row.add_widget(ui_label(
                status, size=sp(8), color=GREEN if sighting else ORANGE,
                height=dp(48), width=dp(92), size_hint_x=None,
                halign="right",
            ))
            layout.add_widget(row)

        self.map_location_label = ui_label(
            self._location_summary(self.last_location), size=sp(10),
            color=MUTED, height=dp(44),
        )
        layout.add_widget(self.map_location_label)
        layout.add_widget(RoundedButton(
            "REFRESH MAP", lambda *_: self.show_tab("Map"),
            tone="primary", height=dp(42),
        ))

    def _build_history(self):
        layout = self._page("Sighting history", "Review and export the locations and signal levels recorded by this phone.")
        export = Panel(orientation="vertical", size_hint_y=None, height=dp(105), fill=PANEL_ALT)
        export.add_widget(ui_label("Your location log", size=sp(13), bold=True, height=dp(25)))
        export.add_widget(RoundedButton("EXPORT SIGHTINGS TO CSV", self._export_history, tone="success", height=dp(42), font_size=sp(10)))
        layout.add_widget(export)
        sightings = self.db.sightings(limit=300)
        if not sightings:
            layout.add_widget(ui_label("No sightings have been recorded yet. Connect a tracker or detect it during a scan.", size=sp(11), color=MUTED, height=dp(54)))
        for row in sightings:
            coords = "No phone GPS fix" if row["latitude"] is None else f"{row['latitude']:.5f}, {row['longitude']:.5f}"
            signal = f"{row['rssi']} dBm" if row["rssi"] is not None else "Signal unavailable"
            source_label = {"gps": "Phone GPS", "manual": "Manual test location",
                            "no_fix": "No fresh GPS fix"}.get(row.get("source"), "Location source unknown")
            accuracy = f"±{row['accuracy_m']:.0f} m" if row.get("accuracy_m") is not None else "accuracy unavailable"
            card = Panel(orientation="vertical", size_hint_y=None, height=dp(114), fill=PANEL)
            card.add_widget(ui_label(f"{row['tracker_name']}  •  {row['seen_at']}", size=sp(10), bold=True, height=dp(25)))
            card.add_widget(ui_label(f"{coords}  •  {signal}", size=sp(9), color=MUTED, height=dp(22)))
            card.add_widget(ui_label(f"{source_label}  •  {accuracy}", size=sp(9), color=MUTED, height=dp(22)))
            layout.add_widget(card)

    def _export_history(self, *_):
        destination = self.data_dir / "exports" / f"ciao_sightings_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        try:
            self.db.export_csv(destination)
            self._popup("CSV exported", f"Saved to:\n{destination}")
        except Exception as exc:
            self._popup("Export failed", str(exc))

    def _build_settings(self):
        layout = self._page("Settings & help", "Tune alerts, location recording and inspect Bluetooth diagnostics.")

        tutorial = Panel(orientation="vertical", size_hint_y=None, height=dp(105), fill=PANEL_ALT)
        tutorial.add_widget(ui_label("New here or need a refresher?", size=sp(12), bold=True, height=dp(25)))
        tutorial.add_widget(RoundedButton("OPEN INTERACTIVE TUTORIAL", self.show_tutorial, tone="primary", height=dp(42), font_size=sp(10)))
        layout.add_widget(tutorial)

        background = Panel(orientation="vertical", size_hint_y=None, height=dp(235), fill=PANEL)
        background.add_widget(ui_label("BACKGROUND SERVICE OPTIONS", size=sp(13), bold=True, height=dp(25)))
        background.add_widget(ui_label(
            "Choose what the native Android service does when the app is closed or the phone restarts.",
            size=sp(9), color=MUTED, height=dp(31)))
        service_grid = GridLayout(cols=2, size_hint_y=None, height=dp(126), spacing=dp(6))
        self.startup_service_toggle = RoundedButton(
            self._startup_service_text(), self._toggle_start_service_on_boot,
            tone="success" if self._start_service_on_boot() else "secondary",
            height=dp(38), font_size=sp(8))
        self.background_keep_toggle = RoundedButton(
            self._background_keep_text(), self._toggle_keep_background,
            tone="success" if self._keep_background_monitoring() else "secondary",
            height=dp(38), font_size=sp(8))
        self.connection_alerts_toggle = RoundedButton(
            self._connection_alerts_text(), self._toggle_connection_alerts,
            tone="success" if self._connection_alerts_enabled() else "secondary",
            height=dp(38), font_size=sp(8))
        self.reconnect_mode_toggle = RoundedButton(
            self._reconnect_mode_text(), self._cycle_reconnect_mode,
            tone="secondary", height=dp(38), font_size=sp(8))
        self.battery_poll_toggle = RoundedButton(
            self._battery_poll_text(), self._cycle_battery_poll,
            tone="secondary", height=dp(38), font_size=sp(8))
        for control in (self.startup_service_toggle, self.background_keep_toggle,
                        self.connection_alerts_toggle, self.reconnect_mode_toggle,
                        self.battery_poll_toggle):
            service_grid.add_widget(control)
        background.add_widget(service_grid)
        background.add_widget(RoundedButton("DISCONNECT ALL / STOP MONITORING",
                                            self._disconnect_all_trackers, tone="danger",
                                            height=dp(38), font_size=sp(9)))
        layout.add_widget(background)

        battery = Panel(orientation="vertical", size_hint_y=None, height=dp(238), fill=PANEL)
        battery.add_widget(ui_label("LOW BATTERY ALERTS", size=sp(14), bold=True, height=dp(27)))
        battery.add_widget(ui_label("Get a warning when a tracker's battery reaches your chosen level.", size=sp(10), color=MUTED, height=dp(28)))
        setting_row = GridLayout(cols=2, size_hint_y=None, height=dp(42), spacing=dp(8))
        self.battery_threshold_input = self._styled_input(self.db.setting("low_battery_threshold", "20"), "20")
        self.battery_threshold_input.input_filter = "int"
        setting_row.add_widget(self.battery_threshold_input)
        self.low_battery_toggle = RoundedButton(self._low_battery_toggle_text(), self._toggle_low_battery, tone="success" if self._low_battery_enabled() else "secondary", height=dp(41), font_size=sp(10))
        setting_row.add_widget(self.low_battery_toggle)
        battery.add_widget(setting_row)
        battery.add_widget(ui_label("Alerts fire once at or below the threshold, then re-arm after recovery to threshold + 5%.", size=sp(9), color=MUTED, height=dp(30)))
        battery.add_widget(RoundedButton("SAVE BATTERY SETTINGS", self._save_battery_settings, tone="primary", height=dp(38), font_size=sp(10)))
        layout.add_widget(battery)

        gps_panel = Panel(orientation="vertical", size_hint_y=None, height=dp(396), fill=PANEL)
        gps_panel.add_widget(ui_label("LOCATION SETTINGS", size=sp(14), bold=True, height=dp(27)))
        self.gps_status_label = ui_label(self.gps_status, size=sp(10), color=MUTED, height=dp(21))
        gps_panel.add_widget(self.gps_status_label)
        gps_buttons = GridLayout(cols=2, size_hint_y=None, height=dp(41), spacing=dp(8))
        gps_buttons.add_widget(RoundedButton("START GPS", self._start_gps, tone="success", height=dp(40), font_size=sp(10)))
        gps_buttons.add_widget(RoundedButton("STOP GPS", self._stop_gps, tone="secondary", height=dp(40), font_size=sp(10)))
        gps_panel.add_widget(gps_buttons)
        self.gps_autostart_toggle = RoundedButton(
            self._gps_autostart_text(), self._toggle_gps_auto_start,
            tone="success" if self.db.setting("gps_auto_start", "off").lower() == "on" else "secondary",
            height=dp(38), font_size=sp(9),
        )
        gps_panel.add_widget(self.gps_autostart_toggle)
        gps_panel.add_widget(ui_label(
            "GPS uses the phone's location while the app is active. Weak fixes are ignored; stale fixes expire after 5 minutes.",
            size=sp(9), color=MUTED, height=dp(34)))
        accuracy_row = GridLayout(cols=2, size_hint_y=None, height=dp(38), spacing=dp(8))
        accuracy_row.add_widget(ui_label("Ignore fixes worse than (m)", size=sp(9), color=MUTED, height=dp(38)))
        self.max_accuracy_input = self._styled_input(
            self.db.setting("location_max_accuracy_m", "200"), "200"
        )
        self.max_accuracy_input.input_filter = "int"
        accuracy_row.add_widget(self.max_accuracy_input)
        gps_panel.add_widget(accuracy_row)
        layout.add_widget(gps_panel)

        prefs = Panel(orientation="vertical", size_hint_y=None, height=dp(242), fill=PANEL)
        prefs.add_widget(ui_label("TRACKER PREFERENCES", size=sp(14), bold=True, height=dp(27)))
        radius_row = GridLayout(cols=2, size_hint_y=None, height=dp(41), spacing=dp(8))
        radius_row.add_widget(ui_label("Movement threshold for new point (m)", size=sp(9), color=MUTED, height=dp(40)))
        self.radius_input = self._styled_input(self.db.setting("location_radius_m", "50"), "50")
        self.radius_input.input_filter = "int"
        radius_row.add_widget(self.radius_input)
        prefs.add_widget(radius_row)
        self.dnd_button = RoundedButton("DO NOT DISTURB: " + self.db.setting("do_not_disturb", "off").upper(), self._toggle_dnd, tone="secondary", height=dp(37), font_size=sp(10))
        prefs.add_widget(self.dnd_button)
        find_enabled = self.db.setting("find_phone_alerts", "on").lower() == "on"
        self.find_phone_toggle = RoundedButton(
            "FIND MY PHONE ALERTS: " + ("ON" if find_enabled else "OFF"),
            self._toggle_find_phone, tone="success" if find_enabled else "secondary",
            height=dp(37), font_size=sp(10),
        )
        prefs.add_widget(self.find_phone_toggle)
        prefs.add_widget(RoundedButton("SAVE LOCATION PREFERENCES", self._save_preferences,
                                       tone="primary", height=dp(37), font_size=sp(10)))
        layout.add_widget(prefs)

        captures = self.db.button_captures(limit=8)
        protocol_height = 548 + min(4, len(captures)) * 61
        protocol = Panel(orientation="vertical", size_hint_y=None, height=dp(protocol_height), fill=PANEL)
        protocol.add_widget(ui_label("BUTTON SIGNAL LAB", size=sp(14), bold=True, height=dp(28)))
        protocol.add_widget(ui_label(
            button_mapping_description(450) + " Raw FFE1 and battery notifications are logged separately with their service UUID, payload and time. The app never treats 2A19 as a button press.",
            size=sp(10), color=MUTED, height=dp(78)))
        protocol.add_widget(ui_label("1. Connect the tracker you want to test", size=sp(11), bold=True, height=dp(23)))
        self._refresh_signal_target_options()
        self.signal_target_spinner = Spinner(
            text=self._signal_target_initial_text,
            values=list(self._signal_target_map.keys()),
            size_hint_y=None, height=dp(41), font_size=sp(11),
            color=TEXT, background_normal="", background_color=ACCENT_DARK,
            option_cls="SpinnerOption")
        protocol.add_widget(self.signal_target_spinner)
        protocol.add_widget(ui_label("2. Run separate captures. Press the tracker only after the capture starts.", size=sp(10), color=MUTED, height=dp(34)))
        capture_buttons = GridLayout(cols=2, size_hint_y=None, height=dp(43), spacing=dp(8))
        capture_buttons.add_widget(RoundedButton("CAPTURE SINGLE PRESS", partial(self._start_button_capture, "single"), tone="success", height=dp(42), font_size=sp(9)))
        capture_buttons.add_widget(RoundedButton("CAPTURE DOUBLE PRESS", partial(self._start_button_capture, "double"), tone="primary", height=dp(42), font_size=sp(9)))
        protocol.add_widget(capture_buttons)
        self.signal_capture_status = ui_label(self._signal_capture_status_text(), size=sp(10), color=ORANGE, height=dp(42))
        protocol.add_widget(self.signal_capture_status)
        protocol.add_widget(RoundedButton("REFRESH CAPTURE COMPARISON", lambda *_: self.show_tab("Settings"), tone="secondary", height=dp(35), font_size=sp(9)))

        latest_by_mode = {}
        for capture in captures:
            if capture["mode"] not in latest_by_mode:
                latest_by_mode[capture["mode"]] = capture
        comparison = compare_capture_events(
            self.db.button_capture_events(latest_by_mode["single"]["id"]) if "single" in latest_by_mode else [],
            self.db.button_capture_events(latest_by_mode["double"]["id"]) if "double" in latest_by_mode else [],
        )
        protocol.add_widget(ui_label("CAPTURE COMPARISON", size=sp(11), bold=True, height=dp(23)))
        protocol.add_widget(ui_label(comparison, size=sp(9), color=TEXT, height=dp(54)))
        protocol.add_widget(ui_label("RECENT CAPTURE DETAILS", size=sp(11), bold=True, height=dp(23)))
        if not captures:
            protocol.add_widget(ui_label("No labeled captures yet. Connect a tracker and start with CAPTURE SINGLE PRESS.", size=sp(9), color=MUTED, height=dp(38)))
        for capture in captures[:4]:
            rows = self.db.button_capture_events(capture["id"])
            detail = describe_capture(rows).replace("\n", "  •  ")
            protocol.add_widget(ui_label(
                f"{capture['mode'].upper()}  •  {capture['tracker_name'] or capture['address']}  •  {capture['event_count']} signals\n{detail}",
                size=sp(9), color=TEXT, height=dp(53)))
        layout.add_widget(protocol)

        notify_panel = Panel(orientation="vertical", size_hint_y=None, height=dp(205), fill=PANEL_ALT)
        notify_panel.add_widget(ui_label("RAW NOTIFICATION LOG", size=sp(13), bold=True, height=dp(27)))
        notify_panel.add_widget(ui_label("FFE1 is the button stream. 2A19 is battery data. All subscribed notifications preserve service UUID, payload and time.", size=sp(9), color=MUTED, height=dp(34)))
        notify_rows = self.db.notifications(limit=5)
        if not notify_rows:
            notify_panel.add_widget(ui_label("No notifications recorded yet.", size=sp(9), color=MUTED, height=dp(30)))
        for row in notify_rows:
            svc = short_uuid(row.get("service_uuid") or "unknown service")
            char = short_uuid(row["characteristic"])
            notify_panel.add_widget(ui_label(
                f"{row['tracker_name']}  •  {svc}/{char}  •  {row['received_at']}  •  {row['payload_hex']}",
                size=sp(8), color=TEXT, height=dp(25)))
        layout.add_widget(notify_panel)

        reads = Panel(orientation="vertical", size_hint_y=None, height=dp(220), fill=PANEL)
        reads.add_widget(ui_label("READABLE GATT VALUES", size=sp(13), bold=True, height=dp(27)))
        read_rows = self.db.gatt_reads(limit=3)
        if not read_rows:
            reads.add_widget(ui_label("No GATT reads recorded yet. Connect a tracker to inspect its characteristics.", size=sp(9), color=MUTED, height=dp(38)))
        for row in read_rows:
            reads.add_widget(ui_label(f"{row['tracker_name']}  /  {row['characteristic_uuid']}\n{row['payload_hex']}", size=sp(9), color=TEXT, height=dp(42)))
        layout.add_widget(reads)

        updater = Panel(orientation="vertical", size_hint_y=None, height=dp(200), fill=PANEL_ALT)
        updater.add_widget(ui_label("APP UPDATES", size=sp(13), bold=True, height=dp(25)))
        self.update_status_label = ui_label(
            self._update_status_text,
            size=sp(9), color=MUTED, height=dp(42))
        updater.add_widget(self.update_status_label)
        update_buttons = GridLayout(cols=2, size_hint_y=None, height=dp(42), spacing=dp(8))
        self.update_check_button = RoundedButton(
            "CHECK NOW", self._check_github_updates,
            tone="primary", height=dp(41), font_size=sp(9))
        latest_version = getattr(self, "_latest_release_version", None)
        latest_url = getattr(self, "_latest_release_url", None)
        download_label = (
            ("DOWNLOAD UPDATE" if self._latest_apk_url else "OPEN RELEASE PAGE")
            if latest_version and is_newer_version(latest_version, APP_VERSION)
            else "OPEN RELEASE PAGE"
        )
        self.update_download_button = RoundedButton(
            download_label, self._open_github_update,
            tone="success", height=dp(41), font_size=sp(9),
            disabled=not bool(latest_url))
        update_buttons.add_widget(self.update_check_button)
        update_buttons.add_widget(self.update_download_button)
        updater.add_widget(update_buttons)
        self.auto_update_toggle = RoundedButton(
            self._auto_update_toggle_text(), self._toggle_auto_update_checks,
            tone="success" if self._auto_update_enabled() else "secondary",
            height=dp(36), font_size=sp(9))
        updater.add_widget(self.auto_update_toggle)
        layout.add_widget(updater)

        feature_panel = Panel(orientation="vertical", size_hint_y=None, height=dp(105), fill=PANEL)
        feature_panel.add_widget(ui_label("FEATURE IDEAS", size=sp(13), bold=True, height=dp(25)))
        feature_panel.add_widget(ui_label(
            "Ideas are submitted as GitHub issues and copied into ideas.txt for review. This repository is public, so do not include private information.",
            size=sp(9), color=MUTED, height=dp(35)))
        feature_panel.add_widget(RoundedButton(
            "SUGGEST A FEATURE", self._show_feature_suggestion,
            tone="primary", height=dp(38), font_size=sp(9)))
        layout.add_widget(feature_panel)

        about = Panel(orientation="vertical", size_hint_y=None, height=dp(100), fill=PANEL_ALT)
        about.add_widget(ui_label(f"CIAO TRACKER  •  VERSION {APP_VERSION}", size=sp(12), bold=True, height=dp(24)))
        about.add_widget(ui_label("Button mapping: FFE1 is the press event; double press is two FFE1 events within 450 ms. 2A19 is battery only. Raw bytes and timing remain available for diagnostics.", size=sp(9), color=MUTED, height=dp(43)))
        layout.add_widget(about)

    def _set_update_status(self, message):
        self._update_status_text = str(message)
        label = getattr(self, "update_status_label", None)
        if label is not None:
            label.text = self._update_status_text

    def _auto_update_enabled(self):
        return self.db.setting("auto_update_checks", "on").lower() == "on"

    def _auto_update_toggle_text(self):
        return "AUTOMATIC UPDATE CHECKS: " + ("ON" if self._auto_update_enabled() else "OFF")

    def _toggle_auto_update_checks(self, *_):
        enabled = not self._auto_update_enabled()
        self.db.set_setting("auto_update_checks", "on" if enabled else "off")
        self._apply_service_settings()
        button = getattr(self, "auto_update_toggle", None)
        if button is not None:
            button.text = self._auto_update_toggle_text()
            button.tone = "success" if enabled else "secondary"
            button._base = button._tone_colors[button.tone]
            button._redraw()
        self._set_status("Automatic update checks " + ("enabled" if enabled else "disabled"))
        self._set_update_status(
            "Automatic checks enabled. The app checks GitHub about once per day."
            if enabled else "Automatic update checks are off. Use CHECK NOW to check manually."
        )
        if enabled:
            Clock.schedule_once(self._startup_auto_update_check, 0.2)

    def _auto_update_due(self):
        try:
            previous = float(self.db.setting("last_update_check_epoch", "0"))
            succeeded = self.db.setting("last_update_check_success", "no").lower() == "yes"
        except (TypeError, ValueError):
            previous, succeeded = 0.0, False
        interval = 86400 if succeeded else 14400
        return (time.time() - previous) >= interval

    def _startup_auto_update_check(self, _dt):
        if self._auto_update_enabled() and self._auto_update_due():
            self._check_github_updates(silent=True)

    def _periodic_auto_update_check(self, _dt):
        self._startup_auto_update_check(_dt)

    def _check_github_updates(self, *_, silent=False):
        if getattr(self, "_update_check_running", False):
            return
        self._update_check_running = True
        button = getattr(self, "update_check_button", None)
        if button is not None:
            button.disabled = True
        self._set_update_status("Checking the latest public GitHub release…")

        def worker():
            try:
                release = check_latest_release()
                error = None
            except Exception as exc:
                release, error = None, str(exc)

            def finish(_dt):
                self._update_check_running = False
                if button is not None:
                    button.disabled = False
                self.db.set_setting("last_update_check_epoch", int(time.time()))
                self.db.set_setting("last_update_check_success", "no" if error else "yes")
                download_button = getattr(self, "update_download_button", None)
                if error:
                    self._set_update_status(
                        f"Couldn't reach GitHub for updates: {error[:120]}. The app will retry later."
                    )
                    self._latest_release_url = None
                    if download_button is not None:
                        download_button.disabled = True
                    return

                self._latest_apk_url = release.get("apk_url") or None
                self._latest_apk_name = release.get("apk_name") or None
                self._latest_release_page_url = release.get("release_url")
                self._latest_release_url = self._latest_apk_url or self._latest_release_page_url
                self._latest_release_version = release.get("version", "unknown")
                latest = self._latest_release_version
                if is_newer_version(latest, APP_VERSION):
                    message = (
                        f"Update available: {latest}. The notification lets you install the APK or open the release page, or ignore this version. "
                        "Android will still ask you to approve installation."
                    )
                    if self.is_android:
                        try:
                            ignored = self.ble.ignored_update_version()
                            if ignored != latest:
                                self.ble.notify_update_available(
                                    latest, self._latest_apk_url or "",
                                    self._latest_apk_name or "",
                                    self._latest_release_page_url or "",
                                )
                        except Exception:
                            logging.exception("Could not post native update notification")
                    if download_button is not None:
                        download_button.text = "DOWNLOAD UPDATE" if self._latest_apk_url else "OPEN RELEASE PAGE"
                        download_button.disabled = not bool(self._latest_release_url)
                    self._set_update_status(message)
                    self._set_status(f"Ciao Tracker update {latest} is available")
                else:
                    self._set_update_status(
                        f"You're up to date ({APP_VERSION}). Last checked just now."
                    )
                    if download_button is not None:
                        download_button.text = "OPEN RELEASE PAGE"
                        download_button.disabled = not bool(self._latest_release_url)

            Clock.schedule_once(finish, 0)

        threading.Thread(target=worker, name="github-update-check", daemon=True).start()

    def _open_github_update(self, *_):
        apk_url = getattr(self, "_latest_apk_url", None)
        url = apk_url or getattr(self, "_latest_release_url", None)
        if not url:
            self._popup("No update link", "Check GitHub for updates first.")
            return
        try:
            if self.is_android and apk_url and apk_url.lower().split("?", 1)[0].endswith(".apk"):
                version = getattr(self, "_latest_release_version", "update")
                filename = getattr(self, "_latest_apk_name", None) or f"ciao-tracker-{version}.apk"
                download_id = start_apk_download(apk_url, filename)
                self._active_update_download_id = download_id
                self._set_update_status("Downloading update. Android's installer will open when it finishes.")
                if getattr(self, "_update_download_event", None) is not None:
                    self._update_download_event.cancel()
                self._update_download_event = Clock.schedule_interval(self._poll_github_update_download, 1.0)
            else:
                open_release_url(getattr(self, "_latest_release_page_url", None) or url)
        except Exception as exc:
            self._popup("Could not start update", str(exc))

    def _poll_github_update_download(self, _dt):
        download_id = getattr(self, "_active_update_download_id", None)
        if download_id is None:
            return False
        try:
            state = poll_apk_download(download_id)
            if state["status"] == "pending":
                return True
            self._active_update_download_id = None
            self._update_download_event = None
            if state["status"] == "complete":
                self._pending_update_installer_uri = state["uri"]
                self.db.set_setting("pending_update_install_uri", str(state["uri"]))
                self._set_update_status("Download complete. Checking package identity, version and signature…")
                self._attempt_pending_update_install(open_settings=True)
                return False
            self._set_update_status("APK download did not complete.")
            self._popup("Update download failed",
                        f"Download status: {state.get('status')} (reason {state.get('reason', 'unknown')}).")
            return False
        except Exception as exc:
            self._active_update_download_id = None
            self._update_download_event = None
            self._set_update_status("Could not prepare the Android installer.")
            self._popup("Update installer error", str(exc))
            return False

    def _clear_pending_update_installer(self):
        self._pending_update_installer_uri = None
        try:
            self.db.set_setting("pending_update_install_uri", "")
        except Exception:
            pass

    def _attempt_pending_update_install(self, open_settings=False):
        uri = getattr(self, "_pending_update_installer_uri", None)
        if not uri:
            return False
        try:
            diagnosis = validate_apk_update(uri)
            if diagnosis != "OK":
                self._clear_pending_update_installer()
                self._set_update_status("Android rejected the update before installation: " + diagnosis)
                self._popup("Update cannot be installed", diagnosis)
                return False

            if not can_request_package_installs():
                self._set_update_status(
                    "Android needs permission to install apps from Ciao Tracker. "
                    "Enable 'Allow from this source', then return here."
                )
                if open_settings:
                    open_install_permission_settings()
                    self._set_status("Waiting for Android's install permission setting")
                else:
                    self._show_install_permission_popup()
                return False

            launch_apk_installer(uri)
            self._clear_pending_update_installer()
            self._set_update_status(
                "Android's installer is open. Approve the update there; your saved tracker data stays in the existing app."
            )
            return True
        except PermissionError as exc:
            self._set_update_status(str(exc))
            if open_settings:
                try:
                    open_install_permission_settings()
                except Exception as settings_error:
                    self._popup("Install permission required", f"{exc}\n\n{settings_error}")
            else:
                self._show_install_permission_popup()
            return False
        except Exception as exc:
            self._set_update_status("Could not open Android's update installer: " + str(exc)[:180])
            self._popup("Update installer error", str(exc))
            return False

    def _show_install_permission_popup(self):
        if self._install_permission_popup is not None:
            try:
                if self._install_permission_popup.parent is not None:
                    return
            except Exception:
                pass
        body = BoxLayout(orientation="vertical", padding=dp(14), spacing=dp(10))
        body.add_widget(ui_label(
            "ANDROID HAS BLOCKED APP INSTALLS FROM CIAO TRACKER",
            size=sp(12), bold=True, height=dp(45), color=ORANGE))
        body.add_widget(ui_label(
            "Open Android's app-specific settings and turn on 'Allow from this source'. "
            "Return to Ciao Tracker afterward; it will verify the APK and continue the installation.",
            size=sp(10), color=TEXT, height=dp(95)))
        actions = GridLayout(cols=2, size_hint_y=None, height=dp(43), spacing=dp(8))
        popup = Popup(title="Allow Ciao Tracker updates", content=body,
                      size_hint=(0.92, None), height=dp(255), auto_dismiss=True)
        self._install_permission_popup = popup

        def open_settings(*_):
            try:
                open_install_permission_settings()
                popup.dismiss()
            except Exception as exc:
                self._popup("Could not open Android settings", str(exc))

        actions.add_widget(RoundedButton("CANCEL", lambda *_: popup.dismiss(),
                                         tone="quiet", height=dp(42), font_size=sp(9)))
        actions.add_widget(RoundedButton("OPEN SETTINGS", open_settings,
                                         tone="primary", height=dp(42), font_size=sp(9)))
        body.add_widget(actions)
        popup.open()

    def _refresh_signal_target_options(self):
        """Refresh the selector from current live connection state."""
        current_address = None
        if self.signal_target_spinner is not None:
            current_address = self._signal_target_map.get(self.signal_target_spinner.text)
        self._signal_target_map = {}
        for tracker in self.db.trackers():
            if tracker.get("connected") and not tracker.get("paused"):
                label = f"{tracker['name']}  •  {tracker['address'][-5:]}"
                self._signal_target_map[label] = tracker["address"]
        labels = list(self._signal_target_map.keys())
        if current_address and current_address in self._signal_target_map.values():
            initial = next(label for label, address in self._signal_target_map.items() if address == current_address)
        else:
            initial = labels[0] if labels else "No connected tracker — connect one first"
        self._signal_target_initial_text = initial
        if self.signal_target_spinner is not None:
            self.signal_target_spinner.values = labels
            self.signal_target_spinner.text = initial

    def _signal_capture_status_text(self):
        if self._active_signal_capture_id is not None:
            mode = self._active_signal_mode.upper()
            return f"CAPTURING {mode} PRESS — press the tracker now. Capture ends automatically."
        return "Ready. Capture each action separately; no tracker writes are sent."

    def _start_button_capture(self, mode, *_):
        if self._active_signal_capture_id is not None:
            self._popup("Capture already running", "Let the current signal capture finish before starting another one.")
            return
        self._refresh_signal_target_options()
        label = self.signal_target_spinner.text if self.signal_target_spinner is not None else ""
        address = self._signal_target_map.get(label)
        if not address:
            self._popup("No connected tracker", "Connect the tracker in the Trackers section, then return here and choose it.")
            return
        try:
            capture_id = self.db.start_button_capture(address, mode)
        except Exception as exc:
            self._popup("Could not start capture", str(exc))
            return
        self._active_signal_capture_id = capture_id
        self._active_signal_capture_address = address
        self._active_signal_capture_started = time.monotonic()
        self._active_signal_mode = mode
        if self.signal_capture_status is not None:
            self.signal_capture_status.text = self._signal_capture_status_text()
            self.signal_capture_status.color = ORANGE
        self._set_status(f"Capturing {mode} press signals for 10 seconds")
        self._signal_capture_timeout = Clock.schedule_once(
            lambda _dt, cid=capture_id: self._finish_button_capture(cid), 10.0
        )

    def _finish_button_capture(self, capture_id=None):
        if self._active_signal_capture_id is None:
            return
        if capture_id is not None and int(capture_id) != int(self._active_signal_capture_id):
            return
        active_id = self._active_signal_capture_id
        mode = self._active_signal_mode
        self.db.finish_button_capture(active_id)
        self._active_signal_capture_id = None
        self._active_signal_capture_address = None
        self._active_signal_capture_started = 0.0
        self._signal_capture_timeout = None
        events = self.db.button_capture_events(active_id)
        self._set_status(f"{mode.title()}-press capture finished: {len(events)} notifications")
        if self.current_tab == "Settings":
            self.show_tab("Settings")
        elif self.signal_capture_status is not None:
            self.signal_capture_status.text = f"Last capture saved: {len(events)} notification events. Return to Settings to compare."

    def _styled_input(self, value="", hint=""):
        return TextInput(
            text=str(value), hint_text=hint, multiline=False,
            size_hint_y=None, height=dp(40), font_size=sp(12),
            padding=(dp(10), dp(10)), foreground_color=TEXT,
            hint_text_color=MUTED, cursor_color=ACCENT,
            background_normal="", background_active="",
            background_color=PANEL_ALT,
        )

    def _low_battery_enabled(self):
        return self.db.setting("low_battery_alerts", "on").lower() == "on"

    def _low_battery_toggle_text(self):
        return "ALERTS ON" if self._low_battery_enabled() else "ALERTS OFF"

    def _toggle_low_battery(self, *_):
        value = "off" if self._low_battery_enabled() else "on"
        self.db.set_setting("low_battery_alerts", value)
        self.low_battery_toggle.text = self._low_battery_toggle_text()
        self.low_battery_toggle.tone = "success" if value == "on" else "secondary"
        self.low_battery_toggle._base = self.low_battery_toggle._tone_colors[self.low_battery_toggle.tone]
        self.low_battery_toggle._redraw()
        try:
            self.ble.set_battery_alerts(int(self.db.setting("low_battery_threshold", "20")), value == "on")
        except Exception:
            pass
        self._set_status("Low-battery alerts " + value)

    def _save_battery_settings(self, *_):
        try:
            threshold = int(self.battery_threshold_input.text.strip())
            if not 1 <= threshold <= 50:
                raise ValueError("Choose a threshold from 1% to 50%.")
            self.db.set_setting("low_battery_threshold", threshold)
            try:
                self.ble.set_battery_alerts(threshold, self._low_battery_enabled())
            except Exception:
                pass
            self._set_status(f"Low-battery warning set to {threshold}%")
            self._popup("Battery settings saved", f"You'll be warned when a tracker reaches {threshold}% or lower.")
            self.show_tab("Settings")
        except Exception as exc:
            self._popup("Invalid battery threshold", str(exc))

    def _handle_battery_reading(self, address, battery):
        try:
            threshold = int(self.db.setting("low_battery_threshold", "20"))
            enabled = self._low_battery_enabled()
            should_alert = self.db.process_battery_reading(address, battery, threshold, enabled)
            if should_alert:
                tracker = self.db.get_tracker(address)
                name = tracker["name"] if tracker else "Your tracker"
                Clock.schedule_once(lambda _dt: self._show_low_battery_alert(name, int(battery), threshold), 0)
            if self.current_tab == "Trackers":
                self._rebuild_current_tab()
        except Exception as exc:
            self._set_status(f"Battery update issue: {exc}")

    def _show_low_battery_alert(self, name, battery, threshold):
        self._set_status(f"Low battery: {name} ({battery}%)")
        # The Android foreground service posts this notification even when the Activity is closed.
        body = BoxLayout(orientation="vertical", padding=dp(16), spacing=dp(10))
        body.add_widget(ui_label("TRACKER BATTERY IS LOW", size=sp(14), bold=True,
                                 color=(1, 0.62, 0.48, 1), height=dp(30)))
        body.add_widget(ui_label(f"{name} has {battery}% battery remaining.\nReplace or recharge its battery soon.",
                                 size=sp(12), color=TEXT, height=dp(72)))
        popup = Popup(title="Low battery warning", content=body, size_hint=(0.86, None),
                      height=dp(225), auto_dismiss=True)
        body.add_widget(RoundedButton("GOT IT", lambda *_: popup.dismiss(), tone="primary", height=dp(42)))
        popup.open()

    def _rebuild_current_tab(self):
        # Refresh visible readings without touching connection state or BLE worker state.
        self.show_tab(self.current_tab)

    def _service_setting_enabled(self, key: str, default: str = "on") -> bool:
        return self.db.setting(key, default).lower() == "on"

    def _start_service_on_boot(self) -> bool:
        return self._service_setting_enabled("start_service_at_boot", "off")

    def _keep_background_monitoring(self) -> bool:
        return self._service_setting_enabled("keep_monitoring_after_close", "on")

    def _connection_alerts_enabled(self) -> bool:
        return self._service_setting_enabled("connection_notifications", "on")

    def _startup_service_text(self):
        return "START AT PHONE BOOT: " + ("ON" if self._start_service_on_boot() else "OFF")

    def _background_keep_text(self):
        return "KEEP SERVICE AFTER CLOSE: " + ("ON" if self._keep_background_monitoring() else "OFF")

    def _connection_alerts_text(self):
        return "CONNECTION ALERTS: " + ("ON" if self._connection_alerts_enabled() else "OFF")

    def _reconnect_mode_text(self):
        mode = self.db.setting("reconnect_mode", "balanced").lower()
        return "RECONNECT: " + ("FAST" if mode == "fast" else "BALANCED")

    def _battery_poll_text(self):
        minutes = int(self.db.setting("battery_poll_minutes", "30"))
        return f"BATTERY CHECK: {minutes} MIN"

    def _apply_service_settings(self, refresh_running=True):
        if not self.is_android or not hasattr(self.ble, "set_service_options"):
            return False
        try:
            return self.ble.set_service_options(
                start_at_boot=self._start_service_on_boot(),
                keep_background=self._keep_background_monitoring(),
                connection_alerts=self._connection_alerts_enabled(),
                reconnect_mode=self.db.setting("reconnect_mode", "balanced"),
                battery_poll_minutes=int(self.db.setting("battery_poll_minutes", "30")),
                auto_update_checks=self._auto_update_enabled(),
            )
        except Exception:
            logging.exception("Could not save background service preferences")
            return False

    @staticmethod
    def _restyle_option_button(button, enabled):
        if button is None:
            return
        button.tone = "success" if enabled else "secondary"
        button._base = button._tone_colors[button.tone]
        button._redraw()

    def _refresh_service_option_buttons(self):
        options = (
            (getattr(self, "startup_service_toggle", None), self._startup_service_text(),
             self._start_service_on_boot()),
            (getattr(self, "background_keep_toggle", None), self._background_keep_text(),
             self._keep_background_monitoring()),
            (getattr(self, "connection_alerts_toggle", None), self._connection_alerts_text(),
             self._connection_alerts_enabled()),
            (getattr(self, "reconnect_mode_toggle", None), self._reconnect_mode_text(),
             self.db.setting("reconnect_mode", "balanced").lower() == "fast"),
            (getattr(self, "battery_poll_toggle", None), self._battery_poll_text(), False),
        )
        for button, label, enabled in options:
            if button is not None:
                button.text = label
                self._restyle_option_button(button, enabled)

    def _toggle_service_option(self, key, current, enabled_message, disabled_message):
        enabled = not current()
        self.db.set_setting(key, "on" if enabled else "off")
        self._apply_service_settings()
        self._refresh_service_option_buttons()
        self._set_status(enabled_message if enabled else disabled_message)

    def _toggle_start_service_on_boot(self, *_):
        self._toggle_service_option(
            "start_service_at_boot", self._start_service_on_boot,
            "Ciao Tracker will restore saved trackers after phone startup.",
            "Automatic service startup after phone restart is disabled.",
        )

    def _toggle_keep_background(self, *_):
        self._toggle_service_option(
            "keep_monitoring_after_close", self._keep_background_monitoring,
            "Monitoring will continue when you swipe the app away.",
            "Monitoring will stop when you swipe the app away; opening Ciao Tracker resumes saved trackers.",
        )

    def _toggle_connection_alerts(self, *_):
        self._toggle_service_option(
            "connection_notifications", self._connection_alerts_enabled,
            "Tracker connect/disconnect notifications enabled.",
            "Tracker connect/disconnect notifications disabled.",
        )

    def _cycle_reconnect_mode(self, *_):
        current = self.db.setting("reconnect_mode", "balanced").lower()
        new_mode = "fast" if current != "fast" else "balanced"
        self.db.set_setting("reconnect_mode", new_mode)
        self._apply_service_settings()
        self._refresh_service_option_buttons()
        self._set_status("Reconnect mode: " + new_mode)

    def _cycle_battery_poll(self, *_):
        try:
            current = int(self.db.setting("battery_poll_minutes", "30"))
        except (TypeError, ValueError):
            current = 30
        new_minutes = {15: 30, 30: 60, 60: 15}.get(current, 30)
        self.db.set_setting("battery_poll_minutes", new_minutes)
        self._apply_service_settings()
        self._refresh_service_option_buttons()
        self._set_status(f"Background battery checks every {new_minutes} minutes")

    def _show_feature_suggestion(self, *_):
        body = BoxLayout(orientation="vertical", padding=dp(14), spacing=dp(9))
        body.add_widget(ui_label("SHARE AN IDEA", size=sp(14), bold=True, height=dp(28)))
        title_input = TextInput(
            hint_text="Short idea title", multiline=False, size_hint_y=None,
            height=dp(44), font_size=sp(12), foreground_color=TEXT,
            hint_text_color=MUTED, cursor_color=ACCENT,
            background_normal="", background_active="",
            background_color=PANEL_ALT, padding=(dp(10), dp(10)),
        )
        detail_input = TextInput(
            hint_text="Describe the feature and what it would improve…",
            multiline=True, size_hint_y=1, font_size=sp(12),
            foreground_color=TEXT, hint_text_color=MUTED, cursor_color=ACCENT,
            background_normal="", background_active="",
            background_color=PANEL_ALT, padding=(dp(10), dp(10)),
        )
        body.add_widget(title_input)
        body.add_widget(detail_input)
        popup = Popup(title="Suggest a feature", content=body,
                      size_hint=(0.94, 0.74), auto_dismiss=True)
        actions = GridLayout(cols=2, size_hint_y=None, height=dp(43), spacing=dp(8))

        def open_github(*_):
            try:
                url = build_feature_suggestion_url(title_input.text, detail_input.text)
                open_release_url(url)
                popup.dismiss()
                self._set_status("Feature idea opened in GitHub. Review it and press Submit new issue to save it.")
            except Exception as exc:
                self._popup("Feature idea not submitted", str(exc))

        actions.add_widget(RoundedButton("CANCEL", lambda *_: popup.dismiss(),
                                         tone="quiet", height=dp(42), font_size=sp(9)))
        actions.add_widget(RoundedButton("CONTINUE TO GITHUB", open_github,
                                         tone="primary", height=dp(42), font_size=sp(9)))
        body.add_widget(actions)
        popup.open()

    def _gps_autostart_text(self):
        enabled = self.db.setting("gps_auto_start", "off").lower() == "on"
        return "AUTO-START GPS: " + ("ON" if enabled else "OFF")

    def _toggle_gps_auto_start(self, *_):
        enabled = self.db.setting("gps_auto_start", "off").lower() != "on"
        self.db.set_setting("gps_auto_start", "on" if enabled else "off")
        button = getattr(self, "gps_autostart_toggle", None)
        if button is not None:
            button.text = self._gps_autostart_text()
            button.tone = "success" if enabled else "secondary"
            button._base = button._tone_colors[button.tone]
            button._redraw()
        self._set_status("GPS will " + ("start when the app opens" if enabled else "only start when you press START GPS"))
        if enabled and not self.gps.running:
            self._start_gps()

    def _auto_start_saved_gps(self, _dt):
        if self.db.setting("gps_auto_start", "off").lower() == "on":
            self._start_gps()

    def _start_gps(self, *_):
        def begin(granted=True):
            if not granted:
                self.gps_status = "Location permission not granted"
                self._set_status(self.gps_status)
                if self.current_tab == "Settings":
                    self.show_tab("Settings")
                return
            started = self.gps.start()
            self._set_status("Starting phone GPS…" if started else "Phone GPS could not be started.")
        if self.is_android:
            ensure_android_permissions("location", begin)
        else:
            begin(True)

    def _stop_gps(self, *_):
        self.gps.stop()
        self._set_status("GPS stopped")

    def _save_manual_location(self, *_):
        try:
            lat, lon = float(self.lat_input.text), float(self.lon_input.text)
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError("Coordinates are outside valid latitude/longitude ranges.")
            from ciao_tracker.location import normalize_location
            data = normalize_location(lat, lon, source="manual", provider="manual test coordinate")
            self._apply_location(data)
            self._popup("Location saved", "This test coordinate is marked as manual and will not be confused with a live GPS fix.")
        except Exception as exc:
            self._popup("Invalid coordinate", str(exc))

    def _toggle_dnd(self, *_):
        current = self.db.setting("do_not_disturb", "off")
        value = "off" if current == "on" else "on"
        self.db.set_setting("do_not_disturb", value)
        self.show_tab("Settings")

    def _toggle_find_phone(self, *_):
        value = "off" if self.db.setting("find_phone_alerts", "on").lower() == "on" else "on"
        self.db.set_setting("find_phone_alerts", value)
        try:
            self.ble.set_find_phone_enabled(value == "on")
        except Exception:
            pass
        if self.find_phone_toggle is not None:
            self.find_phone_toggle.text = "FIND MY PHONE ALERTS: " + value.upper()
            self.find_phone_toggle.tone = "success" if value == "on" else "secondary"
            self.find_phone_toggle._base = self.find_phone_toggle._tone_colors[self.find_phone_toggle.tone]
            self.find_phone_toggle._redraw()
        self._set_status("Find My Phone alerts " + value)

    def _save_preferences(self, *_):
        try:
            radius = max(5, min(5000, int(self.radius_input.text or "50")))
            accuracy = max(10, min(2000, int(self.max_accuracy_input.text or "200")))
            self.db.set_setting("location_radius_m", radius)
            self.db.set_setting("location_max_accuracy_m", accuracy)
            self.gps.max_accuracy_m = float(accuracy)
            self._popup(
                "Saved",
                f"New sighting movement threshold: {radius} m. "
                f"GPS fixes weaker than ±{accuracy} m will be ignored.",
            )
        except Exception as exc:
            self._popup("Invalid setting", str(exc))

    def _load_last_location(self):
        try:
            lat = self.db.setting("last_latitude", "")
            lon = self.db.setting("last_longitude", "")
            acc = self.db.setting("last_accuracy", "")
            if lat and lon:
                return {
                    "latitude": float(lat),
                    "longitude": float(lon),
                    "accuracy_m": float(acc) if acc != "" else None,
                    "timestamp": self.db.setting("last_location_timestamp", ""),
                    "source": self.db.setting("last_location_source", "gps"),
                    "provider": self.db.setting("last_location_provider", "") or None,
                    "altitude_m": float(self.db.setting("last_location_altitude", "")) if self.db.setting("last_location_altitude", "") else None,
                    "speed_mps": float(self.db.setting("last_location_speed", "")) if self.db.setting("last_location_speed", "") else None,
                }
        except Exception:
            pass
        return None

    def _location_summary(self, location):
        if not location:
            return "No phone GPS fix yet. Start GPS in Settings."
        source = str(location.get("source") or "gps")
        if source == "gps":
            age = location_age_seconds(location)
            if age > 300:
                return "Last phone GPS fix is stale. Start GPS to refresh it; stale positions are not attached to new sightings."
        accuracy = location.get("accuracy_m")
        accuracy_text = f"±{accuracy:.0f} m" if accuracy is not None else "accuracy unknown"
        source_text = "Manual test location" if source == "manual" else "Phone GPS"
        age = location_age_seconds(location)
        age_text = "current" if age < 60 else f"{int(age // 60)} min old" if age < 3600 else f"{int(age // 3600)} hr old"
        return (
            f"{source_text}: {location['latitude']:.6f}, {location['longitude']:.6f} • "
            f"{accuracy_text} • {age_text}"
        )

    def _apply_location(self, data):
        if not data:
            return
        self.last_location = dict(data)
        self.db.set_setting("last_latitude", data["latitude"])
        self.db.set_setting("last_longitude", data["longitude"])
        self.db.set_setting("last_accuracy", data.get("accuracy_m") if data.get("accuracy_m") is not None else "")
        self.db.set_setting("last_location_timestamp", data.get("timestamp") or datetime.now().astimezone().isoformat())
        self.db.set_setting("last_location_source", data.get("source") or "gps")
        self.db.set_setting("last_location_provider", data.get("provider") or "")
        self.db.set_setting("last_location_altitude", data.get("altitude_m") if data.get("altitude_m") is not None else "")
        self.db.set_setting("last_location_speed", data.get("speed_mps") if data.get("speed_mps") is not None else "")
        self.gps_status = self._location_summary(self.last_location)
        gps_label = getattr(self, "gps_status_label", None)
        if gps_label is not None:
            gps_label.text = self.gps_status
        if self.map_location_label is not None:
            self.map_location_label.text = self._location_summary(self.last_location)
        if self.map_widget is not None:
            try:
                self._set_phone_map_marker(self.last_location)
                # Keep the phone marker live without pulling the map away from
                # a tracker that the user explicitly selected below the map.
                if getattr(self, "_map_focus_mode", "phone") == "phone":
                    self.map_widget.center_on(data["latitude"], data["longitude"])
            except Exception:
                logging.exception("Could not update the phone marker on the map")

    def _gps_update_from_thread(self, data):
        Clock.schedule_once(lambda _dt: self._apply_location(data), 0)

    def _gps_status_from_thread(self, message):
        Clock.schedule_once(lambda _dt: self._update_gps_status(message), 0)

    def _update_gps_status(self, message):
        self.gps_status = str(message)
        label = getattr(self, "gps_status_label", None)
        if label is not None:
            label.text = self.gps_status
        self._set_status(self.gps_status)

    def _ble_event_from_thread(self, event):
        # BLE callbacks may arrive on Java/worker threads. Kivy widgets are only
        # touched on its UI thread, and each event is isolated from the app loop.
        try:
            Clock.schedule_once(lambda _dt: self._process_ble_event_safely(event), 0)
        except Exception:
            logging.exception("Could not schedule Bluetooth event")

    def _process_ble_event_safely(self, event):
        try:
            self._process_ble_event(event)
        except Exception as exc:
            logging.exception("Bluetooth event processing failed: %r", event)
            event_type = str((event or {}).get("type") or "unknown")
            if event_type.startswith("scan_"):
                self._scan_active = False
            self._connection_notice = (
                "Bluetooth event error. Ciao Tracker is still running; try Nearby Scan again. "
                f"Details: {str(exc)[:120]}"
            )
            self._set_status("Bluetooth event could not be processed")
            if self.current_tab == "Trackers":
                try:
                    self.show_tab("Trackers")
                except Exception:
                    logging.exception("Could not refresh tracker screen after BLE error")

    def _refresh_scan_results_page(self, _dt):
        self._scan_ui_refresh_pending = False
        if self.current_tab != "Trackers" or not self._scan_active:
            return
        # Remove stale discoveries so the list reflects devices still nearby.
        now = time.monotonic()
        self.scan_results = {
            address: item for address, item in self.scan_results.items()
            if now - item.get("_seen_monotonic", now) <= 25.0
        }
        self.show_tab("Trackers")

    def _process_ble_event(self, event):
        kind = event.get("type")
        address = event.get("address")
        if kind == "scan_device":
            now = time.monotonic()
            previous = self.scan_results.get(address, {})
            self.scan_results[address] = {
                "name": event.get("name") or previous.get("name"),
                "rssi": event.get("rssi"),
                "_seen_monotonic": now,
            }
            # Keep the nearby list bounded on busy BLE environments.
            if len(self.scan_results) > 40:
                weakest = sorted(
                    self.scan_results.items(),
                    key=lambda pair: (
                        pair[1].get("rssi") if pair[1].get("rssi") is not None else -999,
                        pair[1].get("_seen_monotonic", 0),
                    ),
                )[:len(self.scan_results) - 40]
                for stale_address, _item in weakest:
                    self.scan_results.pop(stale_address, None)
            tracker = self.db.get_tracker(address)
            if tracker:
                self._record_detection(address, event.get("rssi"))
                self.db.update_reading(address, rssi=event.get("rssi"))
                self._maybe_auto_connect(address, reason="tracker detected")
            # Do not rebuild the whole screen for background discovery events.
            # During a manual scan, batch UI refreshes to avoid churn/crashes.
            if (self.current_tab == "Trackers" and self._scan_active
                    and not self._scan_ui_refresh_pending):
                self._scan_ui_refresh_pending = True
                Clock.schedule_once(self._refresh_scan_results_page, 1.0)
        elif kind == "connected":
            self._connecting_addresses.discard(str(address).strip().casefold())
            self.db.set_connected(address, True)
            self._connection_notice = "Connected. The tracker is now being monitored."
            self._set_status(f"Connected: {address}")
            self._record_detection(address, None)
            if self.current_tab in {"Trackers", "Settings"}:
                self.show_tab(self.current_tab)
        elif kind == "disconnected":
            self._connecting_addresses.discard(str(address).strip().casefold())
            self._ringing_addresses.discard(address)
            self.db.set_connected(address, False)
            self._connection_notice = "Tracker disconnected. Android will retry automatically while background monitoring is active." if self.is_android else "Tracker disconnected."
            self._set_status(f"Disconnected: {address}")
            if self.current_tab in {"Trackers", "Settings"}:
                self.show_tab(self.current_tab)
        elif kind == "characteristic":
            value = event.get("value", b"")
            uuid = event.get("uuid", "")
            if is_battery_notification(uuid, event.get("service_uuid")) and len(value) == 1 and 0 <= int(value[0]) <= 100:
                if self.is_android:
                    self.db.sync_battery_reading(address, int(value[0]),
                                                 int(self.db.setting("low_battery_threshold", "20")))
                else:
                    self._handle_battery_reading(address, int(value[0]))
            else:
                tx_power = None
                if uuid == TX_POWER_UUID and value:
                    tx_power = int.from_bytes(value[:1], byteorder="little", signed=True)
                self.db.update_reading(address, tx_power=tx_power)
            if event.get("operation") == "read" and value:
                try:
                    self.db.record_gatt_read(address, event.get("service_uuid"), uuid, value)
                except Exception:
                    pass
            self._set_status(f"Read {uuid[-8:]} from {address}")
            if self.current_tab == "Trackers":
                self.show_tab("Trackers")
        elif kind == "notification":
            value = bytes(event.get("value", b""))
            uuid = str(event.get("uuid", "unknown")).lower()
            service_uuid = event.get("service_uuid")
            try:
                self.db.record_notification(address, uuid, value, service_uuid=service_uuid)
            except Exception:
                return

            # Button and battery data are separate streams. FFE1 is the only
            # confirmed button characteristic; 2A19 is Battery Level only.
            capturing_this_tracker = (
                self._active_signal_capture_id is not None
                and address == self._active_signal_capture_address
            )
            if capturing_this_tracker:
                elapsed_ms = int((time.monotonic() - self._active_signal_capture_started) * 1000)
                try:
                    self.db.record_button_capture_event(
                        self._active_signal_capture_id, service_uuid, uuid, value, elapsed_ms
                    )
                except Exception as exc:
                    self._set_status(f"Signal capture save error: {exc}")

            if is_battery_notification(uuid, service_uuid) and len(value) == 1 and 0 <= value[0] <= 100:
                battery = int(value[0])
                if self.is_android:
                    # The native foreground service owns Android notifications and
                    # its battery-alert latch. Keep the visible SQLite reading in sync.
                    self.db.sync_battery_reading(
                        address, battery,
                        int(self.db.setting("low_battery_threshold", "20"))
                    )
                    if self.current_tab == "Trackers":
                        self.show_tab("Trackers")
                else:
                    self._handle_battery_reading(address, battery)

            if (not self.is_android and not capturing_this_tracker
                    and classify_button_notification(uuid) == "press"):
                for gesture in self._button_sequencer.feed(
                    address, uuid, value, service_uuid=service_uuid
                ):
                    self._dispatch_button_gesture(gesture)
            self._set_status(f"BLE signal: {short_uuid(uuid)}  [{value.hex(' ').upper() or 'empty'}]")
            if self.current_tab == "Settings" and not capturing_this_tracker:
                self.show_tab("Settings")
        elif kind == "button_signal":
            value = bytes(event.get("value", b""))
            self._handle_button_signal(address, event.get("action"), event.get("uuid", ""), value)
        elif kind == "find_phone_started":
            if self.db.setting("find_phone_alerts", "on").lower() == "on":
                tracker = self.db.get_tracker(address) or {}
                self._start_find_phone_alert(tracker.get("name") or address or "Your tracker", native=True)
        elif kind == "find_phone_stopped":
            if self._find_phone_alarm_active:
                self._stop_find_phone_alert(_from_service=True)
        elif kind == "low_battery_alert":
            battery = int(event.get("battery", 0))
            threshold = int(event.get("threshold", 20))
            should_show = self.db.process_battery_reading(
                address, battery, threshold,
                self.db.setting("low_battery_alerts", "on").lower() == "on")
            if should_show:
                tracker = self.db.get_tracker(address) or {}
                name = tracker.get("name") or address or "Your tracker"
                self._show_low_battery_alert(name, battery, threshold)
        elif kind == "scan_started":
            self._scan_active = True
            self._set_status("Scanning…")
        elif kind == "scan_finished":
            self._scan_active = False
            self._set_status(f"Scan complete: {len(self.scan_results)} devices seen")
            if self.current_tab == "Trackers":
                self.show_tab("Trackers")
        elif kind == "services":
            self._set_status(f"GATT inspected: {len(event.get('characteristics', []))} characteristics")
        elif kind in {"error", "connect_error", "connect_timeout", "read_error", "ring_error"}:
            message = event.get("message", "Bluetooth issue")
            if kind == "ring_error" and address:
                self._ringing_addresses.discard(address)
            if address:
                self._connecting_addresses.discard(str(address).strip().casefold())
            self._connection_notice = str(message)
            self._set_status(message)
            if self.current_tab == "Trackers":
                self.show_tab("Trackers")
        elif kind == "ring_started":
            if address:
                self._ringing_addresses.add(address)
            self._set_status("Tracker is ringing. Use STOP RING on its card to cancel.")
            if self.current_tab == "Trackers":
                self.show_tab("Trackers")
        elif kind == "ring_stopped":
            if address:
                self._ringing_addresses.discard(address)
            self._set_status("Tracker alert stopped")
            if self.current_tab == "Trackers":
                self.show_tab("Trackers")
        elif kind == "subscribed":
            self._set_status(f"Listening to {short_uuid(event.get('uuid', ''))}")
        elif kind == "service_poll_error":
            # The native service may not be initialized yet; don't interrupt the UI.
            pass

    def _flush_button_sequences(self, _dt):
        """Resolve pending pending FFE1 events after the double-press window."""
        if self.is_android:
            return
        for gesture in self._button_sequencer.flush():
            self._dispatch_button_gesture(gesture)

    def _dispatch_button_gesture(self, gesture):
        self._handle_button_signal(
            gesture.get("address", ""),
            gesture.get("action"),
            gesture.get("uuid", SINGLE_PRESS_UUID),
            gesture.get("value", b""),
        )

    def _handle_button_signal(self, address, action, characteristic_uuid, payload):
        """Dispatch the tracker button event without sending BLE vendor writes."""
        now = time.monotonic()
        key = (address, action)
        # Gesture recognition already deduplicates the FFE1 stream. This tiny
        # guard only filters accidental duplicate dispatches from platform callbacks.
        debounce = 0.12 if action == "single" else 0.35
        if now - self._last_button_event_at.get(key, 0.0) < debounce:
            return
        self._last_button_event_at[key] = now
        tracker = self.db.get_tracker(address) or {}
        name = tracker.get("name") or address
        payload_text = bytes(payload).hex(" ").upper() or "empty"

        if action == "single":
            if self.current_tab == "Camera" and self._remote_shutter_enabled():
                self._set_status("Single press detected — taking picture")
                self._capture_photo(remote=True)
            else:
                self._set_status(
                    f"Single press from {name} (FFE1). Open Camera and enable Wireless Shutter to take a picture."
                )
        elif action == "double":
            if self.db.setting("find_phone_alerts", "on").lower() != "on":
                self._set_status("Double press detected (two FFE1 events), but Find My Phone alerts are disabled")
                return
            self._set_status(f"Double press detected from {name} — Find My Phone alert starting")
            if self.is_android:
                # The native foreground service already starts the looping sound,
                # vibration and actionable notification before Python receives the
                # event. Wait for its find_phone_started event to show the UI.
                return
            self._start_find_phone_alert(name, payload_text)

    def _start_find_phone_alert(self, tracker_name, payload_text="", native=False):
        if self._find_phone_alarm_active:
            self._set_status("Find My Phone alert is already active")
            return
        self._find_phone_alarm_active = True
        self._find_phone_alarm_popup = None
        self._find_phone_sound = None

        body = BoxLayout(orientation="vertical", padding=dp(18), spacing=dp(12))
        body.add_widget(ui_label("YOUR PHONE IS BEING LOCATED", size=sp(16), bold=True,
                                 color=(1, 0.72, 0.35, 1), height=dp(35), halign="center"))
        body.add_widget(ui_label(
            f"A double press from {tracker_name} started this alert.\n\n"
            "Your phone will keep sounding and vibrating until you acknowledge it.",
            size=sp(12), color=TEXT, height=dp(100), halign="center"))
        popup = Popup(title="FIND MY PHONE", content=body, size_hint=(0.88, None),
                      height=dp(285), auto_dismiss=False)
        self._find_phone_alarm_popup = popup
        body.add_widget(RoundedButton(
            "I FOUND MY PHONE — STOP ALERT", self._stop_find_phone_alert,
            tone="success", height=dp(48), font_size=sp(10)))

        # Android's foreground service already owns the repeating alarm, vibration
        # and actionable system notification. The Kivy popup is only its visible
        # in-app acknowledgement surface. The Android service owns the alert sound.
        if not native:
            try:
                from plyer import notification
                notification.notify(
                    title="Ciao Tracker — Find My Phone",
                    message=f"A double press from {tracker_name} is looking for this phone.",
                    app_name="Ciao Tracker", timeout=8,
                )
            except Exception:
                pass
            try:
                from kivy.core.audio import SoundLoader
                sound_path = Path(__file__).resolve().parent / "assets" / "find_phone_alert.wav"
                if sound_path.exists():
                    self._find_phone_sound = SoundLoader.load(str(sound_path))
                    if self._find_phone_sound is not None:
                        self._find_phone_sound.volume = 1.0
                        self._find_phone_sound.loop = True
                        self._find_phone_sound.play()
            except Exception:
                self._find_phone_sound = None

        popup.open()
        self._find_phone_alarm_event = Clock.schedule_interval(self._find_phone_alert_tick, 1.25)
        self._find_phone_alert_tick(0)

    def _find_phone_alert_tick(self, _dt):
        if not self._find_phone_alarm_active:
            return False
        if self.is_android:
            # Repeating vibration is owned by the native foreground service so it
            # continues even while Python/Kivy is paused.
            pass
        return True

    def _stop_find_phone_alert(self, *_, _from_service=False):
        if self.is_android and not _from_service:
            try:
                self.ble.stop_find_phone_alert()
            except Exception:
                pass
        if not self._find_phone_alarm_active:
            return
        self._find_phone_alarm_active = False
        if self._find_phone_alarm_event is not None:
            try:
                self._find_phone_alarm_event.cancel()
            except Exception:
                Clock.unschedule(self._find_phone_alert_tick)
            self._find_phone_alarm_event = None
        if self._find_phone_sound is not None:
            try:
                self._find_phone_sound.stop()
            except Exception:
                pass
            self._find_phone_sound = None
        if os.environ.get("ANDROID_ARGUMENT"):
            try:
                from plyer import vibrator
                vibrator.cancel()
            except Exception:
                pass
        popup = self._find_phone_alarm_popup
        self._find_phone_alarm_popup = None
        if popup is not None:
            try:
                popup.dismiss()
            except Exception:
                pass
        self._set_status("Find My Phone alert acknowledged")

    def _record_detection(self, address, rssi):
        """Store useful phone-location sightings without stale fixes or scan spam."""
        try:
            location = self.last_location or {}
            accuracy_limit = float(self.db.setting("location_max_accuracy_m", "200"))
            usable = location_is_usable(
                location, max_age_s=300, max_accuracy_m=accuracy_limit
            )
            sighting_location = location if usable else None
            radius = max(5.0, min(5000.0, float(self.db.setting("location_radius_m", "50"))))
            previous = self.db.latest_sighting(address)
            if not should_record_sighting(
                previous, sighting_location, min_interval_s=120,
                no_location_interval_s=300, radius_m=radius,
            ):
                return

            if usable:
                latitude = location.get("latitude")
                longitude = location.get("longitude")
                accuracy = location.get("accuracy_m")
                source = location.get("source", "gps")
                provider = location.get("provider")
                fix_timestamp = location.get("timestamp")
                altitude = location.get("altitude_m")
                speed = location.get("speed_mps")
            else:
                latitude = longitude = accuracy = altitude = speed = None
                provider = None
                fix_timestamp = None
                source = "no_fix"

            self.db.record_sighting(
                address, latitude, longitude, accuracy, rssi,
                source=source, provider=provider, fix_timestamp=fix_timestamp,
                altitude_m=altitude, speed_mps=speed,
            )
            self._last_sighting_time[address] = time.monotonic()
            if self.map_widget is not None and usable and MAPVIEW_AVAILABLE:
                try:
                    tracker = self.db.get_tracker(address) or {}
                    self._set_map_marker(
                        address, latitude, longitude,
                        tracker.get("name") or "Tracker",
                    )
                except Exception:
                    logging.exception("Could not refresh labeled map pin for %s", address)
        except Exception as exc:
            self._set_status(f"Could not save location sighting: {exc}")

    def _styled_popup(self, title, message, *, button_text="CLOSE", tone="primary"):
        body = BoxLayout(orientation="vertical", spacing=dp(12), padding=dp(16))
        body.add_widget(ui_label(message, size=sp(12), color=TEXT, height=dp(105)))
        popup = Popup(title=title, content=body, size_hint=(0.88, None), height=dp(235), auto_dismiss=True)
        body.add_widget(RoundedButton(button_text, lambda *_: popup.dismiss(), tone=tone, height=dp(42)))
        popup.open()
        return popup

    def _popup(self, title, message):
        # Avoid stacking a pile of identical Bluetooth errors when a scan is noisy.
        if self._active_popup is not None:
            try:
                self._active_popup.dismiss()
            except Exception:
                pass
        self._active_popup = self._styled_popup(title, message)

    def show_tutorial(self, *_args, first_run=False):
        if self._tutorial_popup is not None:
            try:
                self._tutorial_popup.dismiss()
            except Exception:
                pass
        self._tutorial_index = 0
        body = BoxLayout(orientation="vertical", padding=dp(16), spacing=dp(11))
        step_label = ui_label("", size=sp(10), color=ACCENT, bold=True, height=dp(22))
        title_label = ui_label("", size=sp(17), bold=True, height=dp(45))
        text_label = ui_label("", size=sp(12), color=TEXT, height=dp(160), valign="top")
        progress_label = ui_label("", size=sp(9), color=MUTED, height=dp(19))
        body.add_widget(step_label)
        body.add_widget(title_label)
        body.add_widget(text_label)
        body.add_widget(progress_label)
        buttons = GridLayout(cols=3, size_hint_y=None, height=dp(43), spacing=dp(7))
        popup = Popup(title="Getting started", content=body, size_hint=(0.92, None),
                      height=dp(400), auto_dismiss=False)
        self._tutorial_popup = popup

        def render():
            index = self._tutorial_index
            heading, copy = TUTORIAL_STEPS[index]
            step_label.text = f"GUIDE  /  STEP {index + 1} OF {len(TUTORIAL_STEPS)}"
            title_label.text = heading
            text_label.text = copy
            progress_label.text = "● " * (index + 1) + "○ " * (len(TUTORIAL_STEPS) - index - 1)
            buttons.clear_widgets()
            buttons.add_widget(RoundedButton("BACK", previous, tone="secondary", height=dp(41), font_size=sp(9), disabled=index == 0))
            if index < len(TUTORIAL_STEPS) - 1:
                buttons.add_widget(RoundedButton("NEXT", next_step, tone="primary", height=dp(41), font_size=sp(9)))
                buttons.add_widget(RoundedButton("SKIP", finish, tone="quiet", height=dp(41), font_size=sp(9)))
            else:
                buttons.add_widget(RoundedButton("DONE", finish, tone="success", height=dp(41), font_size=sp(9)))
                buttons.add_widget(RoundedButton("CLOSE", finish, tone="quiet", height=dp(41), font_size=sp(9)))

        def previous(*_):
            self._tutorial_index = max(0, self._tutorial_index - 1)
            render()

        def next_step(*_):
            self._tutorial_index = min(len(TUTORIAL_STEPS) - 1, self._tutorial_index + 1)
            render()

        def finish(*_):
            self.db.set_setting("tutorial_completed", "yes")
            popup.dismiss()
            self._tutorial_popup = None

        body.add_widget(buttons)
        render()
        popup.open()

    def on_pause(self):
        # Android's native foreground service owns connected GATT links and Find
        # My Phone alerting while Kivy is paused. Keep the Python Activity resumable.
        return True

    def on_resume(self):
        try:
            if self.is_android:
                self.ble.resume()
                self._consume_update_install_request()
                if self._pending_update_installer_uri:
                    Clock.schedule_once(
                        lambda _dt: self._attempt_pending_update_install(open_settings=False),
                        0.55,
                    )
        except Exception:
            logging.exception("Could not resume Android update request")
        try:
            self._startup_auto_update_check(0)
        except Exception:
            pass
        return True

    def _consume_update_install_request(self):
        consume = getattr(self.ble, "consume_pending_update_install", None)
        if not callable(consume):
            return
        request = consume()
        if not request:
            return
        self._latest_release_version = request.get("version") or self._latest_release_version
        self._latest_apk_url = request.get("url") or None
        self._latest_apk_name = request.get("apk_name") or None
        self._latest_release_page_url = request.get("release_url") or request.get("url")
        self._latest_release_url = self._latest_apk_url or self._latest_release_page_url
        self._set_update_status("Starting the update you selected from the notification…")
        Clock.schedule_once(self._open_github_update, 0.4)

    def _disconnect_all_trackers(self, *_):
        try:
            self._auto_connect_suspended.update(t["address"] for t in self.db.trackers())
            self._sync_auto_connect_targets()
            if hasattr(self.ble, "disconnect_all"):
                self.ble.disconnect_all()
            else:
                for tracker in self.db.trackers():
                    if tracker["connected"]:
                        self.ble.disconnect(tracker["address"])
            for tracker in self.db.trackers():
                self.db.set_connected(tracker["address"], False)
            self._connecting_addresses.clear()
            self._connection_notice = "All tracker connections stopped. Automatic reconnect is suspended until you connect or resume a tracker."
            self._set_status("Background tracker monitoring stopped")
            self.show_tab("Trackers")
        except Exception as exc:
            self._connection_notice = str(exc)
            self.show_tab("Trackers")

    def on_stop(self):
        try:
            if getattr(self, "_auto_update_interval_event", None) is not None:
                self._auto_update_interval_event.cancel()
        except Exception:
            pass
        try:
            if self._button_sequence_event is not None:
                self._button_sequence_event.cancel()
            self._button_sequencer.clear()
        except Exception:
            pass
        if not self.is_android:
            try:
                self._stop_find_phone_alert()
            except Exception:
                pass
        try:
            self.gps.stop()
        except Exception:
            pass
        try:
            if self.is_android:
                # Detach the UI event poller only. The Java foreground service
                # retains desired tracker connections and continues alerting.
                self.ble.shutdown()
            else:
                self.ble.shutdown()
        except Exception:
            pass


if __name__ == "__main__":
    CiaoTrackerApp().run()
