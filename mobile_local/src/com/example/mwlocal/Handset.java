package com.example.mwlocal;

import android.app.ActivityManager;
import android.content.*;
import android.os.*;
import org.json.*;

/** A user-requested snapshot, with no unique identifiers, location or account information. */
final class Handset {
    static JSONObject info(Context c) throws Exception {
        ActivityManager.MemoryInfo m=new ActivityManager.MemoryInfo();
        c.getSystemService(ActivityManager.class).getMemoryInfo(m);
        StatFs fs=new StatFs(c.getFilesDir().getAbsolutePath());
        Intent battery=c.registerReceiver(null,new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        JSONObject power=new JSONObject();
        if(battery!=null){
            int current=battery.getIntExtra(BatteryManager.EXTRA_LEVEL,-1);
            int scale=battery.getIntExtra(BatteryManager.EXTRA_SCALE,-1);
            if(current>=0 && scale>0)power.put("percent",Math.round(100f*current/scale));
            power.put("plugged",battery.getIntExtra(BatteryManager.EXTRA_PLUGGED,0)!=0);
        }
        return new JSONObject().put("device",new JSONObject().put("model",Build.MODEL)
            .put("android",Build.VERSION.RELEASE).put("api",Build.VERSION.SDK_INT)
            .put("abis",new JSONArray(Build.SUPPORTED_ABIS)))
            .put("battery",power)
            .put("storage",new JSONObject().put("free",fs.getAvailableBytes()).put("total",fs.getTotalBytes()))
            .put("memory",new JSONObject().put("free",m.availMem).put("total",m.totalMem));
    }
}
