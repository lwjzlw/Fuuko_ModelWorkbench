package com.example.mwremote;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.database.Cursor;
import android.database.MatrixCursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.provider.OpenableColumns;
import java.io.File;
import java.io.FileNotFoundException;

/** One read-only APK, privately stored and revalidated; no arbitrary file interface. */
public final class UpdateProvider extends ContentProvider {
    @Override public boolean onCreate() { return true; }

    private UpdatePolicy check(Uri uri) {
        try {
            UpdatePolicy release = UpdateVerifier.readCandidate(getContext());
            if (!release.matchesContentUri(uri.toString())) throw new SecurityException("Unsupported update URI");
            return release;
        } catch (Exception error) { throw new SecurityException("Current update URI unavailable", error); }
    }

    @Override public String getType(Uri uri) {
        check(uri);
        return "application/vnd.android.package-archive";
    }

    @Override public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
        UpdatePolicy release = check(uri);
        if (!"r".equals(mode)) throw new SecurityException("Read only");
        try {
            File file = UpdateVerifier.apkFile(getContext(), release);
            UpdateVerifier.verify(getContext(), file, release);
            return ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY);
        } catch (Exception error) { throw new FileNotFoundException("Verified update unavailable"); }
    }

    @Override public Cursor query(Uri uri, String[] projection, String selection, String[] args, String order) {
        UpdatePolicy release = check(uri);
        if (selection != null || args != null || order != null) throw new IllegalArgumentException("No query options");
        String[] columns = projection == null ? new String[] {OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE} : projection;
        MatrixCursor cursor = new MatrixCursor(columns, 1);
        try {
            File file = UpdateVerifier.apkFile(getContext(), release);
            UpdateVerifier.verify(getContext(), file, release);
            Object[] values = new Object[columns.length];
            for (int i = 0; i < columns.length; i++) {
                if (OpenableColumns.DISPLAY_NAME.equals(columns[i])) values[i] = release.displayName();
                else if (OpenableColumns.SIZE.equals(columns[i])) values[i] = file.length();
            }
            cursor.addRow(values);
            return cursor;
        } catch (Exception error) { cursor.close(); throw new IllegalStateException("Verified update unavailable"); }
    }

    @Override public Uri insert(Uri uri, ContentValues values) { throw new UnsupportedOperationException("Read only"); }
    @Override public int update(Uri uri, ContentValues values, String selection, String[] args) { throw new UnsupportedOperationException("Read only"); }
    @Override public int delete(Uri uri, String selection, String[] args) { throw new UnsupportedOperationException("Read only"); }
}
