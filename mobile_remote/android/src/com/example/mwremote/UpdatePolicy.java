package com.example.mwremote;

import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.net.URI;
import java.nio.file.Files;
import java.security.MessageDigest;
import java.util.Locale;
import java.util.Set;

/** Platform-independent update validation; also exercised with a desktop JVM. */
public final class UpdatePolicy {
    public static final String PACKAGE = "com.example.mwremote";
    public static final String BASE = "https://remote.example.invalid/mw/";
    public static final String MANIFEST_URL = BASE + "release.json";
    public static final long MAX_APK_BYTES = 64L * 1024 * 1024;
    public final String version;
    public final long versionCode;
    public final String apk;
    public final String sha256;
    public final long size;

    public UpdatePolicy(String version, long versionCode, String apk, String sha256, long size) {
        if (version == null || !version.matches("[0-9]{1,6}\\.[0-9]{1,6}\\.[0-9]{1,6}"))
            throw new IllegalArgumentException("更新版本格式无效。");
        if (versionCode < 1 || versionCode > Integer.MAX_VALUE)
            throw new IllegalArgumentException("更新版本号无效。");
        if (!("download/mw-remote-" + version + ".apk").equals(apk))
            throw new IllegalArgumentException("更新地址无效。");
        if (sha256 == null || !sha256.matches("[a-fA-F0-9]{64}"))
            throw new IllegalArgumentException("更新校验码无效。");
        if (size < 1 || size > MAX_APK_BYTES)
            throw new IllegalArgumentException("安装包大小无效。");
        this.version = version;
        this.versionCode = versionCode;
        this.apk = apk;
        this.sha256 = sha256.toLowerCase(Locale.ROOT);
        this.size = size;
    }

    public static boolean isDownloadUrl(String raw) {
        try {
            URI uri = new URI(raw);
            return "https".equalsIgnoreCase(uri.getScheme())
                    && "remote.example.invalid".equalsIgnoreCase(uri.getHost())
                    && (uri.getPort() == -1 || uri.getPort() == 443)
                    && uri.getRawUserInfo() == null && uri.getRawQuery() == null && uri.getRawFragment() == null
                    && uri.getRawPath() != null
                    && uri.getRawPath().matches("/mw/download/mw-remote-[0-9]{1,6}\\.[0-9]{1,6}\\.[0-9]{1,6}\\.apk");
        } catch (Exception e) { return false; }
    }

    public String url() { return BASE + apk; }
    public boolean isNewerThan(long installedCode) { return versionCode > installedCode; }
    public String displayName() { return "mw-remote-" + version + ".apk"; }
    public String candidateName() { return "mw-remote-" + version + "-" + versionCode + "-" + sha256 + ".apk"; }
    public String contentUri() {
        return "content://com.example.mwremote.updates/" + versionCode + "/" + sha256 + "/" + displayName();
    }
    public boolean matchesContentUri(String uri) { return contentUri().equals(uri); }

    public void verifyFile(File file) throws IOException {
        // Android can alias its /data/user/0 parent; only the APK itself must not be a symlink.
        if (!file.isFile() || file.length() != size || Files.isSymbolicLink(file.toPath()))
            throw new IOException("安装包大小或位置不符，请重新下载。");
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            long count = 0;
            byte[] buffer = new byte[32 * 1024];
            try (FileInputStream input = new FileInputStream(file)) {
                int n;
                while ((n = input.read(buffer)) != -1) {
                    count += n;
                    if (count > size) throw new IOException("安装包大小不符。");
                    digest.update(buffer, 0, n);
                }
            }
            if (count != size || !hex(digest.digest()).equals(sha256))
                throw new IOException("安装包校验失败，请重新下载。");
        } catch (java.security.NoSuchAlgorithmException e) { throw new IOException("无法校验安装包。", e); }
    }

    public void verifyIdentity(String packageName, long code, String name, long installedCode,
                               Set<String> currentSigners, Set<String> archiveSigners) {
        if (!PACKAGE.equals(packageName) || code != versionCode || !version.equals(name))
            throw new IllegalArgumentException("安装包身份或版本与更新说明不符。");
        if (!isNewerThan(installedCode)) throw new IllegalArgumentException("当前 APP 已是此版本或更新版本。");
        if (currentSigners == null || currentSigners.isEmpty() || !currentSigners.equals(archiveSigners))
            throw new IllegalArgumentException("安装包签名与当前 APP 不符。");
    }

    public static String hex(byte[] bytes) {
        StringBuilder out = new StringBuilder(bytes.length * 2);
        for (byte b : bytes) out.append(String.format(Locale.ROOT, "%02x", b & 255));
        return out.toString();
    }
}
