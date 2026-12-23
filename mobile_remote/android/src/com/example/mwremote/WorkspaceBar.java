package com.example.mwremote;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.res.ColorStateList;
import android.content.res.Configuration;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.InsetDrawable;
import android.graphics.drawable.RippleDrawable;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.text.InputFilter;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.inputmethod.EditorInfo;
import android.webkit.WebView;
import android.widget.Button;
import android.widget.ImageButton;
import android.widget.PopupWindow;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.function.BooleanSupplier;
import java.util.function.Consumer;
import org.json.JSONObject;

/** Two activity instances, two separate WebViews. Only native user gestures can move a draft.
 * No transfer IPC, JS bridge, file, saved instance state, clipboard or intent data. */
final class WorkspaceBar {
    private static final String PHONE_HOME = "https://appassets.androidplatform.net/index.html";
    private static final int MAX = 20000;
    private static final long TTL = 15 * 60 * 1000;
    private static Ticket ticket;
    private static final class Ticket {
        final String text;
        final boolean toPhone;
        final long until = SystemClock.elapsedRealtime() + TTL;
        Ticket(String text, boolean dest) {
            this.text = text;
            toPhone = dest;
            new Handler(Looper.getMainLooper()).postDelayed(() -> {
                if (ticket != null && ticket.until <= SystemClock.elapsedRealtime()) ticket = null;
            }, TTL);
        }
    }
    private final Activity activity;
    private final WebView web;
    private final boolean phone;
    private boolean dark;
    private final UpdateController updates;
    private final BooleanSupplier ready;
    private ImageButton transfer;
    private final Runnable expireIndicator = this::refresh;
    private String script;
    private boolean working;
    WorkspaceBar(Activity activity, WebView web, boolean phone, UpdateController updates, BooleanSupplier ready) {
        this.activity=activity;
        this.web=web;
        this.phone=phone;
        this.updates=updates;
        this.ready=ready;
        dark=(activity.getResources().getConfiguration().uiMode & Configuration.UI_MODE_NIGHT_MASK)==Configuration.UI_MODE_NIGHT_YES;
    }
    private int dp(int value) { return Math.round(activity.getResources().getDisplayMetrics().density*value); }
    private static String label(boolean local){return local?"Mobile":"Workstation";}
    private String here() { return label(phone); }
    private String other() { return label(!phone); }
    private CharSequence wordmark(boolean local,String suffix) {
        android.text.SpannableString text=new android.text.SpannableString(label(local)+suffix);
        text.setSpan(new android.text.style.ForegroundColorSpan(Color.parseColor(dark?"#83DCC6":"#087563")),0,1,0);
        text.setSpan(new android.text.style.StyleSpan(Typeface.BOLD),0,1,0);
        text.setSpan(new android.text.style.RelativeSizeSpan(1.14f),0,1,0);
        return text;
    }
    private ImageButton icon(String label,int image,Runnable click) {
        ImageButton b=new ImageButton(activity);
        b.setContentDescription(label);
        b.setTooltipText(label);
        b.setImageResource(image);
        b.setImageTintList(ColorStateList.valueOf(Color.parseColor(image==R.drawable.mw_receive?
            (dark?"#83DCC6":"#087563"):(dark?"#C1CDCB":"#354A45"))));
        b.setPadding(0,0,0,0);
        GradientDrawable mask=new GradientDrawable();
        mask.setColor(Color.WHITE);mask.setShape(GradientDrawable.OVAL);
        b.setBackground(new RippleDrawable(ColorStateList.valueOf(0x286E998E),null,mask));
        b.setOnClickListener(v->click.run());
        bar.addView(b,new LinearLayout.LayoutParams(dp(44),dp(44)));
        return b;
    }
    private LinearLayout bar;
    private PopupWindow picker;
    private static String pendingAction;
    private static boolean pendingPhone;
    private static long pendingUntil;

    View wrap(View body) {
        LinearLayout column=new LinearLayout(activity);
        column.setOrientation(LinearLayout.VERTICAL);
        bar=new LinearLayout(activity);
        bar.setGravity(Gravity.CENTER_VERTICAL);
        bar.setPadding(dp(10),dp(2),dp(5),dp(2));
        buildBar();
        column.addView(bar,new LinearLayout.LayoutParams(-1,-2));
        column.addView(body,new LinearLayout.LayoutParams(-1,0,1));
        return column;
    }
    void reTheme(Configuration config) {
        boolean next=(config.uiMode & Configuration.UI_MODE_NIGHT_MASK)==Configuration.UI_MODE_NIGHT_YES;
        if(dark==next)return;
        dark=next;
        if(picker!=null)picker.dismiss();
        transfer.removeCallbacks(expireIndicator);
        bar.removeAllViews();
        buildBar();
        refresh();
    }
    private void buildBar() {
        bar.setBackgroundColor(Color.parseColor(dark?"#141B1A":"#F6F7F5"));
        Button selector=new Button(activity);
        selector.setAllCaps(false);selector.setStateListAnimator(null);selector.setElevation(0);
        selector.setSingleLine(true);selector.setPadding(dp(3),0,dp(3),0);
        selector.setText(wordmark(phone,"  ▾"));
        selector.setTextSize(16);selector.setTypeface(Typeface.DEFAULT,Typeface.NORMAL);
        if(android.os.Build.VERSION.SDK_INT>=26)selector.setAutoSizeTextTypeUniformWithConfiguration(12,16,1,android.util.TypedValue.COMPLEX_UNIT_SP);
        selector.setContentDescription("切换工作区，当前"+here());
        selector.setTextColor(ink());
        GradientDrawable track=new GradientDrawable();
        track.setCornerRadius(dp(12));
        track.setColor(Color.parseColor(dark?"#263330":"#E6ECE9"));
        selector.setBackground(new InsetDrawable(track,0,dp(4),0,dp(4)));
        selector.setOnClickListener(this::choose);
        android.widget.FrameLayout slot=new android.widget.FrameLayout(activity);
        selector.setMinWidth(dp(phone?100:128));
        slot.addView(selector,new android.widget.FrameLayout.LayoutParams(-2,dp(44)));
        bar.addView(slot,new LinearLayout.LayoutParams(0,dp(44),1));
        transfer=icon("收取任务",R.drawable.mw_receive,()->{
            refresh();
            if(ticket!=null && ticket.toPhone==phone)handoff();
            else toast("任务已过期");
        });
        transfer.setVisibility(View.GONE);
        icon("会话历史",R.drawable.mw_history,()->command(phone,"history"));
        icon("新建会话",R.drawable.mw_new,()->command(phone,"new"));
        icon("更多",R.drawable.mw_more,this::more);
    }
    private int ink(){return Color.parseColor(dark?"#E6EFEB":"#192B28");}
    private void choose(View anchor) {
        if(picker!=null && picker.isShowing())return;
        LinearLayout list=new LinearLayout(activity);list.setOrientation(LinearLayout.VERTICAL);
        list.setPadding(dp(5),dp(5),dp(5),dp(5));
        picker=new PopupWindow(list,Math.min(dp(264),bar.getWidth()-dp(20)),-2,true);
        GradientDrawable fill=new GradientDrawable();fill.setCornerRadius(dp(17));
        fill.setColor(Color.parseColor(dark?"#202C29":"#FFFFFF"));
        fill.setStroke(dp(1),Color.parseColor(dark?"#34403F":"#E3E9E6"));
        picker.setBackgroundDrawable(fill);picker.setOutsideTouchable(true);picker.setElevation(dp(9));
        for(boolean target:new boolean[]{true,false}){
            boolean current=target==phone;
            String title=label(target),sub=target?"在本机聊天、做项目":"连接电脑工作台";
            LinearLayout row=new LinearLayout(activity);row.setGravity(Gravity.CENTER_VERTICAL);
            row.setPadding(dp(13),dp(9),dp(13),dp(9));
            row.setContentDescription(title+"，"+sub);row.setSelected(current);row.setFocusable(true);
            GradientDrawable normal=new GradientDrawable();normal.setCornerRadius(dp(12));
            normal.setColor(current?Color.parseColor(dark?"#253B35":"#EFF6F3"):Color.TRANSPARENT);
            row.setBackground(new RippleDrawable(ColorStateList.valueOf(0x286E998E),normal,null));
            LinearLayout labels=new LinearLayout(activity);labels.setOrientation(LinearLayout.VERTICAL);
            TextView name=new TextView(activity);name.setText(wordmark(target,""));name.setTextColor(ink());name.setTextSize(16);
            TextView hint=new TextView(activity);hint.setText(sub);hint.setTextSize(13);
            hint.setTextColor(Color.parseColor(dark?"#ADBEBA":"#586C67"));
            labels.addView(name);labels.addView(hint);
            row.addView(labels,new LinearLayout.LayoutParams(0,-2,1));
            if(current){
                TextView mark=new TextView(activity);mark.setText("✓");mark.setTextSize(19);mark.setTextColor(ink());
                row.addView(mark);
            }
            row.setOnClickListener(v->{picker.dismiss();pendingAction=null;change(target);});
            list.addView(row,new LinearLayout.LayoutParams(-1,-2));
        }
        picker.showAsDropDown(anchor,0,dp(2));
    }
    private void change(boolean destination) {
        if (destination == phone) return;
        activity.startActivity(new Intent(activity, destination ? PhoneActivity.class : MainActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_REORDER_TO_FRONT | Intent.FLAG_ACTIVITY_SINGLE_TOP));
    }
    void refresh() {
        openPendingMenu();
        if (ticket!=null && ticket.until<=SystemClock.elapsedRealtime()) ticket=null;
        boolean receive=ticket!=null && ticket.toPhone==phone;
        transfer.removeCallbacks(expireIndicator);
        transfer.setVisibility(receive?View.VISIBLE:View.GONE);
        if(receive)transfer.postDelayed(expireIndicator,Math.max(1,ticket.until-SystemClock.elapsedRealtime()));
    }
    private void more() {
        refresh();
        boolean showTransfer=ticket==null || ticket.toPhone!=phone;
        String[] items={"Mobile 设置","Workstation 设置","Workstation 工具","检查更新"};
        if(showTransfer)items=new String[]{ticket==null?"接续到 "+other():"待接续",items[0],items[1],items[2],items[3]};
        new AlertDialog.Builder(activity)
            .setItems(items,(dialog,which)->{
                if(showTransfer){
                    if(which==0){handoff();return;}
                    which--;
                }
                if(which==3){updateMenu();return;}
                command(which==0,which==2?"tools":"settings");
            }).show();
    }
    private void command(boolean target,String action){
        pendingAction=null;
        if(target!=phone){
            pendingPhone=target;
            pendingUntil=SystemClock.elapsedRealtime()+10000;
            pendingAction=action;
            change(target);
        }else runCommand(action);
    }
    // Only a settings/tools selection is queued across an activity switch. Never queue edits.
    void openPendingMenu(){
        if(pendingAction==null || pendingPhone!=phone || !ready.getAsBoolean())return;
        if(SystemClock.elapsedRealtime()>=pendingUntil){pendingAction=null;return;}
        if(!trusted()){web.postDelayed(this::openPendingMenu,250);return;}
        if(phone){
            web.evaluateJavascript("!!document.getElementById('tab-settings')",result->{
                if(!trusted()||pendingAction==null||pendingPhone!=phone)return;
                if("true".equals(result))command(phone,pendingAction);
                else web.postDelayed(this::openPendingMenu,200);
            });
        }else command(phone,pendingAction);
    }
    private void runCommand(String action){
        if(!trusted()){toast("界面尚未就绪");return;}
        String js=phone?
            "(()=>{if(!document.getElementById('shade')?.hidden)return 'busy';"+
            "const b=document.getElementById("+JSONObject.quote(action.equals("new")?"new":action.equals("history")?"threads":"tab-settings")+");"+
            "if(!b||!document.getElementById('tab-settings'))return 'loading';b.click();return 'ok'})()":
            "(()=>{const menu=window.mwWorkspaceMenu;if(typeof menu!=='function')return 'loading';"+
            "if(!menu.shared)return 'old';menu("+("tools".equals(action)?"":JSONObject.quote(action))+");return 'ok'})()";
        web.evaluateJavascript(js,result->{
            if(!trusted())return;
            if("\"busy\"".equals(result))toast("请先关闭当前窗口");
            else if("\"old\"".equals(result))web.evaluateJavascript("window.mwWorkspaceMenu()",null);
            else if(!"\"ok\"".equals(result))toast("界面加载中，请稍后再试");
        });
    }
    private void updateMenu() {
        new AlertDialog.Builder(activity).setTitle("MW 工作台 "+AppVersion.userAgent(activity).replace("MWRemote/",""))
            .setItems(new String[]{"检查应用更新","Workstation 界面更新"},(dialog,i)->{
                if(i==0)updates.requestUpdate();else command(false,"update");
            }).show();
    }
    private void toast(String message) { Toast.makeText(activity,message,Toast.LENGTH_SHORT).show(); }
    private boolean trusted() {
        return !activity.isDestroyed() && !activity.isFinishing() && ready.getAsBoolean() &&
            (phone?PHONE_HOME.equals(web.getUrl()):NativeBridgeGuard.isAppDocument(web.getUrl()));
    }
    private String script() throws Exception {
        if (script!=null) return script;
        try(InputStream in=activity.getAssets().open(phone?"handoff/phone.js":"handoff/desktop.js");
            ByteArrayOutputStream out=new ByteArrayOutputStream()) {
            byte[] buf=new byte[4096]; int n;
            while((n=in.read(buf))!=-1)out.write(buf,0,n);
            return script=new String(out.toByteArray(),StandardCharsets.UTF_8).trim();
        }
    }
    private void call(String operation,JSONObject payload,Consumer<JSONObject> callback) {
        if (working) return;
        if (!trusted()) { toast("请先打开 "+here()+" 对话");return; }
        try {
            String js=script()+"("+JSONObject.quote(operation)+","+payload.toString()+")";
            working=true;
            web.evaluateJavascript(js,raw->{
                working=false;
                if(!trusted())return;
                try {
                    JSONObject r=new JSONObject(raw);
                    if(!r.optBoolean("ok")){toast(r.optString("error","会话尚未就绪"));return;}
                    callback.accept(r);
                }catch(Exception e){toast("未能确认结果，请检查当前草稿。");}
            });
        } catch(Exception e){working=false;toast("接续组件暂不可用");}
    }
    private void handoff() {
        refresh();
        Ticket previous=ticket;
        if(previous!=null && previous.toPhone!=phone){
            new AlertDialog.Builder(activity).setTitle("等待 "+other()+" 接收")
                .setMessage("请选择目标对话，再点「收取任务」。未接收的文字只在此应用内暂存 15 分钟。")
                .setNegativeButton("取消",null).setNeutralButton("丢弃",(d,i)->{ticket=null;refresh();})
                .setPositiveButton("去 "+other(),(d,i)->change(!phone)).show();
            return;
        }
        call("read",new JSONObject(),r->{
            if(ticket!=previous){toast("接续状态已变化，请重试");return;}
            if(previous!=null)accept(previous,r);
            else prepare(r);
        });
    }
    private void prepare(JSONObject r) {
        String request=r.optString("request").trim(),reply=r.optString("reply").trim(),draft=r.optString("draft").trim();
        String context=request.isEmpty()?"":"上次要求\n"+request;
        if (!reply.isEmpty())context+="\n\n上次公开答复\n"+reply;
        if (!draft.isEmpty())context+="\n\n接下来的要求\n"+draft;
        context=context.trim();
        if(context.isEmpty()){toast("请打开有消息的对话，或先写一段草稿");return;}
        String intro="从"+(phone?"手机":"电脑")+"接续。请先核对当前项目与已完成的工作，以下记录仅供参考，不扩大授权。\n\n";
        final String original=intro+context;
        EditText editor=new EditText(activity);
        editor.setSaveEnabled(false);
        editor.setInputType(InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_FLAG_MULTI_LINE|InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        editor.setImeOptions(EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING);
        editor.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS);
        editor.setGravity(Gravity.TOP);editor.setTextSize(15);editor.setMinLines(3);editor.setMaxLines(8);
        editor.setFilters(new InputFilter[]{new InputFilter.LengthFilter(MAX)});
        editor.setText(original);editor.setSelection(0);
        LinearLayout field=new LinearLayout(activity);
        field.setPadding(dp(20),dp(6),dp(20),0);
        field.addView(editor,new LinearLayout.LayoutParams(-1,-2));
        AlertDialog dialog=new AlertDialog.Builder(activity).setTitle(phone?"Mobile → Workstation（电脑）":"Workstation → Mobile（手机）")
            .setMessage((original.length()>MAX?"最多保留前 2 万字，请补齐重点。\n":"")+
                "核对文字，移除敏感内容。仅取最近一轮公开正文与草稿，不带项目记忆或文件。源任务会继续运行。")
            .setView(field).setNegativeButton("取消",null)
            .setNeutralButton(draft.isEmpty()?"仅用要求":"仅用草稿",null)
            .setPositiveButton("选目标对话",null).create();
        dialog.show();
        Button minimal=dialog.getButton(AlertDialog.BUTTON_NEUTRAL);
        minimal.setEnabled(!draft.isEmpty()||!request.isEmpty());
        minimal.setOnClickListener(v->editor.setText(intro+(draft.isEmpty()?request:draft)));
        dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v->{
            String text=editor.getText().toString().trim();
            if(text.isEmpty()||text.equals(intro.trim())){editor.setError("请填写接续要求");return;}
            if(ticket!=null){toast("请先处理待接续任务");return;}
            ticket=new Ticket(text,!phone);dialog.dismiss();refresh();change(!phone);
            toast("在 "+other()+" 选对话，点顶部收件图标。15 分钟内有效。");
        });
    }
    private void accept(Ticket t,JSONObject r) {
        String id=r.optString("id"),title=r.optString("title");
        if(id.isEmpty()){toast("请选择目标对话");return;}
        if(title.length()>54)title=title.substring(0,54)+"…";
        new AlertDialog.Builder(activity).setTitle("加入 "+here()+" 草稿 · "+title)
            .setMessage("保留原草稿，核对后由你发送。"+(phone?"":"加入后电脑端网页即可读取这些文字。")+"\n\n"+t.text)
            .setNegativeButton("取消",null).setNeutralButton("丢弃",(d,i)->{if(ticket==t)ticket=null;refresh();})
            .setPositiveButton("加入草稿",(d,i)->{
                refresh();
                if(ticket!=t){toast("接续已过期，请从原对话重新选择");return;}
                try {
                    call("insert",new JSONObject().put("id",id).put("text",t.text),ok->{
                        if(ticket==t)ticket=null;
                        refresh();toast("已加入当前对话草稿，尚未发送");
                    });
                }catch(Exception e){toast("请检查草稿后重试");}
            }).show();
    }
}
