package com.example.mwlocal;

import android.app.Activity;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.Bundle;
import android.os.Looper;
import org.json.JSONObject;

import java.io.IOException;
import java.io.InterruptedIOException;
import java.nio.charset.StandardCharsets;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;

/** Explicit Termux RUN_COMMAND transport. See https://github.com/termux/termux-app/wiki/RUN_COMMAND-Intent */
final class Termux {
    static final int REQUEST_CODE = 7412;
    static final String PERMISSION = "com.termux.permission.RUN_COMMAND";
    static final String HOME = "/data/data/com.termux/files/home";
    static final String BIN = "/data/data/com.termux/files/usr/bin";
    private static final String PACKAGE = "com.termux";
    private static final String SERVICE = "com.termux.app.RunCommandService";
    private static final String ACTION = "com.termux.RUN_COMMAND";
    private static final String GRANT = "请到系统设置 → 应用 → MW 本机 → 权限 → 其他权限，允许运行 Termux 命令";
    private static final String ENABLE = "请先打开 Termux 完成初始化，在 ~/.termux/termux.properties 设置 allow-external-apps=true，再运行 termux-reload-settings";

    private Termux() {}

    @SuppressWarnings("deprecation") // API 26 PackageManager signatures
    static JSONObject status(Context context) throws Exception {
        PackageManager pm = context.getPackageManager();
        PackageInfo info = null;
        boolean service = false;
        try {
            info = pm.getPackageInfo(PACKAGE, 0);
            ServiceInfo entry = pm.getServiceInfo(new ComponentName(PACKAGE, SERVICE), 0);
            service = entry.enabled && entry.applicationInfo.enabled && entry.exported
                    && PERMISSION.equals(entry.permission)
                    && PACKAGE.equals(pm.getPermissionInfo(PERMISSION, 0).packageName);
        } catch (PackageManager.NameNotFoundException ignored) {
            // Distinguish a missing package from a disabled or incompatible service.
        }
        return new JSONObject().put("installed", info != null)
                .put("version", info == null || info.versionName == null ? "" : info.versionName)
                .put("service", service)
                .put("granted", service && context.checkSelfPermission(PERMISSION) == PackageManager.PERMISSION_GRANTED);
    }

    private static void require(Context context, boolean checkPermission) throws Exception {
        JSONObject state = status(context);
        if (!state.getBoolean("installed")) throw new IOException("请安装 Termux 并打开一次，等待初始化完成");
        if (!state.getBoolean("service")) throw new IOException("Termux 命令服务不可用，请检查应用是否启用或安装兼容版本");
        if (checkPermission && !state.getBoolean("granted")) throw new IOException(GRANT);
    }

    /** Call on the Activity thread. The caller handles the asynchronous grant decision. */
    static void request(Activity activity) {
        try {
            require(activity, false);
            if (activity.checkSelfPermission(PERMISSION) != PackageManager.PERMISSION_GRANTED)
                activity.requestPermissions(new String[]{PERMISSION}, REQUEST_CODE);
        } catch (IOException e) {
            throw new IllegalStateException(e.getMessage());
        } catch (Exception e) {
            throw new IllegalStateException(GRANT);
        }
    }

    interface WakeHost {
        void awaitTermux(boolean interactive, AtomicBoolean cancelled) throws Exception;
    }

    static void run(Context context, String executable, String[] args, String cwd,
                    boolean interactive, String label) throws Exception {
        dispatch(context, executable, args, cwd, interactive, label, null, new AtomicBoolean());
    }

    static void startWorker(Context context, String[] args, String label, AtomicBoolean cancelled) throws Exception {
        dispatch(context, BIN+"/python", args, HOME, false, label, null, cancelled);
    }

    private static void dispatch(Context context, String executable, String[] args, String cwd,
                                 boolean interactive, String label, PendingIntent callback, AtomicBoolean cancelled) throws Exception {
        require(context, true);
        if (cwd == null || cwd.isEmpty()) cwd = HOME;
        if (label == null || label.isEmpty()) label = "MW 本机";
        if (args == null) args = new String[0];
        if (!absolute(executable) || !absolute(cwd)) throw new IOException("请使用 Termux 中的绝对路径");
        if (label.length() > 256 || label.indexOf(0) >= 0 || args.length > 4096)
            throw new IOException("Termux 命令名称或参数数量无效");
        int bytes = 0;
        for (String arg : args) {
            if (arg == null || arg.indexOf(0) >= 0) throw new IOException("无效的 Termux 参数");
            bytes += arg.getBytes(StandardCharsets.UTF_8).length + 1;
            if (bytes > 120 * 1024) throw new IOException("Termux 启动参数过长，请缩短为 120 KiB 以内");
        }

        // String[] preserves each argument without shell quoting or comma substitution.
        Intent intent = new Intent(ACTION).setClassName(PACKAGE, SERVICE)
                .putExtra(ACTION + "_PATH", executable)
                .putExtra(ACTION + "_ARGUMENTS", args)
                .putExtra(ACTION + "_WORKDIR", cwd)
                .putExtra(ACTION + "_BACKGROUND", !interactive)
                .putExtra(ACTION + "_COMMAND_LABEL", label);
        if (interactive) intent.putExtra(ACTION + "_SESSION_ACTION", "0");
        if (callback != null) intent.putExtra(ACTION + "_PENDING_INTENT", callback);
        if (cancelled.get()) throw new InterruptedIOException("已停止");
        if (!start(context, intent)) {
            // Some OEMs return null even for an installed, exported, permitted service.
            // Only the fixed probe or a worker with no payload yet may be launched again.
            // PhoneBridge accepts one connection and sends the actual command only once.
            if (!(context instanceof WakeHost)) throw new IOException("请打开 Termux 后返回重试");
            ((WakeHost)context).awaitTermux(interactive, cancelled);
            if (interactive) throw new IOException("请查看 Termux，确认未执行后再点一次");
            if (cancelled.get()) throw new InterruptedIOException("已停止");
            require(context, true);
            if (!start(context, intent)) throw new IOException("系统仍限制调用，请检查 Termux 的关联启动权限");
        }
        if (interactive) {
            // Android 10+ may block the background service's attempt to surface its UI.
            // Bring the launcher task forward from MW's user action, without sending a second command.
            try {
                Intent open = context.getPackageManager().getLaunchIntentForPackage(PACKAGE);
                if (open == null) throw new IllegalStateException();
                context.startActivity(open.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            } catch (RuntimeException failed) {
                throw new IOException("启动请求已发出，请点 Termux 通知查看新会话，勿重复运行");
            }
        }
    }

    private static boolean start(Context context, Intent intent) throws IOException {
        try {
            return context.startForegroundService(intent) != null;
        } catch (SecurityException denied) {
            throw new IOException(GRANT);
        } catch (IllegalStateException background) {
            throw new IOException("系统限制了后台启动，请让 MW 本机保持在前台后重试");
        } catch (RuntimeException failed) {
            throw new IOException("Termux 服务启动未获确认，请检查系统限制及 Termux 通知，避免重复运行");
        }
    }

    private static boolean absolute(String value) {
        return value != null && value.length() <= 4096 && value.indexOf(0) < 0
                && (value.startsWith("/") || value.startsWith("~/") || value.startsWith("$PREFIX/"));
    }

    private static final String TOOLS = "bash python git node npm codex claude qoder proot-distro";
    // No user input, login profiles, directory listings, network requests or AI CLI invocations.
    // Test only known CLI launcher paths. Never execute them or inspect their configuration.
    static final String PROBE =
            "export LC_ALL=C PATH=" + BIN + ":/system/bin\n"
          + "unset NODE_OPTIONS NODE_PATH BASH_ENV ENV\n"
          + "guest=" + BIN + "/../var/lib/proot-distro/containers/mw-cli/rootfs\n"
          + "launcher=$guest@TERMUX_GUEST_HOME@/.local/bin/claude\n"
          + "for t in " + TOOLS + "; do\n"
          + "  v=''; b=" + BIN + "/$t\n"
          + "  if [[ $t == qoder ]]; then\n"
          + "    for q in \"$HOME/.local/bin/qoderclicn\" " + BIN + "/qoderclicn \"$guest@TERMUX_GUEST_HOME@/.local/bin/qoderclicn\"; do\n"
          + "      if [[ -f $q && -x $q ]]; then v=installed; break; fi\n"
          + "    done\n"
          + "  elif [[ $t == claude && -x $launcher && -f $launcher ]]; then\n"
          + "    v=installed\n"
          + "  elif [[ $t == claude && -L $launcher ]]; then\n"
          + "    link=$(readlink \"$launcher\" 2>/dev/null)\n"
          + "    if [[ $link =~ ^@TERMUX_GUEST_HOME@/[.]local/share/claude/versions/([0-9][a-zA-Z0-9.+_~-]{0,63})$ && -f $guest$link && -x $guest$link ]]; then v=${BASH_REMATCH[1]}; fi\n"
          + "  elif [[ ( $t == codex || $t == claude ) && -f \"$HOME/.local/bin/$t\" && -x \"$HOME/.local/bin/$t\" ]]; then\n"
          + "    v=installed\n"
          + "  elif [[ -f $b && -x $b ]]; then\n"
          + "    case $t in\n"
          + "      bash) v=$(printf '%s' \"$BASH_VERSION\" | cut -d '(' -f1);;\n"
          + "      python) v=$(\"$b\" -I -S --version 2>/dev/null | cut -d ' ' -f2);;\n"
          + "      git) v=$(\"$b\" --version 2>/dev/null | cut -d ' ' -f3);;\n"
          + "      node) v=$(\"$b\" --version 2>/dev/null | cut -c2-);;\n"
          + "      proot-distro) v=$(dpkg-query -W -f='${Version}' proot-distro 2>/dev/null);;\n"
          + "      npm|codex|claude)\n"
          + "        case $t in npm) m=npm;; codex) m=@openai/codex;; claude) m=@anthropic-ai/claude-code;; esac\n"
          + "        if [[ $t == codex ]]; then v=$(dpkg-query -W -f='${Version}' codex 2>/dev/null); fi\n"
          + "        [[ -n $v ]] || v=$(node -p 'JSON.parse(require(\"fs\").readFileSync(process.argv[1],\"utf8\")).version' " + BIN + "/../lib/node_modules/$m/package.json 2>/dev/null);;\n"
          + "    esac\n"
          + "    [[ $v =~ ^[0-9][a-zA-Z0-9.+_~-]{0,63}$ ]] || v=installed\n"
          + "  fi\n"
          + "  printf '%s=%s\\n' \"$t\" \"$v\"\n"
          + "done\n";

    private static final class Probe {
        final CountDownLatch done = new CountDownLatch(1);
        Bundle result;
    }
    private static final ConcurrentHashMap<String,Probe> probes = new ConcurrentHashMap<>();
    private static final AtomicInteger nextCode = new AtomicInteger();

    /** Manifest receiver, exported=false. Only the fixed version check creates a one-shot callback. */
    public static final class ResultReceiver extends BroadcastReceiver {
        @Override public void onReceive(Context context, Intent intent) {
            String id = intent.getAction();
            Probe probe = id == null ? null : probes.remove(id);
            if (probe == null) return;
            try {
                probe.result = intent.getBundleExtra("result");
            } catch (RuntimeException malformed) {
                probe.result = null;
            } finally {
                probe.done.countDown();
            }
        }
    }

    static JSONObject check(Context context, AtomicBoolean cancelled) throws Exception {
        if (Looper.myLooper() == Looper.getMainLooper()) throw new IOException("请在后台线程检查 Termux");
        if (cancelled.get()) throw new InterruptedIOException("已取消检查");
        String id = context.getPackageName() + ".termux.CHECK." + UUID.randomUUID();
        Intent result = new Intent(context, ResultReceiver.class).setAction(id).setPackage(context.getPackageName());
        // Mutable solely to let Termux add its result Bundle. The explicit component and action are fixed.
        int flags = PendingIntent.FLAG_ONE_SHOT;
        if (Build.VERSION.SDK_INT >= 31) flags |= PendingIntent.FLAG_MUTABLE;
        PendingIntent callback = PendingIntent.getBroadcast(context, nextCode.incrementAndGet(), result, flags);
        Probe probe = new Probe();
        probes.put(id, probe);
        try {
            dispatch(context, BIN + "/bash", new String[]{"--noprofile", "--norc", "-p", "-c", PROBE},
                    HOME, false, "MW 本机 · 工具版本检查", callback, cancelled);
            long start = System.nanoTime();
            while (!probe.done.await(100, TimeUnit.MILLISECONDS)) {
                if (cancelled.get()) throw new InterruptedIOException("已取消检查");
                if (System.nanoTime() - start >= TimeUnit.SECONDS.toNanos(25))
                    throw new IOException("未收到 Termux 回执，请使用 0.109 或更新版本并检查系统后台限制。" + ENABLE);
            }
            if (cancelled.get()) throw new InterruptedIOException("已取消检查");
            Bundle r = probe.result;
            if (r == null) throw new IOException("未收到有效的 Termux 结果");
            try {
                return report(r.getInt("err", 0), r.getInt("exitCode", -1),
                        r.getString("stdout", ""), r.getString("stderr", ""), r.getString("errmsg", ""));
            } catch (RuntimeException invalid) {
                throw new IOException("Termux 结果格式无效，请检查版本");
            }
        } finally {
            probes.remove(id);
            callback.cancel();
        }
    }

    static JSONObject report(int err, int exit, String stdout, String stderr, String detail) throws Exception {
        JSONObject tools = new JSONObject();
        StringBuilder clean = new StringBuilder();
        for (String line : stdout.split("\n")) {
            if (!line.matches("[a-z-]+=(?:installed|[0-9][a-zA-Z0-9.+_~-]{0,63})?")) continue;
            String name = line.substring(0, line.indexOf('='));
            if (!(" " + TOOLS + " ").contains(" " + name + " ") || tools.has(name)) continue;
            tools.put(name, line.substring(name.length() + 1));
            clean.append(line).append('\n');
        }
        String problem = "";
        if (err != Activity.RESULT_OK)
            problem = detail.contains("allow-external-apps") ? ENABLE : "Termux 未能执行检查（错误 " + err + "）。" + ENABLE;
        else if (exit != 0) problem = "工具检查退出码 " + exit + "，请确认 Termux 中的 bash 可正常启动";
        else if (tools.length() != TOOLS.split(" ").length || tools.optString("bash").isEmpty())
            problem = "Termux 回执不完整，请检查 bash 和基础工具";
        // Termux may include stack traces, paths and arguments in its error text. Never forward them.
        return new JSONObject().put("ok", problem.isEmpty()).put("tools", tools)
                .put("stdout", clean.toString()).put("stderr", stderr.isEmpty() ? "" : "Termux 检查产生诊断输出，详情请在 Termux 内查看")
                .put("exitCode", exit).put("err", err).put("error", problem);
    }
}
