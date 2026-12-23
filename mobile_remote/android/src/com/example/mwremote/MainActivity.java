package com.example.mwremote;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.res.Configuration;
import android.graphics.Color;
import android.graphics.Bitmap;
import android.graphics.drawable.ColorDrawable;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Build;
import android.os.Bundle;
import android.provider.Settings;
import android.view.Gravity;
import android.view.View;
import android.view.Window;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.content.ClipData;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.ServiceWorkerClient;
import android.webkit.ServiceWorkerController;
import android.webkit.ServiceWorkerWebSettings;
import android.webkit.SslErrorHandler;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;
import java.io.ByteArrayInputStream;
import java.util.Collections;
import java.util.Locale;
import org.json.JSONObject;

/** Independent remote for the desktop Model Workbench; background checks only for task notifications. */
public final class MainActivity extends Activity {
    private static final String START_URL = "https://remote.example.invalid/mw/";
    private WebView web;
    private WorkspaceBar workspace;
    private LinearLayout errorPanel;
    private TextView errorMessage;
    private Button retryButton;
    private boolean pageReady;
    private boolean resumed;
    private UpdateController updates;
    private static final int FILE_REQUEST = 703;
    private static final int NOTIFY_REQUEST = 704;
    private ValueCallback<Uri[]> fileCallback;
    private String pendingChat;
    private final NativeBridgeGuard bridgeGuard = new NativeBridgeGuard();

    @Override public void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        // Route launcher starts before creating a remote WebView. Notifications and
        // explicit Workstation intents must still open their desktop destination.
        Intent launch = getIntent();
        if (savedInstanceState == null && launch != null && Intent.ACTION_MAIN.equals(launch.getAction())
                && chatFrom(launch) == null && Alerts.prefs(this).getBoolean("open_mobile", true)) {
            WatchService.start(this); // No-op unless an existing task or explicit watch needs it.
            startActivity(new Intent(this, PhoneActivity.class)
                    .addFlags(Intent.FLAG_ACTIVITY_REORDER_TO_FRONT | Intent.FLAG_ACTIVITY_SINGLE_TOP));
            finish();
            return;
        }
        WebView.setWebContentsDebuggingEnabled(false);
        FrameLayout frame = new FrameLayout(this);
        web = new WebView(this);
        frame.addView(web, new FrameLayout.LayoutParams(-1, -1));
        errorPanel = new LinearLayout(this);
        errorPanel.setOrientation(LinearLayout.VERTICAL);
        errorPanel.setGravity(Gravity.CENTER);
        int padding = Math.round(28 * getResources().getDisplayMetrics().density);
        errorPanel.setPadding(padding, padding, padding, padding);
        errorMessage = new TextView(this);
        errorMessage.setText("暂时无法连接");
        errorMessage.setTextSize(17);
        errorMessage.setGravity(Gravity.CENTER);
        errorPanel.addView(errorMessage, new LinearLayout.LayoutParams(-1, -2));
        retryButton = new Button(this);
        retryButton.setText("重试");
        retryButton.setOnClickListener(v -> {
            errorPanel.setVisibility(View.GONE);
            web.loadUrl(START_URL);
        });
        LinearLayout.LayoutParams retryParams = new LinearLayout.LayoutParams(-2, -2);
        retryParams.topMargin = Math.round(14 * getResources().getDisplayMetrics().density);
        errorPanel.addView(retryButton, retryParams);
        errorPanel.setVisibility(View.GONE);
        frame.addView(errorPanel, new FrameLayout.LayoutParams(-1, -1));
        updates = new UpdateController(this);
        workspace = new WorkspaceBar(this, web, false, updates, () -> pageReady && resumed);
        setContentView(workspace.wrap(frame));
        applySystemTheme(getResources().getConfiguration());

        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(true); // files picked for upload come back as content:// URIs
        settings.setAllowFileAccessFromFileURLs(false);
        settings.setAllowUniversalAccessFromFileURLs(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setJavaScriptCanOpenWindowsAutomatically(false);
        settings.setSupportMultipleWindows(false);
        settings.setMediaPlaybackRequiresUserGesture(true);
        settings.setSafeBrowsingEnabled(true);
        settings.setUserAgentString(settings.getUserAgentString() + " " + AppVersion.userAgent(this));
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, false);
        // The raw interface is present in all frames. Every operation requires a per-document
        // capability; only the app's root main document receives the public MWNative wrapper.
        web.addJavascriptInterface(new Bridge(), "__MWNativePort");
        web.setWebChromeClient(new WebChromeClient() {
            @Override public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (fileCallback != null) fileCallback.onReceiveValue(null);
                fileCallback = callback;
                Intent pick = new Intent(Intent.ACTION_GET_CONTENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*")
                        .putExtra(Intent.EXTRA_ALLOW_MULTIPLE, params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE);
                try { startActivityForResult(Intent.createChooser(pick, "选择文件或图片"), FILE_REQUEST); }
                catch (ActivityNotFoundException e) { fileCallback = null; return false; }
                return true;
            }
        });
        Alerts.channels(this);
        pendingChat = chatFrom(getIntent());
        if (Build.VERSION.SDK_INT >= 33 && !Alerts.granted(this) && !Alerts.prefs(this).getBoolean("asked", false)) {
            Alerts.prefs(this).edit().putBoolean("asked", true).apply();
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, NOTIFY_REQUEST);
        }
        ServiceWorkerController controller = ServiceWorkerController.getInstance();
        ServiceWorkerWebSettings worker = controller.getServiceWorkerWebSettings();
        worker.setAllowContentAccess(false);
        worker.setAllowFileAccess(false);
        controller.setServiceWorkerClient(new ServiceWorkerClient() {
            @Override public WebResourceResponse shouldInterceptRequest(WebResourceRequest request) {
                return trusted(request.getUrl()) ? null : blocked();
            }
        });
        web.setWebViewClient(new WebViewClient() {
            @Override public void onPageStarted(WebView view, String url, Bitmap favicon) {
                bridgeGuard.invalidate();
                pageReady = false;
            }
            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                if (trusted(request.getUrl()) && UpdatePolicy.isDownloadUrl(request.getUrl().toString())) {
                    if (request.isForMainFrame() && request.hasGesture()) updates.requestUpdate();
                    return true;
                }
                if (trusted(request.getUrl())) return false;
                if (request.isForMainFrame() && request.hasGesture()) openExternal(request.getUrl());
                return true;
            }

            @Override public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                // Sub-resources may come from any HTTPS host so opened HTML reports (CDN scripts, fonts, images)
                // render; the app page itself is still limited to its own origin by the server's CSP.
                if (trusted(request.getUrl())) return null;
                return !request.isForMainFrame() && "https".equalsIgnoreCase(request.getUrl().getScheme()) ? null : blocked();
            }

            @Override public void onPageFinished(WebView view, String url) {
                pageReady = NativeBridgeGuard.isAppDocument(url) && url.equals(view.getUrl());
                String capability = bridgeGuard.activate(pageReady ? url : "");
                if (capability != null) view.evaluateJavascript(NativeBridgeGuard.wrapper(capability), value -> {
                    if (!bridgeGuard.allows(capability)) return;
                    view.evaluateJavascript("if(typeof window.mwWorkspaceMenu==='function'){document.documentElement.classList.add('native-menu');if(window.mwWorkspaceMenu.shared)document.documentElement.classList.add('shared-menu')}",null);
                    // A late page load can finish after the user switched to Mobile.
                    event(errorPanel.getVisibility() != View.VISIBLE && resumed ? "mw-resume" : "mw-pause");
                    openPendingChat();
                    workspace.openPendingMenu();
                });
            }

            @Override public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) showError();
            }

            @Override public void onReceivedHttpError(WebView view, WebResourceRequest request, WebResourceResponse response) {
                if (request.isForMainFrame() && response.getStatusCode() >= 400) showError();
            }

            @Override public void onReceivedSslError(WebView view, SslErrorHandler handler, SslError error) {
                handler.cancel();
                showError();
            }
        });
        web.loadUrl(START_URL);
    }

    private static boolean trusted(Uri uri) {
        if (!"https".equalsIgnoreCase(uri.getScheme()) || !"remote.example.invalid".equalsIgnoreCase(uri.getHost())) return false;
        if (uri.getUserInfo() != null || (uri.getPort() != -1 && uri.getPort() != 443)) return false;
        String path = uri.getPath();
        String encoded = uri.getEncodedPath();
        if (path == null || encoded == null || !path.startsWith("/mw/") || path.indexOf('\\') >= 0) return false;
        String low = encoded.toLowerCase(Locale.ROOT);
        if (low.contains("%2f") || low.contains("%5c") || low.contains("%2e")) return false;
        for (String part : path.split("/")) if (".".equals(part) || "..".equals(part)) return false;
        return true;
    }

    private static WebResourceResponse blocked() {
        return new WebResourceResponse("text/plain", "UTF-8", 403, "Forbidden", Collections.emptyMap(),
                new ByteArrayInputStream(new byte[0]));
    }

    private void showError() {
        bridgeGuard.invalidate();
        pageReady = false;
        runOnUiThread(() -> errorPanel.setVisibility(View.VISIBLE));
    }

    private void openExternal(Uri uri) {
        String scheme = uri.getScheme();
        if (!"https".equalsIgnoreCase(scheme) && !"http".equalsIgnoreCase(scheme)) return;
        new AlertDialog.Builder(this).setTitle("在浏览器打开链接？")
                .setMessage(uri.getHost() == null ? "外部网页" : uri.getHost())
                .setNegativeButton("取消", null)
                .setPositiveButton("打开", (dialog, which) -> {
                    try { startActivity(new Intent(Intent.ACTION_VIEW, uri).addCategory(Intent.CATEGORY_BROWSABLE)); }
                    catch (ActivityNotFoundException e) { Toast.makeText(this, "没有可用的浏览器", Toast.LENGTH_SHORT).show(); }
                }).show();
    }

    private void event(String name) {
        if (web != null && pageReady && trusted(Uri.parse(web.getUrl() == null ? "" : web.getUrl())))
            web.evaluateJavascript("window.dispatchEvent(new Event('" + name + "'));", null);
    }

    private static String chatFrom(Intent intent) {
        String id = intent == null ? null : intent.getStringExtra(Alerts.EXTRA_CHAT);
        return Alerts.safeId(id) ? id : null;
    }

    private void openPendingChat() {
        if (pendingChat == null || web == null || !pageReady) return;
        String id = pendingChat;
        pendingChat = null;
        web.evaluateJavascript("window.dispatchEvent(new CustomEvent('mw-open',{detail:'" + id + "'}));", null);
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        String id = chatFrom(intent);
        if (id != null) { pendingChat = id; openPendingChat(); }
    }

    /** Called from the page; runs on a WebView binder thread. */
    private final class Bridge {
        @JavascriptInterface public void setToken(String capability, String token) {
            if (!bridgeGuard.allows(capability)) return;
            String next = token == null ? "" : token.trim();
            android.content.SharedPreferences prefs = Alerts.prefs(MainActivity.this);
            if (!next.equals(prefs.getString("token", ""))) {
                WatchService.stop(MainActivity.this);
                prefs.edit().putString("token", next).remove("active").apply();
            }
        }
        @JavascriptInterface public void setActive(String capability, String runs) {
            if (!bridgeGuard.allows(capability)) return;
            try { new org.json.JSONArray(runs); } catch (Exception e) { return; }
            Alerts.prefs(MainActivity.this).edit().putString("active", runs).apply();
        }
        @JavascriptInterface public void setWatchMode(String capability, String mode) {
            if (!bridgeGuard.allows(capability)) return;
            Alerts.prefs(MainActivity.this).edit().putString("mode", "always".equals(mode) ? "always" : "active").apply();
        }
        @JavascriptInterface public String notificationStatus(String capability) {
            if (!bridgeGuard.allows(capability)) return "{}";
            try {
                return new JSONObject().put("granted", Alerts.granted(MainActivity.this))
                        .put("bridge_guarded", true)
                        .put("mode", Alerts.prefs(MainActivity.this).getString("mode", "active")).toString();
            } catch (Exception e) { return "{}"; }
        }
        @JavascriptInterface public void requestNotifications(String capability) {
            if (!bridgeGuard.allows(capability)) return;
            runOnUiThread(() -> {
                if (!bridgeGuard.allows(capability)) return;
                if (Build.VERSION.SDK_INT >= 33 && !Alerts.granted(MainActivity.this) && (shouldShowRequestPermissionRationale(Manifest.permission.POST_NOTIFICATIONS) || !Alerts.prefs(MainActivity.this).getBoolean("asked_again", false))) {
                    Alerts.prefs(MainActivity.this).edit().putBoolean("asked_again", true).apply();
                    requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, NOTIFY_REQUEST);
                } else {
                    startActivity(new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName()));
                }
            });
        }
        @JavascriptInterface public void openFile(String capability, String url, String name, String mime, String how) {
            if (!bridgeGuard.allows(capability)) return;
            runOnUiThread(() -> { if (bridgeGuard.allows(capability)) Files.fetchAndOpen(MainActivity.this, url, name, mime, "pdf".equals(how) ? "pdf" : "external"); });
        }
        @JavascriptInterface public void testNotification(String capability) {
            if (!bridgeGuard.allows(capability)) return;
            Alerts.post(MainActivity.this, null, "MW 遥控通知测试", "会话结束或模型提问时，会像这样提醒你。");
        }
    }

    @Override protected void onResume() {
        super.onResume();
        if (web == null) return;
        Alerts.prefs(this).edit().putBoolean("open_mobile", false).apply();
        resumed = true;
        applySystemTheme(getResources().getConfiguration());
        WatchService.stop(this); // in the foreground the page itself shows reminders
        if (web != null) {
            web.resumeTimers();
            web.onResume();
            event("mw-resume");
        }
        if (updates != null) updates.onResume();
        if (workspace != null) workspace.refresh();
    }

    @Override protected void onPause() {
        resumed = false;
        if (web != null) WatchService.start(this);
        if (updates != null) updates.onPause();
        event("mw-pause");
        if (web != null) {
            web.onPause();
            // pauseTimers() would also freeze the on-device workspace in this process.
        }
        super.onPause();
    }

    // Back (button or side swipe) closes one layer at a time: the page (web 1.9+) closes its open dialog, file preview
    // or settings, or goes from a chat back to the list, and says so; only on the list does the app go to the background.
    // Older pages fall back to the WebView history. History alone is not enough: Chromium skips entries the page added
    // without a user gesture (a chat restored at start-up or opened from a notification), so back left the app.
    @Override public void onBackPressed() {
        if (web == null) { moveTaskToBack(true); return; }
        web.evaluateJavascript(
            "(function(){try{return typeof window.mwBack==='function'?(window.mwBack()?'handled':'root'):'legacy';}catch(e){return 'legacy';}})()",
            value -> {
                if ("\"handled\"".equals(value)) return;
                if (!"\"root\"".equals(value) && web != null && web.canGoBack()) web.goBack();
                else moveTaskToBack(true);
            });
    }

    @Override protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == FILE_REQUEST) {
            Uri[] result = null;
            if (resultCode == RESULT_OK && data != null) {
                ClipData clip = data.getClipData();
                if (clip != null) {
                    result = new Uri[clip.getItemCount()];
                    for (int i = 0; i < result.length; i++) result[i] = clip.getItemAt(i).getUri();
                } else if (data.getData() != null) result = new Uri[]{data.getData()};
            }
            if (fileCallback != null) fileCallback.onReceiveValue(result);
            fileCallback = null;
            return;
        }
        if (updates != null) updates.onActivityResult(requestCode, resultCode);
    }

    @Override public void onConfigurationChanged(Configuration newConfig) {
        super.onConfigurationChanged(newConfig);
        applySystemTheme(newConfig);
        if(workspace!=null)workspace.reTheme(newConfig);
    }

    private void applySystemTheme(Configuration config) {
        boolean night = config != null && (config.uiMode & Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES;
        int bg = night ? Color.rgb(0x14, 0x1B, 0x1A) : Color.rgb(0xF6, 0xF7, 0xF5);
        int ink = night ? Color.rgb(0xE6, 0xEF, 0xEB) : Color.rgb(0x19, 0x2B, 0x28);
        Window window = getWindow();
        if (window != null) {
            window.addFlags(WindowManager.LayoutParams.FLAG_DRAWS_SYSTEM_BAR_BACKGROUNDS);
            window.clearFlags(WindowManager.LayoutParams.FLAG_TRANSLUCENT_STATUS | WindowManager.LayoutParams.FLAG_TRANSLUCENT_NAVIGATION);
            window.setStatusBarColor(bg);
            window.setNavigationBarColor(bg);
            window.setBackgroundDrawable(new ColorDrawable(bg));
            if (Build.VERSION.SDK_INT >= 29) {
                window.setStatusBarContrastEnforced(false);
                window.setNavigationBarContrastEnforced(false);
            }
            if (Build.VERSION.SDK_INT >= 30) {
                WindowInsetsController controller = window.getInsetsController();
                if (controller != null) {
                    int mask = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                             | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
                    controller.setSystemBarsAppearance(night ? 0 : mask, mask);
                }
            } else {
                View decor = window.getDecorView();
                int flags = decor.getSystemUiVisibility();
                int lightFlags = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR;
                if (Build.VERSION.SDK_INT >= 27) lightFlags |= View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
                decor.setSystemUiVisibility(night ? (flags & ~lightFlags) : (flags | lightFlags));
            }
        }
        if (web != null) web.setBackgroundColor(bg);
        if (errorPanel != null) errorPanel.setBackgroundColor(bg);
        if (errorMessage != null) errorMessage.setTextColor(ink);
        if (retryButton != null) retryButton.setTextColor(ink);
    }

    @Override protected void onDestroy() {
        bridgeGuard.invalidate();
        if (updates != null) updates.onDestroy();
        if (web != null) {
            web.stopLoading();
            ((FrameLayout) web.getParent()).removeView(web);
            web.destroy();
            web = null;
        }
        super.onDestroy();
    }
}
