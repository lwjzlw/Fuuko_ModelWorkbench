package com.example.mwremote;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.provider.Settings;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;
import org.json.JSONObject;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.util.concurrent.CancellationException;
import java.util.concurrent.atomic.AtomicBoolean;
import javax.net.ssl.HttpsURLConnection;

/** One user-triggered download, then Android's visible install confirmation. */
final class UpdateController {
    private static final int PERMISSION_REQUEST = 701;
    private static final int INSTALL_REQUEST = 702;
    private final Activity activity;
    private final Context context;
    private final SharedPreferences prefs;
    private final AtomicBoolean working = new AtomicBoolean(false);
    private final AtomicBoolean cancel = new AtomicBoolean(false);
    private volatile HttpsURLConnection connection;
    private volatile boolean destroyed;
    private boolean foreground;
    private boolean offered;
    private AlertDialog progressDialog;
    private AlertDialog readyDialog;
    private ProgressBar progressBar;
    private TextView progressText;

    UpdateController(Activity activity) {
        this.activity = activity;
        context = activity.getApplicationContext();
        prefs = context.getSharedPreferences("mw_update", Context.MODE_PRIVATE);
    }

    void requestUpdate() {
        if (working.get()) { toast("更新处理中，请稍候。"); return; }
        if (!working.compareAndSet(false, true)) return;
        // Every explicit download click checks the live manifest, including after a lost installer callback.
        // Only onActivityResult may resume the user's one pending permission request without a new download.
        setState("");
        offered = false;
        if (readyDialog != null) { readyDialog.dismiss(); readyDialog = null; }
        cancel.set(false);
        showProgress("正在检查更新…", true);
        new Thread(() -> {
            try {
                long deadline = System.nanoTime() + 120_000_000_000L;
                byte[] raw = readSmall(UpdatePolicy.MANIFEST_URL, 65536, deadline);
                UpdatePolicy release = UpdateVerifier.parse(new JSONObject(new String(raw, StandardCharsets.UTF_8)));
                long installed = UpdateVerifier.code(UpdateVerifier.installed(context));
                if (!release.isNewerThan(installed)) {
                    post(() -> { finishProgress(); toast("当前 APP 已是最新版本。"); });
                    return;
                }
                boolean cached = false;
                try {
                    UpdatePolicy previous = UpdateVerifier.readCandidate(context);
                    if (previous.sha256.equals(release.sha256) && previous.versionCode == release.versionCode) {
                        UpdateVerifier.verify(context, UpdateVerifier.apkFile(context, release), release);
                        cached = true;
                    }
                } catch (Exception ignored) { /* Download again; invalid private cache is never exposed. */ }
                if (!cached) download(release, deadline);
                checkCancelled(deadline);
                setState("ready");
                post(() -> { finishProgress(); offered = false; maybeOffer(); });
            } catch (Exception error) { failure(error); }
        }, "mw-update-download").start();
    }

    private HttpsURLConnection open(String url, long deadline) throws Exception {
        checkCancelled(deadline);
        HttpsURLConnection value = (HttpsURLConnection) new URL(url).openConnection();
        connection = value;
        value.setInstanceFollowRedirects(false);
        value.setConnectTimeout(10000);
        value.setReadTimeout(15000);
        value.setUseCaches(false);
        value.setRequestProperty("Cache-Control", "no-cache");
        value.setRequestProperty("Accept-Encoding", "identity");
        value.setRequestProperty("User-Agent", AppVersion.userAgent(context) + " (Android update)");
        // Never attach the workbench token, cookies, or a custom TLS trust handler.
        int code = value.getResponseCode();
        if (code != 200) {
            value.disconnect();
            throw new IOException(code >= 300 && code < 400 ? "更新地址发生跳转，已停止下载。" : "更新服务暂不可用，请稍后重试。");
        }
        return value;
    }

    private byte[] readSmall(String url, int limit, long deadline) throws Exception {
        HttpsURLConnection value = open(url, deadline);
        try {
            long expected = value.getContentLengthLong();
            if (expected > limit) throw new IOException("更新清单过大。");
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            try (InputStream input = value.getInputStream()) {
                byte[] buffer = new byte[4096];
                int count;
                while ((count = input.read(buffer)) != -1) {
                    checkCancelled(deadline);
                    if (out.size() + count > limit) throw new IOException("更新清单过大。");
                    out.write(buffer, 0, count);
                }
            }
            return out.toByteArray();
        } finally { value.disconnect(); connection = null; }
    }

    private void download(UpdatePolicy release, long deadline) throws Exception {
        File directory = UpdateVerifier.directory(context);
        if (!directory.isDirectory() && !directory.mkdirs()) throw new IOException("无法保存更新，请检查手机可用空间。");
        File part = new File(directory, "download.part");
        File metaPart = new File(directory, "candidate.part");
        HttpsURLConnection value = null;
        try {
            value = open(release.url(), deadline);
            long declared = value.getContentLengthLong();
            if (declared != -1 && declared != release.size) throw new IOException("下载大小与更新清单不符。");
            long total = 0;
            int lastPercent = -1;
            try (InputStream input = value.getInputStream(); FileOutputStream output = new FileOutputStream(part, false)) {
                byte[] buffer = new byte[32 * 1024];
                int count;
                while ((count = input.read(buffer)) != -1) {
                    checkCancelled(deadline);
                    total += count;
                    if (total > release.size) throw new IOException("安装包超过声明大小。");
                    output.write(buffer, 0, count);
                    int percent = (int) (total * 100 / release.size);
                    if (percent != lastPercent) {
                        lastPercent = percent;
                        post(() -> updateProgress("正在下载 " + release.version + "… " + percent + "%", percent));
                    }
                }
                output.getFD().sync();
            }
            checkCancelled(deadline);
            if (total != release.size) throw new IOException("下载不完整，请重试。");
            post(() -> updateProgress("正在核对安装包与签名…", 100));
            UpdateVerifier.verify(context, part, release);
            checkCancelled(deadline);
            byte[] metadata = UpdateVerifier.metadata(release).toString().getBytes(StandardCharsets.UTF_8);
            try (FileOutputStream output = new FileOutputStream(metaPart, false)) {
                output.write(metadata);
                output.getFD().sync();
            }
            File candidate = UpdateVerifier.apkFile(context, release);
            if (candidate.exists()) release.verifyFile(candidate);
            else Files.move(part.toPath(), candidate.toPath(), StandardCopyOption.ATOMIC_MOVE);
            Files.move(metaPart.toPath(), UpdateVerifier.metadataFile(context).toPath(), StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
        } finally {
            if (value != null) value.disconnect();
            connection = null;
            // Only app-owned partial downloads; the last verified candidate is kept for retry.
            if (part.exists()) part.delete();
            if (metaPart.exists()) metaPart.delete();
        }
    }

    private void checkCancelled(long deadline) throws IOException {
        if (cancel.get() || destroyed) throw new CancellationException();
        if (System.nanoTime() > deadline) throw new IOException("下载超时，请检查网络后重试。");
    }

    private void maybeOffer() {
        if (!foreground || destroyed || offered || working.get() || !"ready".equals(state())) return;
        try {
            UpdatePolicy release = UpdateVerifier.readCandidate(context);
            if (!release.isNewerThan(UpdateVerifier.code(UpdateVerifier.installed(context)))) {
                setState("");
                return;
            }
            offered = true;
            readyDialog = new AlertDialog.Builder(activity).setTitle("更新已下载")
                    .setMessage("MW 遥控 " + release.version + "\n安装包与签名已核对，继续打开系统安装确认。")
                    .setNegativeButton("稍后", null)
                    .setPositiveButton("安装更新", (dialog, which) -> beginInstall())
                    .create();
            readyDialog.show();
        } catch (Exception error) { setState(""); toast("更新文件不可用，请重新下载。"); }
    }

    private void beginInstall() {
        if (!working.compareAndSet(false, true)) return;
        showProgress("正在核对安装包…", false);
        new Thread(() -> {
            try {
                UpdatePolicy release = UpdateVerifier.readCandidate(context);
                UpdateVerifier.verify(context, UpdateVerifier.apkFile(context, release), release);
                post(() -> {
                    finishProgress();
                    if (!foreground) { offered = false; return; }
                    launchInstaller(release);
                });
            } catch (Exception error) { failure(error); }
        }, "mw-update-verify").start();
    }

    private void launchInstaller(UpdatePolicy release) {
        try {
            if (!context.getPackageManager().canRequestPackageInstalls()) {
                setState("permission");
                toast("请允许 MW 遥控安装更新，然后返回。");
                activity.startActivityForResult(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:" + context.getPackageName())), PERMISSION_REQUEST);
                return;
            }
            setState("installing");
            Intent intent = new Intent(Intent.ACTION_INSTALL_PACKAGE);
            Uri uri = Uri.parse(release.contentUri());
            intent.setDataAndType(uri, "application/vnd.android.package-archive");
            intent.setClipData(ClipData.newRawUri(release.displayName(), uri));
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
            intent.putExtra(Intent.EXTRA_RETURN_RESULT, true);
            activity.startActivityForResult(intent, INSTALL_REQUEST);
        } catch (Exception error) {
            setState("ready");
            toast("无法打开系统安装页面，可稍后重新点击下载更新。");
        }
    }

    void onActivityResult(int requestCode, int resultCode) {
        if (requestCode == PERMISSION_REQUEST && "permission".equals(state())) {
            setState("ready");
            offered = true;
            if (context.getPackageManager().canRequestPackageInstalls()) {
                // The user explicitly returned from granting this app permission; resume exactly once.
                foreground = true;
                beginInstall();
            } else toast("未允许安装。更新包已保留，允许后可重试。");
        } else if (requestCode == INSTALL_REQUEST && "installing".equals(state())) {
            setState(resultCode == Activity.RESULT_OK ? "" : "ready");
            offered = true;
            if (resultCode != Activity.RESULT_OK) toast("安装未完成，更新包已保留。");
        }
    }

    void onResume() { foreground = true; maybeOffer(); }
    void onPause() { foreground = false; }
    void onDestroy() {
        destroyed = true;
        cancel.set(true);
        HttpsURLConnection active = connection;
        if (active != null) active.disconnect();
        if (progressDialog != null) progressDialog.dismiss();
        if (readyDialog != null) readyDialog.dismiss();
    }

    private void showProgress(String text, boolean cancellable) {
        LinearLayout box = new LinearLayout(activity);
        box.setOrientation(LinearLayout.VERTICAL);
        int padding = Math.round(24 * activity.getResources().getDisplayMetrics().density);
        box.setPadding(padding, padding, padding, padding / 2);
        progressText = new TextView(activity);
        progressText.setText(text);
        box.addView(progressText);
        progressBar = new ProgressBar(activity, null, android.R.attr.progressBarStyleHorizontal);
        progressBar.setIndeterminate(true);
        box.addView(progressBar);
        AlertDialog.Builder builder = new AlertDialog.Builder(activity).setTitle("APP 更新").setView(box).setCancelable(false);
        if (cancellable) builder.setNegativeButton("取消", (dialog, which) -> {
            cancel.set(true);
            HttpsURLConnection active = connection;
            if (active != null) active.disconnect();
        });
        progressDialog = builder.create();
        progressDialog.show();
    }

    private void updateProgress(String text, int percent) {
        if (progressDialog != null && progressDialog.isShowing()) {
            progressText.setText(text);
            progressBar.setIndeterminate(false);
            progressBar.setProgress(percent);
        }
    }

    private void finishProgress() {
        working.set(false);
        if (progressDialog != null) { progressDialog.dismiss(); progressDialog = null; }
    }

    private void failure(Exception error) {
        post(() -> {
            finishProgress();
            if (cancel.get() || error instanceof CancellationException) {
                if (foreground) toast("已取消更新下载。");
                return;
            }
            String message = error.getMessage();
            if (message == null || message.length() > 180 || !message.matches(".*[\\u4e00-\\u9fff].*"))
                message = "更新未完成，请检查网络后重试。";
            if (foreground) new AlertDialog.Builder(activity).setTitle("更新未完成").setMessage(message)
                    .setPositiveButton("重试", (dialog, which) -> requestUpdate()).setNegativeButton("关闭", null).show();
        });
    }

    private void post(Runnable action) { activity.runOnUiThread(() -> { if (!destroyed) action.run(); }); }
    private void toast(String text) { if (!destroyed) Toast.makeText(activity, text, Toast.LENGTH_LONG).show(); }
    private String state() { return prefs.getString("state", ""); }
    private void setState(String value) { prefs.edit().putString("state", value).commit(); }
}
