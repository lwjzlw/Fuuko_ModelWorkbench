package com.example.mwremote;

import android.content.Context;

/** Display the installed package's identity, including for update HTTP requests. */
final class AppVersion {
    static String userAgent(Context context) {
        try {
            String version = context.getPackageManager().getPackageInfo(context.getPackageName(), 0).versionName;
            if (version != null && version.matches("[0-9]+\\.[0-9]+\\.[0-9]+")) return "MWRemote/" + version;
        } catch (Exception ignored) { /* Do not invent an installed version. */ }
        return "MWRemote/unknown";
    }
}
