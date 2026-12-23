package com.ciaotracker.ble;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.bluetooth.BluetoothGattCharacteristic;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.media.AudioAttributes;
import android.media.AudioManager;
import android.media.MediaPlayer;
import android.media.RingtoneManager;
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.SystemClock;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.content.pm.ServiceInfo;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.content.pm.Signature;
import android.util.Base64;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.net.HttpURLConnection;
import java.net.URL;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;

/**
 * Owns the Android BLE GATT connections independently of the Kivy Activity.
 * A connectedDevice foreground service is used while at least one tracker is
 * selected for monitoring. The Python UI polls the event queue when visible;
 * Find My Phone sound/vibration/notification are handled here even while the
 * Activity is paused or not visible.
 */
public final class TrackerForegroundService extends Service {
    private static final String PREFS = "ciao_tracker_background";
    private static final String KEY_DESIRED = "desired_addresses";
    private static final String CHANNEL_MONITOR = "ciao_tracker_monitor";
    private static final String CHANNEL_ALARM = "ciao_tracker_phone_alarm";
    private static final String CHANNEL_BATTERY = "ciao_tracker_low_battery";
    private static final String CHANNEL_CONNECTIONS = "ciao_tracker_connection_events";
    private static final String CHANNEL_UPDATES = "ciao_tracker_updates";
    private static final int NOTIFICATION_MONITOR = 4310;
    private static final int NOTIFICATION_ALARM = 4311;
    private static final int NOTIFICATION_UPDATE = 4312;
    private static final int NOTIFICATION_CONNECTION_BASE = 4400;
    private static final String KEY_START_AT_BOOT = "start_service_at_boot";
    private static final String KEY_KEEP_BACKGROUND = "keep_monitoring_after_close";
    private static final String KEY_CONNECTION_ALERTS = "connection_notifications";
    private static final String KEY_RECONNECT_MODE = "reconnect_mode";
    private static final String KEY_BATTERY_POLL_MINUTES = "battery_poll_minutes";
    private static final String KEY_IGNORED_UPDATE = "ignored_update_version";
    private static final String KEY_AUTO_UPDATE_CHECKS = "auto_update_checks";
    private static final String KEY_FIND_PREVIOUS_ALARM_VOLUME = "find_previous_alarm_volume";
    private static final String KEY_FIND_FORCED_ALARM_VOLUME = "find_forced_alarm_volume";
    private static final long CONNECT_TIMEOUT_MS = 25000L;
    private static final long MAX_RECONNECT_DELAY_MS = 120000L;

    private static final String ACTION_SCAN = "com.ciaotracker.action.SCAN";
    private static final String ACTION_SCAN_STOP = "com.ciaotracker.action.SCAN_STOP";
    private static final String ACTION_CONNECT = "com.ciaotracker.action.CONNECT";
    private static final String ACTION_DISCONNECT = "com.ciaotracker.action.DISCONNECT";
    private static final String ACTION_DISCONNECT_ALL = "com.ciaotracker.action.DISCONNECT_ALL";
    private static final String ACTION_RING = "com.ciaotracker.action.RING";
    private static final String ACTION_STOP_RING = "com.ciaotracker.action.STOP_RING";
    private static final String ACTION_STOP_ALARM = "com.ciaotracker.action.STOP_ALARM";
    private static final String ACTION_ATTACH = "com.ciaotracker.action.ATTACH";
    private static final String ACTION_SET_FIND_ENABLED = "com.ciaotracker.action.SET_FIND_ENABLED";
    private static final String ACTION_SET_BATTERY_ALERTS = "com.ciaotracker.action.SET_BATTERY_ALERTS";
    private static final String ACTION_SET_TRACKER_NAME = "com.ciaotracker.action.SET_TRACKER_NAME";
    private static final String ACTION_IGNORE_UPDATE = "com.ciaotracker.action.IGNORE_UPDATE";
    static final String ACTION_BOOT_RESTORE = "com.ciaotracker.action.BOOT_RESTORE";

    private static final ConcurrentLinkedQueue<String> EVENTS = new ConcurrentLinkedQueue<>();
    private static final String UUID_BATTERY_SERVICE = "0000180f-0000-1000-8000-00805f9b34fb";
    private static final String UUID_BATTERY = "00002a19-0000-1000-8000-00805f9b34fb";
    private static final String UUID_SINGLE = "0000ffe1-0000-1000-8000-00805f9b34fb";
    // There is no separate double-click characteristic. Two FFE1 events inside
    // this window are interpreted as a double press by the app/service.
    private static final long DOUBLE_PRESS_WINDOW_MS = 450L;

    private static volatile TrackerForegroundService activeInstance;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Set<String> desiredAddresses = new HashSet<>();
    private final Set<String> connectedAddresses = new HashSet<>();
    private final Set<String> connectingAddresses = new HashSet<>();
    private final Set<String> reconnectScheduledAddresses = new HashSet<>();
    private final Map<String, Integer> reconnectAttempts = new HashMap<>();
    private final Map<String, Runnable> reconnectCallbacks = new HashMap<>();
    private final Map<String, Runnable> connectionTimeouts = new HashMap<>();
    private final Map<String, String> trackerNames = new HashMap<>();
    private final Map<String, PendingButtonPress> pendingButtonPresses = new HashMap<>();

    private BluetoothBridge bridge;
    private MediaPlayer alarmPlayer;
    private Vibrator vibrator;
    private boolean phoneAlarmActive = false;
    private boolean findPhoneEnabled = true;
    private boolean batteryAlertsEnabled = true;
    private int batteryThreshold = 20;
    private boolean keepBackgroundMonitoring = true;
    private boolean connectionNotificationsEnabled = true;
    private String reconnectMode = "balanced";
    private int batteryPollMinutes = 30;
    private boolean autoUpdateChecksEnabled = true;
    private volatile boolean updateCheckRunning = false;
    private String phoneAlarmAddress = "";
    private final Runnable batteryPollRunnable = new Runnable() {
        @Override public void run() {
            if (bridge != null) {
                for (String address : new HashSet<>(connectedAddresses)) {
                    try { bridge.readCharacteristic(address, UUID_BATTERY_SERVICE, UUID_BATTERY); }
                    catch (Exception ignored) { }
                }
            }
            if (!desiredAddresses.isEmpty()) handler.postDelayed(this,
                    Math.max(5, batteryPollMinutes) * 60L * 1000L);
        }
    };

    /** Called from Pyjnius. Starts the service from the foreground UI action. */
    public static void command(Context context, String action, String address, int value) {
        Intent intent = new Intent(context, TrackerForegroundService.class);
        intent.setAction(action);
        intent.putExtra("address", address == null ? "" : address);
        intent.putExtra("value", value);
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O &&
                    (ACTION_CONNECT.equals(action) || ACTION_RING.equals(action))) {
                context.startForegroundService(intent);
            } else {
                context.startService(intent);
            }
        } catch (Exception ex) {
            JSONObject e = event("error"); put(e, "message", "Could not start Bluetooth background service: " + ex.getMessage()); enqueueEvent(e);
        }
    }

    /** Save user-controlled background service behavior without changing the saved tracker list. */
    public static void setServiceOptions(Context context, boolean startAtBoot,
            boolean keepBackground, boolean connectionAlerts, String reconnect,
            int pollMinutes, boolean autoUpdateChecks) {
        try {
            SharedPreferences prefs = context.getSharedPreferences(PREFS, MODE_PRIVATE);
            prefs.edit()
                    .putBoolean(KEY_START_AT_BOOT, startAtBoot)
                    .putBoolean(KEY_KEEP_BACKGROUND, keepBackground)
                    .putBoolean(KEY_CONNECTION_ALERTS, connectionAlerts)
                    .putString(KEY_RECONNECT_MODE, "fast".equals(reconnect) ? "fast" : "balanced")
                    .putInt(KEY_BATTERY_POLL_MINUTES, Math.max(5, Math.min(120, pollMinutes)))
                    .putBoolean(KEY_AUTO_UPDATE_CHECKS, autoUpdateChecks)
                    .apply();
            TrackerForegroundService service = activeInstance;
            if (service != null) {
                service.handler.post(() -> {
                    service.loadServiceOptions(prefs);
                    service.scheduleBatteryPoll();
                    service.scheduleBackgroundUpdateCheck();
                });
            }
        } catch (Exception ex) {
            JSONObject e = event("error");
            put(e, "message", "Could not save background service settings: " + ex.getMessage());
            enqueueEvent(e);
        }
    }

    /**
     * Inspect a downloaded APK before opening Android's installer.
     * This distinguishes invalid downloads, wrong package IDs, old version
     * codes and signing-certificate mismatches without uninstalling the app.
     */
    public static String validateUpdateApk(Context context, Uri apkUri) {
        File temp = new File(context.getCacheDir(), "ciao-update-validation.apk");
        try {
            if (apkUri == null || !"content".equalsIgnoreCase(apkUri.getScheme())) {
                return "The downloaded APK did not have a readable Android content URI.";
            }
            try (InputStream input = context.getContentResolver().openInputStream(apkUri);
                 FileOutputStream output = new FileOutputStream(temp, false)) {
                if (input == null) return "Android could not open the downloaded APK.";
                byte[] buffer = new byte[16384];
                int count;
                while ((count = input.read(buffer)) != -1) output.write(buffer, 0, count);
                output.getFD().sync();
            }

            PackageManager manager = context.getPackageManager();
            int flags = Build.VERSION.SDK_INT >= Build.VERSION_CODES.P
                    ? PackageManager.GET_SIGNING_CERTIFICATES : PackageManager.GET_SIGNATURES;
            PackageInfo candidate = manager.getPackageArchiveInfo(temp.getAbsolutePath(), flags);
            if (candidate == null || candidate.packageName == null) {
                return "The downloaded file is not a valid Android APK. Download it again.";
            }
            String expectedPackage = context.getPackageName();
            if (!expectedPackage.equals(candidate.packageName)) {
                return "This APK belongs to " + candidate.packageName
                        + ", but this app is " + expectedPackage + ". Android cannot install it as an update.";
            }

            PackageInfo installed = manager.getPackageInfo(expectedPackage, flags);
            long candidateCode = getPackageVersionCode(candidate);
            long installedCode = getPackageVersionCode(installed);
            if (candidateCode <= installedCode) {
                return "The downloaded APK is not newer than the installed app "
                        + "(downloaded version code " + candidateCode
                        + ", installed version code " + installedCode + ").";
            }

            Set<String> candidateSigners = signingCertificateSet(candidate);
            Set<String> installedSigners = signingCertificateSet(installed);
            if (candidateSigners.isEmpty() || installedSigners.isEmpty()) {
                return "Android could not verify the APK signing certificate. The app was not changed.";
            }
            if (!candidateSigners.equals(installedSigners)) {
                return "The downloaded APK is signed with a different certificate from the installed app. "
                        + "Android will refuse an in-place update. Do not uninstall the current app, "
                        + "because that can erase saved tracker data.";
            }
            return "OK";
        } catch (Exception ex) {
            return "Could not verify the downloaded APK: " + ex.getMessage();
        } finally {
            try { if (temp.exists()) temp.delete(); } catch (Exception ignored) { }
        }
    }

    private static long getPackageVersionCode(PackageInfo info) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) return info.getLongVersionCode();
        return info.versionCode;
    }

    private static Set<String> signingCertificateSet(PackageInfo info) throws Exception {
        Signature[] signatures = null;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P && info.signingInfo != null) {
            signatures = info.signingInfo.getApkContentsSigners();
        } else if (info.signatures != null) {
            signatures = info.signatures;
        }
        Set<String> result = new HashSet<>();
        if (signatures == null) return result;
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        for (Signature signature : signatures) {
            digest.reset();
            result.add(Base64.encodeToString(digest.digest(signature.toByteArray()), Base64.NO_WRAP));
        }
        return result;
    }

    /** Persist and display a release alert with explicit Ignore and Install actions. */
    public static void notifyUpdateAvailable(Context context, String version,
            String apkUrl, String apkName, String releaseUrl) {
        if (version == null || version.trim().isEmpty()) return;
        Context app = context.getApplicationContext();
        SharedPreferences prefs = app.getSharedPreferences(PREFS, MODE_PRIVATE);
        if (version.equals(prefs.getString(KEY_IGNORED_UPDATE, ""))) return;
        String targetUrl = (apkUrl == null || apkUrl.isEmpty()) ? releaseUrl : apkUrl;
        if (targetUrl == null || targetUrl.isEmpty()) return;
        try {
            NotificationManager manager = (NotificationManager) app.getSystemService(Context.NOTIFICATION_SERVICE);
            if (manager == null) return;
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                NotificationChannel channel = new NotificationChannel(CHANNEL_UPDATES,
                        "Ciao Tracker updates", NotificationManager.IMPORTANCE_DEFAULT);
                channel.setDescription("Alerts when a newer Ciao Tracker release is available.");
                manager.createNotificationChannel(channel);
            }

            Intent launch = app.getPackageManager().getLaunchIntentForPackage(app.getPackageName());
            if (launch == null) return;
            // Recreate the app Activity with the update details attached so a
            // cold launch can consume the selected install action deterministically.
            launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TASK);
            launch.putExtra("ciao_update_install", true);
            launch.putExtra("ciao_update_version", version);
            launch.putExtra("ciao_update_url", targetUrl);
            launch.putExtra("ciao_update_apk_name", apkName == null ? "ciao-tracker-" + version + ".apk" : apkName);
            launch.putExtra("ciao_update_release_url", releaseUrl == null ? targetUrl : releaseUrl);
            PendingIntent installPending = PendingIntent.getActivity(app, NOTIFICATION_UPDATE + 1,
                    launch, PendingIntent.FLAG_UPDATE_CURRENT | pendingIntentImmutableFlag());

            Intent ignore = new Intent(app, TrackerForegroundService.class).setAction(ACTION_IGNORE_UPDATE);
            ignore.putExtra("version", version);
            PendingIntent ignorePending = PendingIntent.getService(app, NOTIFICATION_UPDATE + 2,
                    ignore, PendingIntent.FLAG_UPDATE_CURRENT | pendingIntentImmutableFlag());

            Notification.Builder builder = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                    ? new Notification.Builder(app, CHANNEL_UPDATES) : new Notification.Builder(app);
            builder.setSmallIcon(android.R.drawable.stat_sys_download_done)
                    .setContentTitle("Ciao Tracker update available")
                    .setContentText("Version " + version + " is ready to install.")
                    .setCategory(Notification.CATEGORY_RECOMMENDATION)
                    .setAutoCancel(true)
                    .setOnlyAlertOnce(true)
                    .setPriority(Notification.PRIORITY_DEFAULT)
                    .addAction(android.R.drawable.ic_menu_close_clear_cancel, "IGNORE VERSION", ignorePending)
                    .addAction(android.R.drawable.stat_sys_download,
                            apkUrl != null && !apkUrl.isEmpty() ? "INSTALL" : "OPEN RELEASE",
                            installPending)
                    .setContentIntent(installPending);
            manager.notify(NOTIFICATION_UPDATE, builder.build());
        } catch (SecurityException ex) {
            // Android 13+ suppresses normal notifications until POST_NOTIFICATIONS is granted.
        } catch (Exception ex) {
            JSONObject e = event("error");
            put(e, "message", "Could not display the update notification: " + ex.getMessage());
            enqueueEvent(e);
        }
    }

    public static String getIgnoredUpdateVersion(Context context) {
        return context.getSharedPreferences(PREFS, MODE_PRIVATE)
                .getString(KEY_IGNORED_UPDATE, "");
    }

    private static int pendingIntentImmutableFlag() {
        return Build.VERSION.SDK_INT >= Build.VERSION_CODES.M ? PendingIntent.FLAG_IMMUTABLE : 0;
    }

    /** Store a saved display name for background connection notifications. */
    public static void setTrackerName(Context context, String address, String name) {
        Intent intent = new Intent(context, TrackerForegroundService.class);
        intent.setAction(ACTION_SET_TRACKER_NAME);
        intent.putExtra("address", address == null ? "" : address);
        intent.putExtra("name", name == null ? "" : name);
        try {
            context.startService(intent);
        } catch (Exception ex) {
            JSONObject e = event("error");
            put(e, "message", "Could not store tracker notification name: " + ex.getMessage());
            enqueueEvent(e);
        }
    }

    /** Drain queued callbacks into one JSON array for the Python/Kivy UI. */
    public static String drainEventsJson() {
        JSONArray array = new JSONArray();
        String item;
        while ((item = EVENTS.poll()) != null) {
            try { array.put(new JSONObject(item)); }
            catch (Exception ignored) { }
        }
        return array.toString();
    }

    private static JSONObject event(String type) {
        JSONObject object = new JSONObject();
        try { object.put("type", type); } catch (Exception ignored) { }
        return object;
    }

    private static void enqueueEvent(JSONObject object) {
        if (object != null) {
            if (EVENTS.size() > 500) EVENTS.poll();
            EVENTS.offer(object.toString());
        }
    }

    private static JSONObject put(JSONObject object, String key, Object value) {
        try { object.put(key, value == null ? JSONObject.NULL : value); }
        catch (Exception ignored) { }
        return object;
    }

    private static String hex(byte[] value) {
        if (value == null || value.length == 0) return "";
        StringBuilder out = new StringBuilder();
        for (byte b : value) {
            if (out.length() > 0) out.append(' ');
            out.append(String.format(java.util.Locale.US, "%02X", b & 0xff));
        }
        return out.toString();
    }

    @Override public void onCreate() {
        super.onCreate();
        activeInstance = this;
        createNotificationChannels();
        vibrator = (Vibrator) getSystemService(VIBRATOR_SERVICE);
        SharedPreferences preferences = getSharedPreferences(PREFS, MODE_PRIVATE);
        restoreInterruptedAlarmVolume(preferences);
        Set<String> saved = preferences.getStringSet(KEY_DESIRED, new HashSet<String>());
        if (saved != null) desiredAddresses.addAll(saved);
        for (Map.Entry<String, ?> entry : preferences.getAll().entrySet()) {
            String key = entry.getKey();
            Object value = entry.getValue();
            if (key != null && key.startsWith("tracker_name_") && value instanceof String) {
                String address = key.substring("tracker_name_".length());
                String name = ((String) value).trim();
                if (!address.isEmpty() && !name.isEmpty()) trackerNames.put(address, name);
            }
        }
        findPhoneEnabled = preferences.getBoolean("find_phone_enabled", true);
        batteryAlertsEnabled = preferences.getBoolean("battery_alerts_enabled", true);
        batteryThreshold = preferences.getInt("battery_threshold", 20);
        loadServiceOptions(preferences);
        try {
            bridge = new BluetoothBridge(this);
        } catch (RuntimeException ex) {
            // A service initialization problem must be reported to the app,
            // not crash the entire Android process.
            JSONObject e = event("error");
            put(e, "message", "Bluetooth service initialization failed: " + ex.getMessage());
            enqueueEvent(e);
            bridge = null;
        }
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent == null ? null : intent.getAction();
        if (action == null) {
            if (desiredAddresses.isEmpty()) {
                stopSelf();
                return START_NOT_STICKY;
            }
            ensureForeground("Restoring tracker connections…");
            reconnectDesiredAddresses();
            scheduleBatteryPoll();
            scheduleBackgroundUpdateCheck();
            return START_STICKY;
        }

        String address = intent.getStringExtra("address");
        if (address == null) address = "";
        int value = intent.getIntExtra("value", 10);

        if (ACTION_ATTACH.equals(action) || ACTION_BOOT_RESTORE.equals(action)) {
            if (!desiredAddresses.isEmpty()) {
                ensureForeground("Monitoring " + desiredAddresses.size() + " saved tracker(s)");
                for (String connected : new HashSet<>(connectedAddresses)) {
                    JSONObject e = event("connected"); put(e, "address", connected); enqueueEvent(e);
                }
                reconnectDesiredAddresses();
                scheduleBatteryPoll();
                scheduleBackgroundUpdateCheck();
            } else {
                stopSelf();
            }
        } else if (ACTION_SET_TRACKER_NAME.equals(action)) {
            String name = intent.getStringExtra("name");
            if (!address.isEmpty() && name != null && !name.trim().isEmpty()) {
                trackerNames.put(address, name.trim());
                getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                        .putString("tracker_name_" + address, name.trim()).apply();
            }
            if (desiredAddresses.isEmpty() && connectedAddresses.isEmpty()) stopSelf();
        } else if (ACTION_IGNORE_UPDATE.equals(action)) {
            String ignored = intent.getStringExtra("version");
            if (ignored != null && !ignored.trim().isEmpty()) {
                getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                        .putString(KEY_IGNORED_UPDATE, ignored.trim()).apply();
                NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
                if (manager != null) manager.cancel(NOTIFICATION_UPDATE);
            }
            stopIfNoDesiredTrackers();
        } else if (ACTION_SET_FIND_ENABLED.equals(action)) {
            findPhoneEnabled = value != 0;
            getSharedPreferences(PREFS, MODE_PRIVATE).edit().putBoolean("find_phone_enabled", findPhoneEnabled).apply();
            if (!findPhoneEnabled) stopPhoneAlarm(true);
            stopIfNoDesiredTrackers();
        } else if (ACTION_SET_BATTERY_ALERTS.equals(action)) {
            batteryAlertsEnabled = value >= 1000;
            batteryThreshold = Math.max(1, Math.min(50, value % 1000));
            getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                    .putBoolean("battery_alerts_enabled", batteryAlertsEnabled)
                    .putInt("battery_threshold", batteryThreshold).apply();
            stopIfNoDesiredTrackers();
        } else if ("com.ciaotracker.action.REFRESH_OPTIONS".equals(action)) {
            loadServiceOptions(getSharedPreferences(PREFS, MODE_PRIVATE));
            scheduleBatteryPoll();
        } else if (ACTION_SCAN.equals(action)) {
            if (bridge == null) {
                bleListener.onError("Bluetooth service is not available. Close and reopen Ciao Tracker, then try again.");
            } else {
                try {
                    bridge.startScan(bleListener, Math.max(3, Math.min(30, value)));
                } catch (RuntimeException ex) {
                    bleListener.onError("Nearby scan failed safely: " + ex.getMessage());
                }
            }
        } else if (ACTION_SCAN_STOP.equals(action)) {
            try {
                if (bridge != null) bridge.stopScan();
            } catch (RuntimeException ex) {
                bleListener.onError("Could not stop nearby scan: " + ex.getMessage());
            }
            stopIfNoDesiredTrackers();
        } else if (ACTION_CONNECT.equals(action)) {
            if (address.isEmpty()) return START_NOT_STICKY;
            desiredAddresses.add(address);
            persistDesiredAddresses();
            ensureForeground("Connecting to tracker…");
            beginConnection(address, false);
            scheduleBackgroundUpdateCheck();
        } else if (ACTION_DISCONNECT.equals(action)) {
            desiredAddresses.remove(address);
            persistDesiredAddresses();
            reconnectAttempts.remove(address);
            cancelReconnect(address);
            cancelConnectionTimeout(address);
            connectingAddresses.remove(address);
            if (bridge != null) bridge.disconnect(address);
            updateMonitorNotification("Disconnecting tracker…");
            stopIfNoDesiredTrackers();
        } else if (ACTION_DISCONNECT_ALL.equals(action)) {
            desiredAddresses.clear();
            connectedAddresses.clear();
            persistDesiredAddresses();
            reconnectAttempts.clear();
            for (String pending : new HashSet<>(reconnectCallbacks.keySet())) cancelReconnect(pending);
            for (String pending : new HashSet<>(connectionTimeouts.keySet())) cancelConnectionTimeout(pending);
            connectingAddresses.clear();
            stopPhoneAlarm(false);
            if (bridge != null) bridge.disconnectAll();
            stopForegroundCompat();
            stopSelf();
        } else if (ACTION_RING.equals(action)) {
            if (!desiredAddresses.isEmpty()) ensureForeground("Sending tracker alert…");
            if (bridge != null && !address.isEmpty()) bridge.ringTracker(address);
        } else if (ACTION_STOP_RING.equals(action)) {
            if (bridge != null && !address.isEmpty()) bridge.stopRingTracker(address);
        } else if (ACTION_STOP_ALARM.equals(action)) {
            stopPhoneAlarm(true);
            stopIfNoDesiredTrackers();
        }
        return START_STICKY;
    }

    private final BluetoothBridge.EventListener bleListener = new BluetoothBridge.EventListener() {
        @Override public void onScan(String address, String name, int rssi) {
            JSONObject e = event("scan_device");
            put(e, "address", address); put(e, "name", name); put(e, "rssi", rssi);
            put(e, "service_uuids", new JSONArray()); enqueueEvent(e);
        }

        @Override public void onScanFinished() {
            enqueueEvent(event("scan_finished"));
            if (desiredAddresses.isEmpty()) handler.postDelayed(() -> {
                if (desiredAddresses.isEmpty() && connectedAddresses.isEmpty()) stopSelf();
            }, 700);
        }

        @Override public void onConnected(String address) {
            handler.post(() -> {
                cancelConnectionTimeout(address);
                cancelReconnect(address);
                connectingAddresses.remove(address);
                boolean newlyConnected = connectedAddresses.add(address);
                reconnectAttempts.remove(address);
                updateMonitorNotification("Monitoring " + connectedAddresses.size() + " tracker(s)");
                scheduleBatteryPoll();
                JSONObject e = event("connected"); put(e, "address", address); enqueueEvent(e);
                if (newlyConnected && desiredAddresses.contains(address)) postConnectionNotification(address, true);
            });
        }

        @Override public void onDisconnected(String address, int status) {
            handler.post(() -> {
                flushPendingButtonPress(address);
                boolean wasConnected = connectedAddresses.remove(address);
                connectingAddresses.remove(address);
                cancelConnectionTimeout(address);
                JSONObject e = event("disconnected");
                put(e, "address", address);
                put(e, "status", status);
                enqueueEvent(e);
                // A deliberate disconnect removes the address from desiredAddresses first.
                if (wasConnected && desiredAddresses.contains(address)) postConnectionNotification(address, false);
                if (desiredAddresses.contains(address)) scheduleReconnect(address);
                else stopIfNoDesiredTrackers();
            });
        }

        @Override public void onConnectFailed(String address, String message) {
            handler.post(() -> {
                cancelConnectionTimeout(address);
                connectingAddresses.remove(address);
                JSONObject e = event("connect_error");
                put(e, "address", address);
                put(e, "message", message);
                enqueueEvent(e);
                if (desiredAddresses.contains(address)) scheduleReconnect(address);
                else stopIfNoDesiredTrackers();
            });
        }

        @Override public void onServices(String address, String servicesText) {
            JSONObject e = event("services"); put(e, "address", address); put(e, "services_text", servicesText); enqueueEvent(e);
        }

        @Override public void onCharacteristic(String address, String serviceUuid, String uuid,
                                               byte[] value, String operation, int status) {
            byte[] bytes = value == null ? new byte[0] : value.clone();
            String normalized = uuid == null ? "" : uuid.toLowerCase(java.util.Locale.US);
            String normalizedService = serviceUuid == null ? "" : serviceUuid.toLowerCase(java.util.Locale.US);
            boolean isBatteryCharacteristic = UUID_BATTERY.equals(normalized)
                    && UUID_BATTERY_SERVICE.equals(normalizedService);
            boolean isNotify = "notify".equals(operation);
            JSONObject e = event(isNotify ? "notification" : "characteristic");
            put(e, "address", address); put(e, "uuid", normalized); put(e, "value_hex", hex(bytes));
            put(e, "operation", operation); put(e, "status", status);
            put(e, "service_uuid", normalizedService.isEmpty() ? knownService(normalized) : normalizedService);
            enqueueEvent(e);

            // 2A19 is always handled as standard Battery Level when it belongs to
            // service 180F. Battery notifications never enter button detection.
            if (isBatteryCharacteristic && bytes.length == 1 && (bytes[0] & 0xff) <= 100
                    && (isNotify || "read".equals(operation))) {
                processBatteryAlert(address, bytes[0] & 0xff);
            }

            // This tracker uses a single button-notification stream (FFE1).
            // The service infers a double press from two notifications in time;
            // no second UUID or vendor-specific write is assumed.
            if (isNotify && UUID_SINGLE.equals(normalized)) {
                queueButtonPress(address, normalized, normalizedService, bytes);
            }
        }

        @Override public void onRing(String address, String state) {
            JSONObject e = event("started".equals(state) ? "ring_started" : "ring_stopped");
            put(e, "address", address);
            put(e, "method", "Android standard 1802/2A06");
            enqueueEvent(e);
        }

        @Override public void onRingFailed(String address, String message) {
            JSONObject e = event("ring_error");
            put(e, "address", address);
            put(e, "message", message);
            enqueueEvent(e);
        }

        @Override public void onError(String message) {
            JSONObject e = event("error"); put(e, "message", message); enqueueEvent(e);
        }
    };

    private static final class PendingButtonPress {
        final long receivedAtMs;
        final String uuid;
        final String serviceUuid;
        final byte[] payload;
        Runnable timeout;

        PendingButtonPress(String uuid, String serviceUuid, byte[] payload) {
            this.receivedAtMs = SystemClock.elapsedRealtime();
            this.uuid = uuid;
            this.serviceUuid = serviceUuid;
            this.payload = payload == null ? new byte[0] : payload.clone();
        }
    }

    private void queueButtonPress(String address, String uuid, String serviceUuid, byte[] payload) {
        handler.post(() -> {
            long now = SystemClock.elapsedRealtime();
            PendingButtonPress previous = pendingButtonPresses.get(address);
            if (previous != null && now - previous.receivedAtMs <= DOUBLE_PRESS_WINDOW_MS) {
                handler.removeCallbacks(previous.timeout);
                pendingButtonPresses.remove(address);
                emitButtonSignal(address, "double", uuid, serviceUuid, payload);
                return;
            }

            // If the main handler was delayed past the window, resolve the older
            // press as a single before storing this new one.
            if (previous != null) {
                handler.removeCallbacks(previous.timeout);
                pendingButtonPresses.remove(address);
                emitButtonSignal(address, "single", previous.uuid,
                        previous.serviceUuid, previous.payload);
            }

            PendingButtonPress current = new PendingButtonPress(uuid, serviceUuid, payload);
            current.timeout = () -> {
                if (pendingButtonPresses.get(address) == current) {
                    pendingButtonPresses.remove(address);
                    emitButtonSignal(address, "single", current.uuid,
                            current.serviceUuid, current.payload);
                }
            };
            pendingButtonPresses.put(address, current);
            handler.postDelayed(current.timeout, DOUBLE_PRESS_WINDOW_MS);
        });
    }

    private void flushPendingButtonPress(String address) {
        handler.post(() -> {
            PendingButtonPress pending = pendingButtonPresses.remove(address);
            if (pending == null) return;
            handler.removeCallbacks(pending.timeout);
            emitButtonSignal(address, "single", pending.uuid, pending.serviceUuid, pending.payload);
        });
    }

    private void emitButtonSignal(String address, String action, String uuid,
                                  String serviceUuid, byte[] payload) {
        JSONObject e = event("button_signal");
        put(e, "address", address); put(e, "action", action); put(e, "uuid", uuid);
        put(e, "service_uuid", serviceUuid); put(e, "value_hex", hex(payload)); enqueueEvent(e);
        if ("double".equals(action) && findPhoneEnabled) startPhoneAlarm(address);
    }

    private String knownService(String characteristic) {
        if (characteristic.endsWith("2a19" + "-0000-1000-8000-00805f9b34fb")) return "0000180f-0000-1000-8000-00805f9b34fb";
        if (characteristic.endsWith("2a07" + "-0000-1000-8000-00805f9b34fb")) return "00001804-0000-1000-8000-00805f9b34fb";
        if (characteristic.endsWith("ffe1" + "-0000-1000-8000-00805f9b34fb")) return "0000ffe0-0000-1000-8000-00805f9b34fb";
        if (characteristic.endsWith("ff03" + "-0000-1000-8000-00805f9b34fb")) return "0000ff01-0000-1000-8000-00805f9b34fb";
        if (characteristic.endsWith("ae02" + "-0000-1000-8000-00805f9b34fb")) return "0000ae00-0000-1000-8000-00805f9b34fb";
        return null;
    }

    private void scheduleBatteryPoll() {
        handler.removeCallbacks(batteryPollRunnable);
        if (!desiredAddresses.isEmpty()) handler.postDelayed(batteryPollRunnable,
                Math.max(5, batteryPollMinutes) * 60L * 1000L);
    }

    private void loadServiceOptions(SharedPreferences preferences) {
        keepBackgroundMonitoring = preferences.getBoolean(KEY_KEEP_BACKGROUND, true);
        connectionNotificationsEnabled = preferences.getBoolean(KEY_CONNECTION_ALERTS, true);
        reconnectMode = "fast".equals(preferences.getString(KEY_RECONNECT_MODE, "balanced"))
                ? "fast" : "balanced";
        batteryPollMinutes = Math.max(5, Math.min(120,
                preferences.getInt(KEY_BATTERY_POLL_MINUTES, 30)));
        autoUpdateChecksEnabled = preferences.getBoolean(KEY_AUTO_UPDATE_CHECKS, true);
    }

    private final Runnable backgroundUpdateCheckRunnable = new Runnable() {
        @Override public void run() {
            if (autoUpdateChecksEnabled && !desiredAddresses.isEmpty()) {
                checkForUpdatesInBackground();
                handler.postDelayed(this, 12L * 60L * 60L * 1000L);
            }
        }
    };

    private void scheduleBackgroundUpdateCheck() {
        handler.removeCallbacks(backgroundUpdateCheckRunnable);
        if (autoUpdateChecksEnabled && !desiredAddresses.isEmpty()) {
            handler.postDelayed(backgroundUpdateCheckRunnable, 15L * 1000L);
        }
    }

    private void checkForUpdatesInBackground() {
        if (updateCheckRunning) return;
        updateCheckRunning = true;
        new Thread(() -> {
            HttpURLConnection connection = null;
            try {
                URL endpoint = new URL("https://api.github.com/repos/thdev-afk/ciao-isearching-tracker/releases/latest");
                connection = (HttpURLConnection) endpoint.openConnection();
                connection.setRequestMethod("GET");
                connection.setConnectTimeout(12000);
                connection.setReadTimeout(12000);
                connection.setRequestProperty("Accept", "application/vnd.github+json");
                connection.setRequestProperty("User-Agent", "CiaoTracker-Android-Updater");
                StringBuilder response = new StringBuilder();
                try (BufferedReader reader = new BufferedReader(new InputStreamReader(
                        connection.getInputStream(), StandardCharsets.UTF_8))) {
                    String line;
                    while ((line = reader.readLine()) != null) response.append(line);
                }
                JSONObject release = new JSONObject(response.toString());
                String tag = release.optString("tag_name", "").replaceFirst("^[vV]", "");
                String current = getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
                if (tag.isEmpty() || current == null || compareVersions(tag, current) <= 0) return;
                String releaseUrl = release.optString("html_url", "");
                if (!isTrustedGithubUrl(releaseUrl)) return;
                String apkUrl = "";
                String apkName = "";
                JSONArray assets = release.optJSONArray("assets");
                if (assets != null) {
                    for (int i = 0; i < assets.length(); i++) {
                        JSONObject asset = assets.optJSONObject(i);
                        if (asset == null) continue;
                        String name = asset.optString("name", "");
                        String candidate = asset.optString("browser_download_url", "");
                        if (name.toLowerCase(java.util.Locale.US).endsWith(".apk")
                                && isTrustedGithubUrl(candidate)) {
                            apkName = name;
                            apkUrl = candidate;
                            break;
                        }
                    }
                }
                final String updateVersion = tag;
                final String updateApkUrl = apkUrl;
                final String updateApkName = apkName;
                handler.post(() -> {
                    if (!desiredAddresses.isEmpty() && autoUpdateChecksEnabled) {
                        notifyUpdateAvailable(this, updateVersion, updateApkUrl,
                                updateApkName, releaseUrl);
                    }
                });
            } catch (Exception ignored) {
                // A failed background check is retried at the next 12-hour interval.
            } finally {
                if (connection != null) connection.disconnect();
                updateCheckRunning = false;
            }
        }, "CiaoTracker-update-check").start();
    }

    private static boolean isTrustedGithubUrl(String value) {
        try {
            Uri uri = Uri.parse(value);
            return "https".equalsIgnoreCase(uri.getScheme())
                    && "github.com".equalsIgnoreCase(uri.getHost());
        } catch (Exception ignored) {
            return false;
        }
    }

    private static int compareVersions(String left, String right) {
        String[] a = left.split("\\.");
        String[] b = right.split("\\.");
        int count = Math.max(a.length, b.length);
        for (int i = 0; i < count; i++) {
            int x = i < a.length ? parseVersionPart(a[i]) : 0;
            int y = i < b.length ? parseVersionPart(b[i]) : 0;
            if (x != y) return Integer.compare(x, y);
        }
        return 0;
    }

    private static int parseVersionPart(String value) {
        try { return Integer.parseInt(value.replaceAll("[^0-9].*$", "")); }
        catch (Exception ignored) { return 0; }
    }

    private void beginConnection(String address, boolean autoConnect) {
        if (address == null || address.isEmpty() || !desiredAddresses.contains(address)
                || connectedAddresses.contains(address) || connectingAddresses.contains(address)
                || bridge == null) return;
        cancelReconnect(address);
        connectingAddresses.add(address);
        updateMonitorNotification(autoConnect
                ? "Waiting for " + trackerDisplayName(address) + " to return…"
                : "Connecting to " + trackerDisplayName(address) + "…");
        // Direct first attempts time out. Auto-connect retries wait for the
        // peripheral to return and do not need a repeating connection timer.
        if (!autoConnect) {
            Runnable timeout = () -> {
                connectionTimeouts.remove(address);
                if (desiredAddresses.contains(address) && connectingAddresses.remove(address)) {
                    if (bridge != null) bridge.cancelConnection(address);
                    JSONObject e = event("connect_timeout");
                    put(e, "address", address);
                    put(e, "message", "Connection attempt timed out; retrying.");
                    enqueueEvent(e);
                    scheduleReconnect(address);
                }
            };
            connectionTimeouts.put(address, timeout);
            handler.postDelayed(timeout, CONNECT_TIMEOUT_MS);
        }
        bridge.connect(address, bleListener, autoConnect);
    }

    private void cancelConnectionTimeout(String address) {
        Runnable timeout = connectionTimeouts.remove(address);
        if (timeout != null) handler.removeCallbacks(timeout);
    }

    private void cancelReconnect(String address) {
        Runnable retry = reconnectCallbacks.remove(address);
        if (retry != null) handler.removeCallbacks(retry);
        reconnectScheduledAddresses.remove(address);
    }

    private void scheduleReconnect(String address) {
        if (!desiredAddresses.contains(address) || connectedAddresses.contains(address)
                || reconnectScheduledAddresses.contains(address)) return;
        int attempt = reconnectAttempts.containsKey(address) ? reconnectAttempts.get(address) + 1 : 1;
        reconnectAttempts.put(address, attempt);
        long baseDelay = "fast".equals(reconnectMode) ? 1000L : 3000L;
        long maxDelay = "fast".equals(reconnectMode) ? 30000L : MAX_RECONNECT_DELAY_MS;
        long delay = Math.min(maxDelay, baseDelay * (1L << Math.min(6, attempt - 1)));
        updateMonitorNotification("Reconnecting to " + trackerDisplayName(address)
                + " (attempt " + attempt + ")");
        reconnectScheduledAddresses.add(address);
        Runnable retry = () -> {
            reconnectCallbacks.remove(address);
            reconnectScheduledAddresses.remove(address);
            if (desiredAddresses.contains(address) && !connectedAddresses.contains(address)) {
                beginConnection(address, true);
            }
        };
        reconnectCallbacks.put(address, retry);
        handler.postDelayed(retry, delay);
    }

    private void reconnectDesiredAddresses() {
        for (String address : new ArrayList<>(desiredAddresses)) beginConnection(address, true);
    }

    private String trackerDisplayName(String address) {
        String name = trackerNames.get(address);
        if (name != null && !name.trim().isEmpty()) return name.trim();
        if (address == null || address.isEmpty()) return "tracker";
        return "Tracker …" + address.substring(Math.max(0, address.length() - 5));
    }

    private void persistDesiredAddresses() {
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                .putStringSet(KEY_DESIRED, new HashSet<>(desiredAddresses)).apply();
    }

    private void stopIfNoDesiredTrackers() {
        if (!desiredAddresses.isEmpty()) {
            updateMonitorNotification("Waiting for tracker signal…");
            return;
        }
        handler.postDelayed(() -> {
            if (desiredAddresses.isEmpty() && connectedAddresses.isEmpty()) {
                handler.removeCallbacks(batteryPollRunnable);
                handler.removeCallbacks(backgroundUpdateCheckRunnable);
                stopForegroundCompat();
                stopSelf();
            }
        }, 900);
    }

    private void ensureForeground(String status) {
        Notification notification = buildMonitorNotification(status);
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(NOTIFICATION_MONITOR, notification,
                        ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE);
            } else {
                startForeground(NOTIFICATION_MONITOR, notification);
            }
        } catch (Exception ex) {
            JSONObject e = event("error"); put(e, "message", "Foreground Bluetooth service could not start: " + ex.getMessage()); enqueueEvent(e);
        }
    }

    private void updateMonitorNotification(String status) {
        if (desiredAddresses.isEmpty()) return;
        NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (manager != null) manager.notify(NOTIFICATION_MONITOR, buildMonitorNotification(status));
    }

    private void postConnectionNotification(String address, boolean connected) {
        if (!connectionNotificationsEnabled) return;
        try {
            NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
            if (manager == null) return;
            String name = trackerDisplayName(address);
            String title = connected ? "Tracker connected" : "Tracker disconnected";
            String message = connected
                    ? name + " is connected and being monitored."
                    : name + " lost connection. Ciao Tracker will keep trying to reconnect.";
            Intent launch = getPackageManager().getLaunchIntentForPackage(getPackageName());
            int notificationId = NOTIFICATION_CONNECTION_BASE
                    + (address.hashCode() & 0x3fffffff);
            Notification.Builder builder = notificationBuilder(CHANNEL_CONNECTIONS)
                    .setSmallIcon(android.R.drawable.ic_dialog_info)
                    .setContentTitle(title)
                    .setContentText(message)
                    .setCategory(Notification.CATEGORY_STATUS)
                    .setAutoCancel(true)
                    .setOnlyAlertOnce(false)
                    .setPriority(Notification.PRIORITY_DEFAULT);
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) {
                builder.setDefaults(Notification.DEFAULT_SOUND | Notification.DEFAULT_VIBRATE);
            }
            if (launch != null) {
                PendingIntent openApp = PendingIntent.getActivity(
                        this, notificationId, launch,
                        PendingIntent.FLAG_UPDATE_CURRENT | immutableFlag());
                builder.setContentIntent(openApp);
            }
            manager.notify(notificationId, builder.build());
        } catch (SecurityException ex) {
            // Android 13+ may suppress alerts until POST_NOTIFICATIONS is granted.
        } catch (Exception ignored) { }
    }

    private Notification buildMonitorNotification(String status) {
        Intent launch = getPackageManager().getLaunchIntentForPackage(getPackageName());
        PendingIntent openApp = launch == null ? null : PendingIntent.getActivity(
                this, 1, launch, PendingIntent.FLAG_UPDATE_CURRENT | immutableFlag());
        Notification.Builder builder = notificationBuilder(CHANNEL_MONITOR)
                .setSmallIcon(android.R.drawable.ic_dialog_info)
                .setContentTitle("Ciao Tracker is monitoring")
                .setContentText(status)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setCategory(Notification.CATEGORY_SERVICE)
                .setPriority(Notification.PRIORITY_LOW);
        if (openApp != null) builder.setContentIntent(openApp);
        Intent stop = new Intent(this, TrackerForegroundService.class).setAction(ACTION_DISCONNECT_ALL);
        PendingIntent stopPending = PendingIntent.getService(this, 10, stop,
                PendingIntent.FLAG_UPDATE_CURRENT | immutableFlag());
        builder.addAction(android.R.drawable.ic_menu_close_clear_cancel,
                "STOP MONITORING", stopPending);
        return builder.build();
    }

    private void createNotificationChannels() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return;
        NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (manager == null) return;
        NotificationChannel monitor = new NotificationChannel(CHANNEL_MONITOR,
                "Bluetooth tracker monitoring", NotificationManager.IMPORTANCE_LOW);
        monitor.setDescription("Shows when Ciao Tracker is keeping a Bluetooth tracker connected.");
        monitor.setSound(null, null);
        manager.createNotificationChannel(monitor);
        NotificationChannel alarm = new NotificationChannel(CHANNEL_ALARM,
                "Find My Phone alert", NotificationManager.IMPORTANCE_HIGH);
        alarm.setDescription("Loud alert started by quickly pressing your Ciao tracker button twice.");
        alarm.enableVibration(true);
        alarm.setVibrationPattern(new long[]{0, 500, 250, 500, 250, 500});
        manager.createNotificationChannel(alarm);
        NotificationChannel battery = new NotificationChannel(CHANNEL_BATTERY,
                "Low tracker battery", NotificationManager.IMPORTANCE_DEFAULT);
        battery.setDescription("Warns when a connected Ciao tracker battery reaches your chosen level.");
        manager.createNotificationChannel(battery);
        NotificationChannel connections = new NotificationChannel(
                CHANNEL_CONNECTIONS, "Tracker connection alerts",
                NotificationManager.IMPORTANCE_DEFAULT
        );
        connections.setDescription("Alerts when a saved tracker connects or unexpectedly disconnects.");
        connections.enableVibration(true);
        manager.createNotificationChannel(connections);
        NotificationChannel updates = new NotificationChannel(
                CHANNEL_UPDATES, "Ciao Tracker updates", NotificationManager.IMPORTANCE_DEFAULT);
        updates.setDescription("Alerts when a newer Ciao Tracker release is available.");
        manager.createNotificationChannel(updates);
    }

    private Notification.Builder notificationBuilder(String channel) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) return new Notification.Builder(this, channel);
        return new Notification.Builder(this);
    }

    private int immutableFlag() {
        return Build.VERSION.SDK_INT >= Build.VERSION_CODES.M ? PendingIntent.FLAG_IMMUTABLE : 0;
    }

    private void raiseAlarmStreamVolume() {
        try {
            AudioManager manager = (AudioManager) getSystemService(AUDIO_SERVICE);
            if (manager == null || manager.isVolumeFixed()) return;
            int maximum = manager.getStreamMaxVolume(AudioManager.STREAM_ALARM);
            int current = manager.getStreamVolume(AudioManager.STREAM_ALARM);
            if (maximum <= 0 || current == maximum) return;

            // Persist before changing the setting so a forced service restart
            // can restore the user's level on the next start.
            boolean saved = getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                    .putInt(KEY_FIND_PREVIOUS_ALARM_VOLUME, current)
                    .putInt(KEY_FIND_FORCED_ALARM_VOLUME, maximum)
                    .commit();
            if (!saved) {
                throw new IllegalStateException("Could not save the previous alarm volume.");
            }
            manager.setStreamVolume(AudioManager.STREAM_ALARM, maximum, 0);
        } catch (SecurityException ex) {
            JSONObject e = event("error");
            put(e, "message", "Android did not allow Find My Phone to raise alarm volume: " + ex.getMessage());
            enqueueEvent(e);
        } catch (Exception ex) {
            JSONObject e = event("error");
            put(e, "message", "Could not raise Find My Phone alarm volume: " + ex.getMessage());
            enqueueEvent(e);
        }
    }

    private void restoreAlarmStreamVolume() {
        SharedPreferences preferences = getSharedPreferences(PREFS, MODE_PRIVATE);
        int previous = preferences.getInt(KEY_FIND_PREVIOUS_ALARM_VOLUME, -1);
        int forced = preferences.getInt(KEY_FIND_FORCED_ALARM_VOLUME, -1);
        try {
            AudioManager manager = (AudioManager) getSystemService(AUDIO_SERVICE);
            if (manager != null && !manager.isVolumeFixed() && previous >= 0 && forced >= 0) {
                int current = manager.getStreamVolume(AudioManager.STREAM_ALARM);
                // Respect any manual volume change made while the alert was active.
                if (current == forced && current != previous) {
                    manager.setStreamVolume(AudioManager.STREAM_ALARM, previous, 0);
                }
            }
        } catch (Exception ex) {
            JSONObject e = event("error");
            put(e, "message", "Could not restore the previous alarm volume: " + ex.getMessage());
            enqueueEvent(e);
        } finally {
            preferences.edit()
                    .remove(KEY_FIND_PREVIOUS_ALARM_VOLUME)
                    .remove(KEY_FIND_FORCED_ALARM_VOLUME)
                    .apply();
        }
    }

    private void restoreInterruptedAlarmVolume(SharedPreferences preferences) {
        int previous = preferences.getInt(KEY_FIND_PREVIOUS_ALARM_VOLUME, -1);
        int forced = preferences.getInt(KEY_FIND_FORCED_ALARM_VOLUME, -1);
        try {
            AudioManager manager = (AudioManager) getSystemService(AUDIO_SERVICE);
            if (manager != null && !manager.isVolumeFixed() && previous >= 0 && forced >= 0
                    && manager.getStreamVolume(AudioManager.STREAM_ALARM) == forced
                    && forced != previous) {
                manager.setStreamVolume(AudioManager.STREAM_ALARM, previous, 0);
            }
        } catch (Exception ignored) {
            // Android may restrict volume restoration under the current audio policy.
        } finally {
            preferences.edit()
                    .remove(KEY_FIND_PREVIOUS_ALARM_VOLUME)
                    .remove(KEY_FIND_FORCED_ALARM_VOLUME)
                    .apply();
        }
    }

    private void startPhoneAlarm(String address) {
        if (phoneAlarmActive) return;
        phoneAlarmActive = true;
        phoneAlarmAddress = address;
        // Use the alarm stream only; media and ringtone volumes are untouched.
        raiseAlarmStreamVolume();
        try {
            Uri alarmUri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_ALARM);
            if (alarmUri == null) alarmUri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION);
            if (alarmUri != null) {
                alarmPlayer = new MediaPlayer();
                alarmPlayer.setAudioAttributes(new AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_ALARM)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION).build());
                alarmPlayer.setDataSource(this, alarmUri);
                alarmPlayer.setLooping(true);
                alarmPlayer.setVolume(1.0f, 1.0f);
                alarmPlayer.prepare();
                alarmPlayer.start();
            }
        } catch (Exception ex) {
            if (alarmPlayer != null) { try { alarmPlayer.release(); } catch (Exception ignored) { } alarmPlayer = null; }
        }
        try {
            if (vibrator != null) {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    vibrator.vibrate(VibrationEffect.createWaveform(new long[]{0, 550, 250, 550, 300}, 0));
                } else {
                    vibrator.vibrate(new long[]{0, 550, 250, 550, 300}, 0);
                }
            }
        } catch (Exception ignored) { }
        showPhoneAlarmNotification();
        JSONObject e = event("find_phone_started"); put(e, "address", address); enqueueEvent(e);
    }

    private void showPhoneAlarmNotification() {
        Intent stop = new Intent(this, TrackerForegroundService.class).setAction(ACTION_STOP_ALARM);
        PendingIntent stopPending = PendingIntent.getService(this, 2, stop,
                PendingIntent.FLAG_UPDATE_CURRENT | immutableFlag());
        Intent launch = getPackageManager().getLaunchIntentForPackage(getPackageName());
        PendingIntent openApp = launch == null ? null : PendingIntent.getActivity(
                this, 3, launch, PendingIntent.FLAG_UPDATE_CURRENT | immutableFlag());
        Notification.Builder builder = notificationBuilder(CHANNEL_ALARM)
                .setSmallIcon(android.R.drawable.ic_dialog_alert)
                .setContentTitle("FIND MY PHONE")
                .setContentText("Your Ciao tracker is looking for this phone. Tap STOP when found.")
                .setOngoing(true)
                .setAutoCancel(false)
                .setCategory(Notification.CATEGORY_ALARM)
                .setPriority(Notification.PRIORITY_MAX)
                .addAction(android.R.drawable.ic_menu_close_clear_cancel, "STOP ALERT", stopPending);
        if (openApp != null) builder.setContentIntent(openApp);
        NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (manager != null) manager.notify(NOTIFICATION_ALARM, builder.build());
    }

    private void stopPhoneAlarm(boolean emit) {
        boolean wasActive = phoneAlarmActive;
        phoneAlarmActive = false;
        phoneAlarmAddress = "";
        if (alarmPlayer != null) {
            try { if (alarmPlayer.isPlaying()) alarmPlayer.stop(); } catch (Exception ignored) { }
            try { alarmPlayer.release(); } catch (Exception ignored) { }
            alarmPlayer = null;
        }
        try { if (vibrator != null) vibrator.cancel(); } catch (Exception ignored) { }
        restoreAlarmStreamVolume();
        NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (manager != null) manager.cancel(NOTIFICATION_ALARM);
        if (emit && wasActive) enqueueEvent(event("find_phone_stopped"));
    }

    private void processBatteryAlert(String address, int level) {
        if (level >= Math.min(100, batteryThreshold + 5)) {
            getSharedPreferences(PREFS, MODE_PRIVATE).edit().putBoolean("low_alerted_" + address, false).apply();
            return;
        }
        SharedPreferences preferences = getSharedPreferences(PREFS, MODE_PRIVATE);
        String key = "low_alerted_" + address;
        if (!batteryAlertsEnabled || level > batteryThreshold || preferences.getBoolean(key, false)) return;
        preferences.edit().putBoolean(key, true).apply();
        JSONObject e = event("low_battery_alert");
        put(e, "address", address); put(e, "battery", level); put(e, "threshold", batteryThreshold);
        enqueueEvent(e);
        showLowBatteryNotification(address, level);
    }

    private void showLowBatteryNotification(String address, int level) {
        Intent launch = getPackageManager().getLaunchIntentForPackage(getPackageName());
        PendingIntent openApp = launch == null ? null : PendingIntent.getActivity(
                this, 4, launch, PendingIntent.FLAG_UPDATE_CURRENT | immutableFlag());
        Notification.Builder builder = notificationBuilder(CHANNEL_BATTERY)
                .setSmallIcon(android.R.drawable.ic_dialog_info)
                .setContentTitle("Ciao Tracker battery low")
                .setContentText("Tracker " + address + " is at " + level + "%.")
                .setAutoCancel(true)
                .setPriority(Notification.PRIORITY_DEFAULT);
        if (openApp != null) builder.setContentIntent(openApp);
        NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (manager != null) manager.notify(NOTIFICATION_ALARM + 100 + Math.abs(address.hashCode() % 1000), builder.build());
    }

    private void stopForegroundCompat() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) stopForeground(STOP_FOREGROUND_REMOVE);
        else stopForeground(true);
    }

    @Override public void onTaskRemoved(Intent rootIntent) {
        // Users can opt out of keeping BLE connections while the Activity is closed.
        // Desired addresses remain persisted so opening the app resumes monitoring.
        if (!keepBackgroundMonitoring) {
            handler.removeCallbacks(batteryPollRunnable);
            for (String address : new HashSet<>(reconnectCallbacks.keySet())) cancelReconnect(address);
            for (String address : new HashSet<>(connectionTimeouts.keySet())) cancelConnectionTimeout(address);
            if (bridge != null) {
                try { bridge.disconnectAll(); } catch (Exception ignored) { }
            }
            stopPhoneAlarm(false);
            stopForegroundCompat();
            stopSelf();
        } else if (!desiredAddresses.isEmpty()) {
            ensureForeground("Monitoring " + desiredAddresses.size() + " saved tracker(s) in background");
            reconnectDesiredAddresses();
            scheduleBatteryPoll();
            scheduleBackgroundUpdateCheck();
        }
        super.onTaskRemoved(rootIntent);
    }

    @Override public void onDestroy() {
        if (activeInstance == this) activeInstance = null;
        stopPhoneAlarm(false);
        for (PendingButtonPress pending : pendingButtonPresses.values()) {
            if (pending.timeout != null) handler.removeCallbacks(pending.timeout);
        }
        pendingButtonPresses.clear();
        handler.removeCallbacks(batteryPollRunnable);
        handler.removeCallbacks(backgroundUpdateCheckRunnable);
        if (bridge != null) {
            try { bridge.disconnectAll(); } catch (Exception ignored) { }
        }
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) { return null; }
}
