package com.example.mwremote;

import android.content.Context;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.content.pm.Signature;
import android.os.Build;
import org.json.JSONObject;
import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.MessageDigest;
import java.util.HashSet;
import java.util.Set;

final class UpdateVerifier {
    static File directory(Context context) { return new File(context.getFilesDir(), "updates"); }
    static File apkFile(Context context, UpdatePolicy release) { return new File(directory(context), release.candidateName()); }
    static File metadataFile(Context context) { return new File(directory(context), "candidate.json"); }

    static UpdatePolicy parse(JSONObject obj) throws Exception {
        // Do not let JSONObject coerce decimals, booleans or numeric strings into version/size fields.
        Object code = obj.get("version_code"), size = obj.get("size");
        if (!(code instanceof Integer || code instanceof Long) || !(size instanceof Integer || size instanceof Long))
            throw new IllegalArgumentException("更新清单数值无效。");
        Object version = obj.get("version"), path = obj.get("apk"), hash = obj.get("sha256");
        if (!(version instanceof String) || !(path instanceof String) || !(hash instanceof String))
            throw new IllegalArgumentException("更新清单格式无效。");
        return new UpdatePolicy((String) version, ((Number) code).longValue(), (String) path,
                                (String) hash, ((Number) size).longValue());
    }

    static JSONObject metadata(UpdatePolicy release) throws Exception {
        return new JSONObject().put("version", release.version).put("version_code", release.versionCode)
                .put("apk", release.apk).put("sha256", release.sha256).put("size", release.size);
    }

    static UpdatePolicy readCandidate(Context context) throws Exception {
        File file = metadataFile(context);
        if (!file.isFile() || file.length() > 65536) throw new IOException("没有已校验的更新，请重新下载。");
        return parse(new JSONObject(new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8)));
    }

    static int signingFlags() {
        return Build.VERSION.SDK_INT >= 28 ? PackageManager.GET_SIGNING_CERTIFICATES : PackageManager.GET_SIGNATURES;
    }

    static long code(PackageInfo info) {
        return Build.VERSION.SDK_INT >= 28 ? info.getLongVersionCode() : info.versionCode;
    }

    static PackageInfo installed(Context context) throws Exception {
        return context.getPackageManager().getPackageInfo(context.getPackageName(), signingFlags());
    }

    private static Set<String> signers(PackageInfo info) throws Exception {
        Signature[] signatures;
        if (Build.VERSION.SDK_INT >= 28) {
            if (info.signingInfo == null) throw new IOException("无法核对 APP 签名。");
            if (info.signingInfo.hasMultipleSigners()) signatures = info.signingInfo.getApkContentsSigners();
            else {
                Signature[] history = info.signingInfo.getSigningCertificateHistory();
                if (history == null || history.length == 0) throw new IOException("无法核对 APP 签名。");
                // Require the current signing key to match; do not silently permit signing-key rotation.
                signatures = new Signature[] {history[history.length - 1]};
            }
        } else signatures = info.signatures;
        if (signatures == null || signatures.length == 0) throw new IOException("无法核对 APP 签名。");
        Set<String> result = new HashSet<>();
        for (Signature signature : signatures)
            result.add(UpdatePolicy.hex(MessageDigest.getInstance("SHA-256").digest(signature.toByteArray())));
        return result;
    }

    static void verify(Context context, File file, UpdatePolicy release) throws Exception {
        release.verifyFile(file);
        PackageInfo current = installed(context);
        PackageInfo archive = context.getPackageManager().getPackageArchiveInfo(file.getAbsolutePath(), signingFlags());
        if (archive == null) throw new IOException("安装包无法解析。");
        release.verifyIdentity(archive.packageName, code(archive), archive.versionName, code(current),
                               signers(current), signers(archive));
    }

    static File verifiedCandidate(Context context) throws Exception {
        UpdatePolicy release = readCandidate(context);
        File file = apkFile(context, release);
        verify(context, file, release);
        return file;
    }
}
