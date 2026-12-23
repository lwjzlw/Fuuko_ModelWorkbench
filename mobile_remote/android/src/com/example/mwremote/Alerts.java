package com.example.mwremote;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.os.Build;

/** Notification channels, preferences and the "open this chat" tap intent. */
final class Alerts {
    static final String CHANNEL_ALERTS = "mw_alerts";
    static final String CHANNEL_WATCH = "mw_watch";
    static final String EXTRA_CHAT = "com.example.mwremote.CHAT_ID";
    static final int WATCH_ID = 1;

    private Alerts() {}

    static SharedPreferences prefs(Context context) {
        return context.getSharedPreferences("mw-remote", Context.MODE_PRIVATE);
    }

    static boolean granted(Context context) {
        return Build.VERSION.SDK_INT < 33
                || context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED;
    }

    static void channels(Context context) {
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        NotificationChannel alerts = new NotificationChannel(CHANNEL_ALERTS, "任务提醒", NotificationManager.IMPORTANCE_HIGH);
        alerts.setDescription("电脑上的会话结束或模型提问时提醒");
        alerts.enableVibration(true);
        NotificationChannel watch = new NotificationChannel(CHANNEL_WATCH, "后台关注", NotificationManager.IMPORTANCE_MIN);
        watch.setDescription("APP 在后台检查电脑任务时显示");
        watch.setShowBadge(false);
        manager.createNotificationChannel(alerts);
        manager.createNotificationChannel(watch);
    }

    static boolean safeId(String id) {
        return id != null && id.matches("[A-Za-z0-9_-]{1,100}");
    }

    static PendingIntent open(Context context, String chatId) {
        Intent intent = new Intent(context, MainActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_REORDER_TO_FRONT);
        if (safeId(chatId)) intent.putExtra(EXTRA_CHAT, chatId);
        return PendingIntent.getActivity(context, chatId == null ? 0 : chatId.hashCode(), intent,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }

    static void post(Context context, String chatId, String title, String text) {
        if (!granted(context)) return;
        channels(context);
        Notification notification = new Notification.Builder(context, CHANNEL_ALERTS)
                .setSmallIcon(R.drawable.ic_notify)
                .setContentTitle(title)
                .setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(text))
                .setCategory(Notification.CATEGORY_MESSAGE)
                .setAutoCancel(true)
                .setContentIntent(open(context, chatId))
                .build();
        int id = chatId == null ? 2 : 1000 + (chatId.hashCode() & 0x3fffffff) % 100000;
        context.getSystemService(NotificationManager.class).notify(id, notification);
    }

    static Notification watching(Context context, String text) {
        channels(context);
        return new Notification.Builder(context, CHANNEL_WATCH)
                .setSmallIcon(R.drawable.ic_notify)
                .setContentTitle("MW 遥控正在关注电脑任务")
                .setContentText(text)
                .setOngoing(true)
                .setContentIntent(open(context, null))
                .build();
    }
}
