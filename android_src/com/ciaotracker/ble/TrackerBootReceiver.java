package com.ciaotracker.ble;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.Build;

import java.util.Set;

/** Restores saved tracker monitoring only when the user enables startup behavior. */
public final class TrackerBootReceiver extends BroadcastReceiver {
    private static final String PREFS = "ciao_tracker_background";
    private static final String KEY_START_AT_BOOT = "start_service_at_boot";
    private static final String KEY_DESIRED = "desired_addresses";

    @Override public void onReceive(Context context, Intent intent) {
        if (intent == null || !Intent.ACTION_BOOT_COMPLETED.equals(intent.getAction())) return;
        SharedPreferences preferences = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        if (!preferences.getBoolean(KEY_START_AT_BOOT, false)) return;
        Set<String> desired = preferences.getStringSet(KEY_DESIRED, null);
        if (desired == null || desired.isEmpty()) return;

        Intent service = new Intent(context, TrackerForegroundService.class);
        service.setAction(TrackerForegroundService.ACTION_BOOT_RESTORE);
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(service);
            } else {
                context.startService(service);
            }
        } catch (Exception ignored) {
            // A later manual launch can recover the saved monitoring list.
        }
    }
}
