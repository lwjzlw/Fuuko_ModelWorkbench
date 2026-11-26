package com.example.mwremote;

import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.widget.Toast;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.Locale;
import java.util.UUID;
import javax.net.ssl.HttpsURLConnection;

/** Temporary copies of computer files: download by ticket URL, open in the PDF reader or hand to another app. */
final class Files {
    static final String AUTHORITY = "com.example.mwremote.files";
    private static final long MAX_BYTES = 200L * 1024 * 1024;
    private static final long KEEP_MS = 24L * 60 * 60 * 1000;

    private Files() {}

    static File dir(Context context) {
        File dir = new File(context.getCacheDir(), "shared");
        dir.mkdirs();
        return dir;
    }

    /** A plain file name inside the shared cache; null for anything that is not. */
    static File cached(Context context, String name) {
        if (name == null || name.isEmpty() || name.contains("/") || name.contains("\\") || name.startsWith(".")) return null;
        File file = new File(dir(context), name);
        return file.isFile() ? file : null;
    }

    static boolean ticketUrl(String url) {
        try {
            Uri uri = Uri.parse(url);
            return "https".equals(uri.getScheme()) && "remote.example.invalid".equalsIgnoreCase(uri.getHost())
                    && uri.getUserInfo() == null && (uri.getPort() == -1 || uri.getPort() == 443)
                    && uri.getPath() != null && uri.getPath().startsWith("/mw/api/file/view/") && !uri.getPath().contains("..");
        } catch (RuntimeException e) {
            return false;
        }
    }

    private static String safeName(String name) {
        String clean = name == null ? "" : name.replaceAll("[\\\\/:*?\"<>|\\p{Cntrl}]", "_").trim();
        while (clean.startsWith(".")) clean = clean.substring(1);
        if (clean.isEmpty()) clean = "file";
        return clean.length() > 120 ? clean.substring(clean.length() - 120) : clean;
    }

    /** Download on a background thread, then (on the UI thread) open as requested. */
    static void fetchAndOpen(Activity activity, String url, String name, String mime, String how) {
        if (!ticketUrl(url)) { toast(activity, "文件链接无效，请重新打开文件。"); return; }
        toast(activity, "正在从电脑取文件…");
        new Thread(() -> {
            // Two files with the same display name, or rapid repeated opens, must not share a .part file.
            File target = new File(dir(activity), UUID.randomUUID().toString().replace("-", "") + "_" + safeName(name));
            try {
                File[] old = dir(activity).listFiles();
                long now = System.currentTimeMillis();
                if (old != null) for (File f : old) if (now - f.lastModified() > KEEP_MS) f.delete();
                download(url, target);
                activity.runOnUiThread(() -> {
                    if (activity.isFinishing() || activity.isDestroyed()) return;
                    if ("pdf".equals(how)) {
                        activity.startActivity(new Intent(activity, PdfViewerActivity.class)
                                .putExtra(PdfViewerActivity.EXTRA_FILE, target.getName())
                                .putExtra(PdfViewerActivity.EXTRA_NAME, name));
                    } else openWith(activity, target, mime);
                });
            } catch (IOException e) {
                target.delete();
                activity.runOnUiThread(() -> toast(activity, "文件下载失败：" + (e.getMessage() == null ? "网络中断" : e.getMessage())));
            }
        }, "mw-file").start();
    }

    private static void download(String url, File target) throws IOException {
        HttpsURLConnection connection = (HttpsURLConnection) new URL(url).openConnection();
        connection.setInstanceFollowRedirects(false);
        connection.setConnectTimeout(15000);
        connection.setReadTimeout(60000);
        File partial = new File(target.getPath() + ".part");
        try {
            int status = connection.getResponseCode();
            if (status == HttpURLConnection.HTTP_NOT_FOUND) throw new IOException("链接已过期，请重新打开文件");
            if (status != 200) throw new IOException("HTTP " + status);
            long expected = connection.getContentLengthLong();
            if (expected > MAX_BYTES) throw new IOException("文件超过 200 MiB");
            long total = 0;
            try (InputStream in = connection.getInputStream(); OutputStream out = new FileOutputStream(partial)) {
                byte[] buffer = new byte[64 * 1024];
                int n;
                while ((n = in.read(buffer)) > 0) {
                    total += n;
                    if (total > MAX_BYTES) throw new IOException("文件超过 200 MiB");
                    out.write(buffer, 0, n);
                }
            }
            if (expected >= 0 && total != expected) throw new IOException("下载不完整，请重试");
            if (target.exists()) target.delete();
            if (!partial.renameTo(target)) throw new IOException("无法保存临时文件");
        } finally {
            connection.disconnect();
            if (partial.exists()) partial.delete();
        }
    }

    static String typeOf(File file, String mime) {
        if (mime != null && !mime.isEmpty() && !mime.startsWith("application/octet-stream")) return mime.split(";")[0].trim();
        String name = file.getName().toLowerCase(Locale.ROOT);
        int dot = name.lastIndexOf('.');
        String guess = dot < 0 ? null : android.webkit.MimeTypeMap.getSingleton().getMimeTypeFromExtension(name.substring(dot + 1));
        return guess == null ? "*/*" : guess;
    }

    static void openWith(Activity activity, File file, String mime) {
        Uri uri = Uri.parse("content://" + AUTHORITY + "/" + Uri.encode(file.getName()));
        String type = typeOf(file, mime);
        Intent view = new Intent(Intent.ACTION_VIEW).setDataAndType(uri, type)
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        view.setClipData(ClipData.newRawUri(file.getName(), uri));
        try { activity.startActivity(Intent.createChooser(view, "用其他应用打开").addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)); }
        catch (ActivityNotFoundException e) { toast(activity, "手机上没有能打开这类文件的应用"); }
    }

    static void toast(Context context, String text) {
        Toast.makeText(context, text, Toast.LENGTH_SHORT).show();
    }
}
