package com.example.mwlocal;

import android.system.Os;
import android.system.OsConstants;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.InterruptedIOException;
import java.io.OutputStream;
import java.nio.ByteBuffer;
import java.nio.CharBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CharsetDecoder;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.nio.file.DirectoryStream;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.NoSuchFileException;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.BasicFileAttributes;
import java.security.MessageDigest;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.Map;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Consumer;

/** Local project tools. The shell has the app UID's permissions, not a project sandbox. */
final class LocalTools {
    private static final int FILE_BYTES = 4 * 1024 * 1024, MAX_TEXT = 1024 * 1024;
    private static final int MAX_LIST = 1000, MAX_OUTPUT = 128 * 1024;
    private static final String SHELL = "/system/bin/sh", SETSID = "/system/bin/setsid";
    private static final LinkOption NO_LINKS = LinkOption.NOFOLLOW_LINKS;

    private LocalTools() {}

    static JSONObject run(File root, String name, JSONObject args, AtomicBoolean cancelled,
                          Consumer<String> stream) throws Exception {
        check(cancelled);
        root = root.getAbsoluteFile();
        if ("shell".equals(name)) return shell(root, args, cancelled, stream);
        File file = resolve(root, string(args, "path", "."));
        JSONObject result = new JSONObject().put("ok", true).put("path", relative(root, file));
        switch (name) {
            case "list_files":
                return list(root, file, result, cancelled);
            case "read_file": {
                byte[] data = read(file, cancelled);
                String content = decode(data);
                int offset = integer(args, "offset", 0, 0, content.length());
                int limit = integer(args, "limit", 65536, 1, MAX_TEXT);
                int end = Math.min(content.length(), offset + limit);
                if (offset < content.length() && Character.isLowSurrogate(content.charAt(offset)))
                    throw new IOException("offset 位于字符中间，请使用上页的 nextOffset");
                if (end < content.length() && Character.isLowSurrogate(content.charAt(end)))
                    end += end == offset + 1 ? 1 : -1;
                return result.put("content", content.substring(offset, end)).put("size", data.length)
                        .put("sha256", hash(data)).put("offset", offset).put("limit", limit)
                        .put("nextOffset", end).put("truncated", end < content.length());
            }
            case "write_file":
                return write(root, file, args, result, cancelled);
            case "mkdir":
                ensureDirectory(root, file);
                return result;
            case "search_files":
                return search(root, file, string(args, "query", ""), result, cancelled);
            default:
                throw new IOException("未知工具");
        }
    }

    private static void check(AtomicBoolean cancelled) throws InterruptedIOException {
        if (cancelled.get() || Thread.currentThread().isInterrupted())
            throw new InterruptedIOException("已停止");
    }

    private static String string(JSONObject args, String key, String fallback) throws IOException {
        Object value = args.opt(key);
        if (value instanceof String) return (String) value;
        if (value == null && fallback != null) return fallback;
        throw new IOException(key + " 需要字符串");
    }

    private static int integer(JSONObject args, String key, int fallback, int min, int max)
            throws IOException {
        if (!args.has(key)) return fallback;
        double n = args.optDouble(key, Double.NaN);
        if (!(n >= min && n <= max && n == (int)n))
            throw new IOException(key + " 需要 " + min + " 到 " + max + " 的整数");
        return (int)n;
    }

    private static BasicFileAttributes stat(File file) throws IOException {
        return Files.readAttributes(file.toPath(), BasicFileAttributes.class, NO_LINKS);
    }

    /** Lexically relative paths only. Canonical-prefix checks alone miss dangling symlinks. */
    static File resolve(File root, String path) throws IOException {
        root = root.getAbsoluteFile();
        if (!stat(root).isDirectory()) throw new IOException("项目目录不存在或不可用");
        if (path == null || path.length() > 4096 || path.startsWith("/")
                || path.indexOf('\\') >= 0 || path.indexOf('\0') >= 0)
            throw new IOException("请指定项目内相对路径");
        File file = root;
        for (String part : path.split("/")) {
            if (part.isEmpty() || ".".equals(part)) continue;
            if ("..".equals(part)) throw new IOException("路径不能包含 ..");
            file = new File(file, part);
            try {
                BasicFileAttributes attrs = stat(file);
                if (!attrs.isDirectory() && !attrs.isRegularFile())
                    throw new IOException("不支持符号链接或特殊文件");
            } catch (NoSuchFileException missing) {
                // The caller may be creating a new leaf or nested directories.
            }
        }
        return file;
    }

    private static String relative(File root, File file) {
        return root.equals(file) ? "." : root.toPath().relativize(file.toPath()).toString();
    }

    private static void ensureDirectory(File root, File dir) throws IOException {
        Files.createDirectories(dir.toPath());
        if (!stat(resolve(root, relative(root, dir))).isDirectory())
            throw new IOException("目标不是目录");
    }

    private static JSONObject list(File root, File dir, JSONObject result, AtomicBoolean cancelled)
            throws Exception {
        ArrayList<JSONObject> entries = new ArrayList<>();
        boolean truncated = false;
        int inspected = 0;
        try (DirectoryStream<Path> children = Files.newDirectoryStream(dir.toPath())) {
            for (Path path : children) {
                check(cancelled);
                if (++inspected > MAX_LIST) { truncated = true; break; }
                File file = path.toFile();
                BasicFileAttributes attrs;
                try { attrs = stat(file); } catch (NoSuchFileException gone) { continue; }
                if (!attrs.isDirectory() && !attrs.isRegularFile()) continue;
                entries.add(new JSONObject().put("name", file.getName()).put("path", relative(root, file))
                        .put("dir", attrs.isDirectory()).put("size", attrs.size())
                        .put("mtime", attrs.lastModifiedTime().toMillis()));
            }
        }
        entries.sort(Comparator.comparing((JSONObject o) -> !o.optBoolean("dir"))
                .thenComparing(o -> o.optString("name"), String.CASE_INSENSITIVE_ORDER));
        return result.put("entries", new JSONArray(entries)).put("truncated", truncated);
    }

    private static byte[] read(File file, AtomicBoolean cancelled) throws IOException {
        BasicFileAttributes attrs = stat(file);
        if (!attrs.isRegularFile()) throw new IOException("请选择普通文件");
        if (attrs.size() > FILE_BYTES) throw new IOException("文本工具只支持 4 MiB 以内文件");
        try (InputStream input = Files.newInputStream(file.toPath(), NO_LINKS)) {
            ByteArrayOutputStream data = new ByteArrayOutputStream((int)attrs.size());
            byte[] buf = new byte[16384];
            int count;
            while ((count = input.read(buf)) != -1) {
                check(cancelled);
                if (data.size() + count > FILE_BYTES) throw new IOException("文件超过 4 MiB");
                data.write(buf, 0, count);
            }
            return data.toByteArray();
        }
    }

    private static String decode(byte[] data) throws IOException {
        try {
            String text = StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(data)).toString();
            if (text.indexOf('\0') >= 0) throw new IOException("不支持含空字节的二进制文件");
            return text;
        } catch (CharacterCodingException invalid) {
            throw new IOException("请使用 UTF-8 文本文件");
        }
    }

    private static String hash(byte[] data) throws Exception {
        String digits = "0123456789abcdef";
        StringBuilder hex = new StringBuilder(64);
        for (byte b : MessageDigest.getInstance("SHA-256").digest(data))
            hex.append(digits.charAt((b & 255) >>> 4)).append(digits.charAt(b & 15));
        return hex.toString();
    }

    // Serialize revision checks and publication across chats using the same project.
    private static synchronized JSONObject write(File root, File file, JSONObject args,
                                                JSONObject result, AtomicBoolean cancelled)
            throws Exception {
        if (file.equals(root)) throw new IOException("请输入文件名");
        String content = string(args, "content", null);
        if (content.length() > FILE_BYTES || content.indexOf('\0') >= 0
                || !StandardCharsets.UTF_8.newEncoder().canEncode(content))
            throw new IOException("内容必须是 4 MiB 以内的有效 UTF-8 文本");
        byte[] bytes = content.getBytes(StandardCharsets.UTF_8);
        if (bytes.length > FILE_BYTES) throw new IOException("内容超过 4 MiB");
        String expected = string(args, "sha256", "");
        boolean create = expected.isEmpty();
        check(cancelled);
        if (create) {
            ensureDirectory(root, file.getParentFile());
            // Android may disallow hard links. O_EXCL is atomic and never clobbers another writer.
            try (OutputStream out = Files.newOutputStream(file.toPath(),
                    StandardOpenOption.WRITE, StandardOpenOption.CREATE_NEW, NO_LINKS)) {
                out.write(bytes);
            } catch (java.nio.file.FileAlreadyExistsException exists) {
                throw new IOException("文件已存在，请先读取并提供当前 sha256");
            }
            return result.put("created", true).put("size", bytes.length).put("sha256", hash(bytes));
        }
        File temp = File.createTempFile(".mw-write-", ".tmp", file.getParentFile());
        try {
            try (OutputStream out = Files.newOutputStream(temp.toPath(), StandardOpenOption.WRITE, NO_LINKS)) {
                out.write(bytes);
            }
            check(cancelled);
            resolve(root, relative(root, file));
            if (!expected.equalsIgnoreCase(hash(read(file, cancelled))))
                throw new IOException("文件已变更，请重新读取并核对后再保存");
            check(cancelled);
            Files.move(temp.toPath(), file.toPath(), StandardCopyOption.ATOMIC_MOVE,
                    StandardCopyOption.REPLACE_EXISTING);
        } finally {
            Files.deleteIfExists(temp.toPath());
        }
        return result.put("created", false).put("size", bytes.length).put("sha256", hash(bytes));
    }

    private static JSONObject search(File root, File dir, String query, JSONObject result,
                                     AtomicBoolean cancelled) throws Exception {
        if (query.isEmpty() || query.length() > 256 || query.indexOf('\n') >= 0)
            throw new IOException("搜索词需要 1 到 256 个字符的单行文本");
        ArrayDeque<File> pending = new ArrayDeque<>();
        pending.add(dir);
        JSONArray matches = new JSONArray();
        int inspected = 0, skipped = 0;
        long budget = 16 * 1024 * 1024;
        boolean truncated = false;
        scan: while (!pending.isEmpty()) {
            File current = resolve(root, relative(root, pending.remove()));
            try (DirectoryStream<Path> children = Files.newDirectoryStream(current.toPath())) {
                for (Path path : children) {
                    check(cancelled);
                    if (++inspected > 2048) { truncated = true; break scan; }
                    File file = path.toFile();
                    BasicFileAttributes attrs;
                    String text;
                    try {
                        attrs = stat(file);
                        if (attrs.isDirectory()) { pending.add(file); continue; }
                        if (!attrs.isRegularFile() || attrs.size() > FILE_BYTES) { skipped++; continue; }
                        budget -= attrs.size();
                        if (budget < 0) { truncated = true; break scan; }
                        text = decode(read(file, cancelled));
                    } catch (InterruptedIOException stop) {
                        throw stop;
                    } catch (IOException unreadable) { skipped++; continue; }
                    int start = 0, number = 1;
                    for (int hit = text.indexOf(query); hit >= 0; hit = text.indexOf(query, start)) {
                        check(cancelled);
                        int end;
                        while ((end = text.indexOf('\n', start)) >= 0 && end < hit) {
                            start = end + 1;
                            number++;
                        }
                        if (end < 0) end = text.length();
                        int left = Math.max(start, hit - 100), right = Math.min(end, hit + 300);
                        if (left > start && Character.isLowSurrogate(text.charAt(left))) left--;
                        if (right < end && Character.isLowSurrogate(text.charAt(right))) right++;
                        matches.put(new JSONObject().put("path", relative(root, file))
                                .put("line", number).put("text", text.substring(left, right)));
                        if (matches.length() >= 100) { truncated = true; break scan; }
                        if (end == text.length()) break;
                        start = end + 1;
                        number++;
                    }
                }
            }
        }
        return result.put("query", query).put("matches", matches)
                .put("truncated", truncated).put("skipped", skipped);
    }

    private static JSONObject shell(File root, JSONObject args, AtomicBoolean cancelled,
                                    Consumer<String> stream) throws Exception {
        String command = string(args, "command", "");
        if (command.trim().isEmpty() || command.indexOf('\0') >= 0
                || command.getBytes(StandardCharsets.UTF_8).length > 120 * 1024)
            throw new IOException("请输入非空且不超过 120 KiB 的命令");
        int timeout = integer(args, "timeout", 90, 1, 600);
        File cwd = resolve(root, string(args, "cwd", "."));
        if (!stat(cwd).isDirectory()) throw new IOException("工作目录不可用");
        boolean group = new File(SETSID).canExecute();
        // A fixed wrapper reports the new process group before untrusted output can arrive.
        // The command is a separate argv element, never concatenated into this script.
        ProcessBuilder pb = group
                ? new ProcessBuilder(SETSID, SHELL, "-c", "echo $$; exec /system/bin/sh -c \"$1\"", "mw", command)
                : new ProcessBuilder(SHELL, "-c", command);
        pb.directory(cwd).redirectErrorStream(true);
        Map<String, String> env = pb.environment();
        env.clear();
        env.put("PATH", "/system/bin:/system/xbin");
        env.put("HOME", root.getPath());
        env.put("TMPDIR", root.getPath());
        env.put("PWD", cwd.getPath());
        env.put("LANG", "C.UTF-8");
        env.put("ANDROID_ROOT", "/system");
        env.put("ANDROID_DATA", "/data");
        env.put("SHELL", SHELL);
        check(cancelled);
        long started = System.nanoTime();
        Process proc = pb.start();
        int pgid = 0, exit = -1;
        boolean timedOut = false, stopped = false;
        StringBuilder output = new StringBuilder();
        boolean truncated = false;
        try (InputStream input = proc.getInputStream()) {
            proc.getOutputStream().close();
            if (group) {
                int b, candidate = 0;
                while ((b = input.read()) != '\n') {
                    if (b < '0' || b > '9' || candidate > 9999999)
                        throw new IOException("无法建立命令进程组");
                    candidate = candidate * 10 + b - '0';
                }
                if (candidate <= 1) throw new IOException("无效命令进程组");
                pgid = candidate;
            }
            // InputStreamReader.ready() can still block on a partial UTF-8 sequence. Read only
            // bytes already in the pipe and carry an incomplete character to the next poll.
            CharsetDecoder decoder = StandardCharsets.UTF_8.newDecoder()
                    .onMalformedInput(CodingErrorAction.REPLACE);
            ByteBuffer bytes = ByteBuffer.allocate(8192);
            CharBuffer chars = CharBuffer.allocate(bytes.capacity());
            for (;;) {
                stopped = cancelled.get() || Thread.currentThread().isInterrupted();
                timedOut = !stopped && System.nanoTime() - started >= TimeUnit.SECONDS.toNanos(timeout);
                if (stopped || timedOut) break;
                boolean done = !proc.isAlive();
                int available = input.available();
                if (available == 0 && !done) {
                    Thread.sleep(20);
                    continue;
                }
                if (available > 0) {
                    int n = input.read(bytes.array(), bytes.position(), Math.min(available, bytes.remaining()));
                    if (n > 0) bytes.position(bytes.position() + n);
                }
                boolean eof = done && available == 0;
                bytes.flip();
                chars.clear();
                decoder.decode(bytes, chars, eof);
                bytes.compact();
                int take = truncated ? 0 : Math.min(chars.position(), MAX_OUTPUT - output.length());
                if (take > 0 && Character.isHighSurrogate(chars.get(take - 1))) take--;
                if (take < chars.position()) truncated = true;
                if (take > 0) {
                    output.append(chars.array(), 0, take);
                    if (stream != null) stream.accept(new String(chars.array(), 0, take));
                }
                if (eof) {
                    exit = proc.exitValue();
                    break;
                }
            }
        } finally {
            if (pgid > 1) {
                try { Os.kill(-pgid, OsConstants.SIGKILL); }
                catch (android.system.ErrnoException alreadyExited) { /* Usually ESRCH. */ }
            }
            if (proc.isAlive()) proc.destroyForcibly();
            proc.waitFor(2, TimeUnit.SECONDS);
        }
        return new JSONObject().put("ok", exit == 0 && !timedOut && !stopped)
                .put("output", output.toString()).put("truncated", truncated)
                .put("exitCode", exit).put("timedOut", timedOut).put("cancelled", stopped)
                .put("durationMs", TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started))
                .put("cwd", relative(root, cwd));
    }
}
