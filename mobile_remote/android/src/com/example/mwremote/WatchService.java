package com.example.mwremote;

import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Map;
import javax.net.ssl.HttpsURLConnection;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/**
 * While the app is in the background, checks the computer's active runs and posts a
 * notification when a conversation ends or the model asks a question. In the default
 * mode it stops by itself once nothing is running; "always" keeps a slow check going.
 */
public final class WatchService extends Service {
    private static final String ACTIVE_URL = "https://remote.example.invalid/mw/api/runs/active";
    private volatile boolean running;
    private Thread worker;

    static void start(Context context) {
        SharedPreferences prefs = Alerts.prefs(context);
        if (prefs.getString("token", "").isEmpty() || !Alerts.granted(context)) return;
        boolean always = "always".equals(prefs.getString("mode", "active"));
        if (!always && "[]".equals(prefs.getString("active", "[]"))) return; // nothing to watch
        try { context.startForegroundService(new Intent(context, WatchService.class)); }
        catch (RuntimeException ignored) { /* background start not allowed right now */ }
    }

    static void stop(Context context) {
        context.stopService(new Intent(context, WatchService.class));
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (Build.VERSION.SDK_INT >= 29)
            startForeground(Alerts.WATCH_ID, Alerts.watching(this, "检查中…"), ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
        else startForeground(Alerts.WATCH_ID, Alerts.watching(this, "检查中…"));
        if (worker == null) {
            running = true;
            worker = new Thread(this::loop, "mw-watch");
            worker.start();
        }
        return START_NOT_STICKY;
    }

    @Override public void onDestroy() {
        running = false;
        if (worker != null) worker.interrupt();
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) { return null; }

    private static Map<String, Boolean> parse(JSONArray runs, Map<String, String> titles) {
        Map<String, Boolean> result = new HashMap<>();
        for (int i = 0; runs != null && i < runs.length(); i++) {
            JSONObject run = runs.optJSONObject(i);
            if (run == null) continue;
            String id = run.optString("id", run.optString("chat_id", ""));
            if (id.isEmpty()) id = run.optString("chat_id", "");
            if (!Alerts.safeId(id)) continue;
            result.put(id, run.optBoolean("waiting", false));
            String title = run.optString("title", "");
            if (!title.isEmpty()) titles.put(id, title);
        }
        return result;
    }

    private void loop() {
        SharedPreferences prefs = Alerts.prefs(this);
        Map<String, String> titles = new HashMap<>();
        Map<String, Boolean> known;
        try { known = parse(new JSONArray(prefs.getString("active", "[]")), titles); }
        catch (JSONException e) { known = new HashMap<>(); }
        long retry = 30000;
        int lastCount = -1;
        while (running) {
            String token = prefs.getString("token", "");
            boolean always = "always".equals(prefs.getString("mode", "active"));
            if (token.isEmpty() || !Alerts.granted(this) || (!always && known.isEmpty())) break;
            long wait = 15000;
            try {
                JSONObject data = new JSONObject(get(token));
                // Returning to the foreground or replacing the pairing may have
                // stopped this service while the previous request was in flight.
                if (!running || !token.equals(prefs.getString("token", ""))) break;
                JSONArray rows = data.getJSONArray("runs");
                Map<String, Boolean> now = parse(rows, titles);
                retry = 30000;
                for (Map.Entry<String, Boolean> old : known.entrySet())
                    if (!now.containsKey(old.getKey()))
                        Alerts.post(this, old.getKey(), "会话已结束", name(titles, old.getKey()) + " · 点按查看结果");
                for (Map.Entry<String, Boolean> run : now.entrySet())
                    if (run.getValue() && !Boolean.TRUE.equals(known.get(run.getKey())))
                        Alerts.post(this, run.getKey(), "模型在等你回答", name(titles, run.getKey()));
                known = now;
                prefs.edit().putString("active", rows.toString()).apply();
                if (now.isEmpty()) {
                    if (!always) break;
                    wait = 60000;
                }
                if (lastCount != now.size()) {
                    lastCount = now.size();
                    getSystemService(android.app.NotificationManager.class).notify(Alerts.WATCH_ID,
                            Alerts.watching(this, now.isEmpty() ? "暂无进行中的任务" : "进行中 " + now.size() + " 个任务"));
                }
            } catch (Unauthorized e) {
                break;
            } catch (IOException | JSONException e) {
                wait = retry;
                retry = Math.min(300000, retry * 2);
            }
            try { Thread.sleep(wait); } catch (InterruptedException e) { break; }
        }
        running = false;
        stopSelf();
    }

    private static String name(Map<String, String> titles, String id) {
        String title = titles.get(id);
        return "「" + (title == null || title.isEmpty() ? "会话" : title.length() > 40 ? title.substring(0, 40) + "…" : title) + "」";
    }

    private static final class Unauthorized extends IOException {}

    private static String get(String token) throws IOException {
        HttpsURLConnection connection = (HttpsURLConnection) new URL(ACTIVE_URL).openConnection();
        connection.setInstanceFollowRedirects(false);
        connection.setConnectTimeout(15000);
        connection.setReadTimeout(20000);
        connection.setUseCaches(false);
        connection.setRequestProperty("Authorization", "Bearer " + token);
        connection.setRequestProperty("Accept", "application/json");
        try {
            int status = connection.getResponseCode();
            if (status == HttpURLConnection.HTTP_UNAUTHORIZED) throw new Unauthorized();
            if (status != 200) throw new IOException("HTTP " + status);
            try (InputStream in = connection.getInputStream()) {
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                byte[] buffer = new byte[8192];
                int n, total = 0;
                while ((n = in.read(buffer)) > 0) {
                    total += n;
                    if (total > 2_000_000) throw new IOException("response too large");
                    out.write(buffer, 0, n);
                }
                return new String(out.toByteArray(), StandardCharsets.UTF_8);
            }
        } finally {
            connection.disconnect();
        }
    }
}
