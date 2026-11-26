package com.example.mwremote;

import java.net.URI;
import java.security.SecureRandom;

/** A document capability protects the raw WebView interface, which exists in every frame. */
public final class NativeBridgeGuard {
    private final SecureRandom random = new SecureRandom();
    private volatile String current;

    public static boolean isAppDocument(String value) {
        try {
            URI uri = new URI(value);
            return "https".equalsIgnoreCase(uri.getScheme())
                    && "remote.example.invalid".equalsIgnoreCase(uri.getHost())
                    && uri.getRawUserInfo() == null && (uri.getPort() == -1 || uri.getPort() == 443)
                    && ("/mw/".equals(uri.getRawPath()) || "/mw/index.html".equals(uri.getRawPath()));
        } catch (Exception e) { return false; }
    }

    public synchronized String activate(String document) {
        current = null;
        if (!isAppDocument(document)) return null;
        byte[] bytes = new byte[32];
        random.nextBytes(bytes);
        current = UpdatePolicy.hex(bytes);
        return current;
    }

    public void invalidate() { current = null; }

    public boolean allows(String value) {
        String expected = current;
        return value != null && expected != null && expected.equals(value);
    }

    /** Executed only in the trusted main document; the capability remains in a closure. */
    public static String wrapper(String key) {
        if (key == null || !key.matches("[a-f0-9]{64}")) throw new IllegalArgumentException("invalid capability");
        return "(()=>{const p=window.__MWNativePort,k='" + key + "';"
                + "const api=Object.freeze({"
                + "setToken:v=>p.setToken(k,v),setActive:v=>p.setActive(k,v),"
                + "setWatchMode:v=>p.setWatchMode(k,v),notificationStatus:()=>p.notificationStatus(k),"
                + "requestNotifications:()=>p.requestNotifications(k),"
                + "openFile:(u,n,m,h)=>p.openFile(k,u,n,m,h),testNotification:()=>p.testNotification(k)});"
                + "Object.defineProperty(window,'MWNative',{value:api,configurable:true});"
                + "window.dispatchEvent(new Event('mw-native-ready'));})()";
    }
}
