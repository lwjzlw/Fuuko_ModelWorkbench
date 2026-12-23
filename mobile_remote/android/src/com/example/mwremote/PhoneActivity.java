package com.example.mwremote;

import android.content.Intent;
import android.webkit.WebView;

/** A private local workspace. The remote document never receives the phone's message port. */
public final class PhoneActivity extends com.example.mwlocal.MainActivity {
    private UpdateController updates;
    private WorkspaceBar workspace;
    private boolean resumed;

    @Override protected boolean integrated() { return true; }

    @Override protected void attachWorkspace(WebView view) {
        updates = new UpdateController(this);
        workspace = new WorkspaceBar(this, view, true, updates, () -> resumed);
        setContentView(workspace.wrap(view));
    }

    @Override protected void onResume() {
        super.onResume();
        Alerts.prefs(this).edit().putBoolean("open_mobile", true).apply();
        resumed = true;
        workspace.refresh();
        updates.onResume();
    }

    @Override public void onConfigurationChanged(android.content.res.Configuration config) {
        super.onConfigurationChanged(config);
        if(workspace!=null)workspace.reTheme(config);
    }

    @Override protected void onPause() {
        resumed = false;
        updates.onPause();
        super.onPause();
    }

    @Override public void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        updates.onActivityResult(requestCode, resultCode);
    }

    @Override public void onDestroy() {
        if (updates != null) updates.onDestroy();
        super.onDestroy();
    }
}
