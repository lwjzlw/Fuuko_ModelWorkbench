package com.example.mwlocal;

import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.util.Arrays;
import java.util.UUID;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

/** Authenticated snapshots. Bind each value to the table key, keep provider keys out of UI snapshots. */
final class Vault {
    private static final String ALIAS = "mw-local-v1";
    private final SQLiteDatabase db;
    private final SecretKey key;
    private final JSONObject providers;
    private static final int PART = 400000;

    Vault(Context context) throws Exception {
        db = context.openOrCreateDatabase("mw.db", Context.MODE_PRIVATE, null);
        db.execSQL("CREATE TABLE IF NOT EXISTS records (id TEXT PRIMARY KEY, data BLOB NOT NULL)");
        KeyStore store = KeyStore.getInstance("AndroidKeyStore");
        store.load(null);
        if (!store.containsAlias(ALIAS)) {
            KeyGenerator generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore");
            generator.init(new KeyGenParameterSpec.Builder(ALIAS,
                    KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                    .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                    .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).setKeySize(256).build());
            generator.generateKey();
        }
        key = (SecretKey)store.getKey(ALIAS, null);
        JSONObject saved = get("providers");
        providers = saved == null ? new JSONObject() : saved;
    }

    synchronized JSONObject get(String id) throws Exception {
        // CursorWindow is smaller than long terminal logs. Fetch encrypted data in fixed chunks.
        try (Cursor c = db.rawQuery("SELECT length(data) FROM records WHERE id=?", new String[]{id})) {
            if (!c.moveToFirst()) return null;
            int n = c.getInt(0);
            if (n < 28 || n > 24*1024*1024) throw new IOException("本机记录大小异常");
            byte[] data = new byte[n];
            for (int i=0; i<n; i+=PART) {
                try (Cursor chunk = db.rawQuery("SELECT substr(data,?,?) FROM records WHERE id=?",
                        new String[]{String.valueOf(i+1), String.valueOf(PART), id})) {
                    if (!chunk.moveToFirst()) throw new IOException("读取记录失败");
                    byte[] part = chunk.getBlob(0);
                    System.arraycopy(part,0,data,i,part.length);
                }
            }
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, key, new GCMParameterSpec(128, data,0,12));
            cipher.updateAAD(id.getBytes(StandardCharsets.UTF_8));
            return new JSONObject(new String(cipher.doFinal(data,12,n-12), StandardCharsets.UTF_8));
        }
    }

    synchronized void put(String id, JSONObject value) throws Exception {
        byte[] plain = value.toString().getBytes(StandardCharsets.UTF_8);
        if (plain.length > 23*1024*1024) throw new IOException("记录过大，请另开会话");
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE,key);
        cipher.updateAAD(id.getBytes(StandardCharsets.UTF_8));
        byte[] iv = cipher.getIV();
        byte[] enc = cipher.doFinal(plain);
        byte[] data = Arrays.copyOf(iv,iv.length + enc.length);
        System.arraycopy(enc,0,data,iv.length,enc.length);
        ContentValues values = new ContentValues();
        values.put("id",id);
        values.put("data",data);
        if(db.insertWithOnConflict("records",null,values,SQLiteDatabase.CONFLICT_REPLACE)==-1)
            throw new IOException("无法保存本机记录，请检查剩余空间");
    }

    synchronized void save(JSONObject request) throws Exception {
        db.beginTransaction();
        try {
            if (request.has("chat")) {
                JSONObject chat = request.getJSONObject("chat");
                put("chat:"+chat.getString("id"),chat);
            }
            put("index",request.getJSONObject("index"));
            db.setTransactionSuccessful();
        } finally { db.endTransaction(); }
    }

    synchronized JSONArray list() throws Exception {
        JSONArray result = new JSONArray();
        JSONArray ids = providers.names();
        if (ids!=null) for (int i=0; i<ids.length(); i++) {
            JSONObject publicData = new JSONObject(providers.getJSONObject(ids.getString(i)).toString());
            publicData.put("hasKey",!publicData.getString("key").isEmpty());
            publicData.remove("key");
            result.put(publicData);
        }
        return result;
    }

    synchronized JSONObject profile(String id) throws Exception {
        if (!providers.has(id)) throw new IOException("请先配置模型来源");
        return new JSONObject(providers.getJSONObject(id).toString());
    }

    synchronized JSONObject draft(JSONObject data, boolean discovery) throws Exception {
        String id = data.optString("id","");
        JSONObject old = id.isEmpty() ? null : profile(id);
        if (id.isEmpty()) id = UUID.randomUUID().toString();
        JSONObject p = new JSONObject().put("id",id);
        for (String field : new String[]{"name","baseUrl","protocol","model"}) {
            String s = data.getString(field).trim();
            if ((s.isEmpty() && !discovery) || s.length()>1024) throw new IOException("请填写完整的模型来源和模型 ID");
            p.put(field,s);
        }
        ModelClient.validate(p);
        String secret = data.optString("key","").trim();
        if (old!=null && secret.isEmpty() && !data.optBoolean("clearKey")) {
            if ((!old.getString("baseUrl").equals(p.getString("baseUrl"))
                    || !old.getString("protocol").equals(p.getString("protocol"))) && !old.getString("key").isEmpty())
                throw new IOException("地址或协议已改，请重新输入密钥或勾选清除");
            secret = old.getString("key");
        }
        return p.put("key",secret);
    }
    synchronized JSONObject update(JSONObject data) throws Exception {
        JSONObject p=draft(data,false);
        String id=p.getString("id");
        replace(id,p);
        return new JSONObject().put("id",id).put("profiles",list());
    }

    synchronized void replace(String id, JSONObject value) throws Exception {
        JSONObject next = new JSONObject(providers.toString());
        next.put(id,value);
        put("providers",next);
        providers.put(id,value);
    }
    void close() { db.close(); }
}
