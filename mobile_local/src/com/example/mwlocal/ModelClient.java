package com.example.mwlocal;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;
import org.json.JSONTokener;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InterruptedIOException;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.Proxy;
import java.net.SocketTimeoutException;
import java.net.URI;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Base64;
import java.util.HashSet;
import java.util.Set;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;

/** Non-streaming, single-attempt model requests. Only the app's native layer sees the key.
 * The returned assistant message is for in-memory continuation on the same source.
 * Never surface _mwNative or reasoning_content to the UI, logs, or a different source.
 */
final class ModelClient {
    private static final int MAX_REQUEST = 8 * 1024 * 1024;
    private static final int MAX_RESPONSE = 4 * 1024 * 1024;
    private static final String PRIVATE = "_mwNative";

    private ModelClient() {}

    private static final class Failure extends IOException {
        Failure(String text) { super(text); }
    }

    private static void check(AtomicBoolean cancelled) throws InterruptedIOException {
        if (cancelled.get() || Thread.currentThread().isInterrupted()) {
            throw new InterruptedIOException("已取消请求");
        }
    }

    static void validate(JSONObject profile) throws Exception {
        String protocol = profile.optString("protocol");
        if (!"chat".equals(protocol) && !"responses".equals(protocol) && !"anthropic".equals(protocol)) {
            throw new Failure("请选择 Chat Completions、Responses 或 Anthropic 协议");
        }
        String effort = profile.optString("effort", "");
        if (!effort.isEmpty() && !"low".equals(effort) && !"medium".equals(effort) && !"high".equals(effort)) {
            throw new Failure("推理强度应为默认、low、medium 或 high");
        }
        endpoint(profile, "/models");
    }

    private static boolean loopback(String host) {
        return "localhost".equalsIgnoreCase(host) || "127.0.0.1".equals(host) || "[::1]".equals(host);
    }

    private static URL endpoint(JSONObject profile, String suffix) throws Failure {
        String base = profile.optString("baseUrl", "").trim();
        try {
            URI uri = new URI(base);
            String host = uri.getHost();
            if (host != null && uri.getRawUserInfo() == null && uri.getRawQuery() == null &&
                    uri.getRawFragment() == null && uri.getPort() != 0 && uri.getPort() <= 65535 &&
                    ("https".equalsIgnoreCase(uri.getScheme()) ||
                     ("http".equalsIgnoreCase(uri.getScheme()) && loopback(host)))) {
                URL url = new URL((base.endsWith("/") ? base.substring(0, base.length() - 1) : base) + suffix);
                if (host.equalsIgnoreCase(url.getHost()) && url.getUserInfo() == null &&
                        uri.getPort() == url.getPort()) return url;
            }
        } catch (Exception ignored) {
            // URI and URL parsing errors can include a pasted credential.
        }
        throw new Failure("请填写不含账号、查询参数和片段的 HTTPS 基础地址。仅本机地址允许 HTTP");
    }

    static JSONArray models(JSONObject profile, String key, AtomicBoolean cancelled) throws Exception {
        validate(profile);
        JSONObject reply = request(profile, key, "/models", null, cancelled);
        JSONArray data = reply.optJSONArray("data");
        if (data == null) throw new Failure("未收到模型清单，可手动填写模型 ID");
        JSONArray ids = new JSONArray();
        Set<String> seen = new HashSet<>();
        for (int i = 0; i < data.length(); i++) {
            JSONObject row = data.optJSONObject(i);
            if (row == null || !(row.opt("id") instanceof String)) continue;
            String id = row.optString("id").trim();
            if (!id.isEmpty() && id.length() <= 512 && seen.add(id)) ids.put(id);
        }
        return ids;
    }

    static JSONObject call(JSONObject profile, String key, String system, JSONArray messages,
                           JSONArray tools, AtomicBoolean cancelled) throws Exception {
        check(cancelled);
        validate(profile);
        String model = profile.optString("model", "").trim();
        if (model.isEmpty()) throw new Failure("请先选择或填写模型 ID");
        String protocol = profile.getString("protocol");
        String effort = profile.optString("effort", "");
        boolean anthropic = "anthropic".equals(protocol), responses = "responses".equals(protocol);
        String path = anthropic ? "/messages" : responses ? "/responses" : "/chat/completions";
        JSONObject body = new JSONObject().put("model", model).put("stream", false);
        JSONArray history = new JSONArray();
        if (system != null && !system.isEmpty()) {
            if (anthropic || responses) body.put(anthropic ? "system" : "instructions", system);
            else history.put(turn("system", system));
        }
        if (anthropic) {
            body.put("max_tokens", 8192);
            if (!effort.isEmpty()) body.put("output_config", new JSONObject().put("effort", effort));
        } else if (responses) {
            body.put("store", false).put("include", new JSONArray().put("reasoning.encrypted_content"));
            if (!effort.isEmpty()) body.put("reasoning", new JSONObject().put("effort", effort));
        } else if (!effort.isEmpty()) body.put("reasoning_effort", effort);
        if (tools == null) tools = new JSONArray();
        Set<String> names = new HashSet<>();
        JSONArray specs = new JSONArray();
        for (int i = 0; i < tools.length(); i++) {
            JSONObject f = tools.getJSONObject(i).getJSONObject("function");
            names.add(f.getString("name"));
            if (!anthropic && !responses) {
                specs.put(tools.getJSONObject(i));
                continue;
            }
            JSONObject spec = new JSONObject().put("name", f.getString("name"))
                    .put("description", f.optString("description", ""))
                    .put(anthropic ? "input_schema" : "parameters", f.getJSONObject("parameters"));
            // MW tool schemas include optional arguments. Do not promote these to required.
            if (responses) spec.put("type", "function").put("strict", false);
            specs.put(spec);
        }
        if (specs.length() > 0) body.put("tools", specs);
        // Only native state returned in this run can carry hidden model-specific data.
        // Fail closed on a mid-run profile change, before any network call.
        String binding = new JSONArray().put(profile.optString("id")).put(protocol)
                .put(profile.getString("baseUrl")).put(model).toString();
        appendMessages(history, messages, protocol, binding);
        body.put(responses ? "input" : "messages", history);
        JSONObject reply = request(profile, key, path, body, cancelled);
        check(cancelled);
        try {
            JSONObject message = parseMessage(reply, protocol, names);
            if (message.has("tool_calls") || message.has("reasoning_content")) {
                JSONObject state = message.optJSONObject(PRIVATE);
                if (state == null) state = new JSONObject();
                message.put(PRIVATE, state.put("binding", binding));
            }
            // A credential can be split over more than one generated text block.
            if (key != null && !key.trim().isEmpty() && message.getString("content").contains(key.trim())) {
                throw new Failure("服务回显了密钥，已拒绝此响应");
            }
            JSONObject raw = reply.optJSONObject("usage");
            if (raw == null) raw = new JSONObject();
            JSONObject usage = new JSONObject()
                    .put("input", Math.max(0, raw.optInt("input_tokens", raw.optInt("prompt_tokens", 0))))
                    .put("output", Math.max(0, raw.optInt("output_tokens", raw.optInt("completion_tokens", 0))));
            return new JSONObject().put("message", message).put("usage", usage)
                    .put("model", reply.opt("model") instanceof String ? reply.optString("model") : model);
        } catch (JSONException invalid) {
            throw new Failure("返回数据与所选协议不符，请核对模型和基础地址");
        }
    }

    private static JSONObject turn(String role, Object content) throws JSONException {
        return new JSONObject().put("role", role).put("content", content);
    }

    private static void checkImage(String mime, String data) throws Failure {
        if (data.length() > MAX_REQUEST) throw new Failure("图片过大，请缩小后再发送");
        byte[] image;
        try {
            image = Base64.getDecoder().decode(data);
        } catch (IllegalArgumentException invalid) {
            throw new Failure("图片 Base64 编码无效");
        }
        // Verify the file signature without rasterizing untrusted image data on the phone.
        if (image.length >= 12) {
            if ("image/png".equals(mime) && (image[0] & 255) == 137 &&
                    "PNG\r\n\u001a\n".equals(new String(image, 1, 7, StandardCharsets.US_ASCII))) return;
            if ("image/jpeg".equals(mime) && (image[0] & 255) == 255 &&
                    (image[1] & 255) == 216 && (image[2] & 255) == 255) return;
            if ("image/webp".equals(mime) && "RIFF".equals(new String(image, 0, 4, StandardCharsets.US_ASCII))
                    && "WEBP".equals(new String(image, 8, 4, StandardCharsets.US_ASCII))) return;
        }
        throw new Failure("图片内容和格式不符，请使用 JPEG、PNG 或 WebP");
    }

    /** Rebuild the user's multipart input on each request, including tool continuation.
     * Never forward arbitrary URLs, paths or unvalidated extra fields to a model provider. */
    private static JSONArray userParts(JSONArray parts, String protocol) throws Exception {
        boolean responses = "responses".equals(protocol), anthropic = "anthropic".equals(protocol);
        JSONArray result = new JSONArray();
        boolean hasImage = false;
        for (int i = 0; i < parts.length(); i++) {
            JSONObject part = parts.optJSONObject(i);
            if (part == null) throw new Failure("附件格式无效");
            String type = part.optString("type");
            if ("text".equals(type) && part.opt("text") instanceof String) {
                String text = part.getString("text");
                if (!text.isEmpty()) result.put(new JSONObject().put("type", responses ? "input_text" : "text")
                        .put("text", text));
                continue;
            }
            JSONObject image = part.optJSONObject("image_url");
            if (!"image_url".equals(type) || image == null || !(image.opt("url") instanceof String)) {
                throw new Failure("仅支持文字和内嵌图片附件");
            }
            if (hasImage) throw new Failure("每条消息最多附一张图片");
            hasImage = true;
            String url = image.getString("url");
            int comma = url.indexOf(',');
            if (comma < 0 || comma > 32 || !url.substring(0, comma).matches("data:image/(png|jpeg|webp);base64")) {
                throw new Failure("仅可发送本机内嵌 JPEG、PNG 或 WebP，不支持远程图片地址");
            }
            String mime = url.substring(5, url.indexOf(';'));
            String data = url.substring(comma + 1);
            checkImage(mime, data);
            if (anthropic) {
                result.put(new JSONObject().put("type", "image").put("source", new JSONObject()
                        .put("type", "base64").put("media_type", mime).put("data", data)));
            } else if (responses) {
                result.put(new JSONObject().put("type", "input_image").put("image_url", url).put("detail", "auto"));
            } else {
                result.put(new JSONObject().put("type", "image_url").put("image_url", new JSONObject().put("url", url)));
            }
        }
        if (result.length() == 0) throw new Failure("请先填写消息或选择一张图片");
        return result;
    }

    private static void appendMessages(JSONArray history, JSONArray messages, String protocol, String binding)
            throws Exception {
        boolean anthropic = "anthropic".equals(protocol), responses = "responses".equals(protocol);
        JSONArray resultGroup = null;
        for (int i = 0; i < messages.length(); i++) {
            JSONObject row = messages.getJSONObject(i);
            String role = row.getString("role");
            JSONObject nativeState = row.optJSONObject(PRIVATE);
            if (nativeState != null && !binding.equals(nativeState.optString("binding"))) {
                throw new Failure("来源或模型已改变，已停止发送本轮工具记录");
            }
            if (!row.isNull("content") && !(row.opt("content") instanceof String)) {
                JSONArray parts = row.optJSONArray("content");
                if (!"user".equals(role) || parts == null) throw new Failure("仅用户消息可附图片");
                resultGroup = null;
                history.put(turn("user", userParts(parts, protocol)));
                continue;
            }
            if (!anthropic && !responses) {
                history.put(new JSONObject(row, new String[] {
                        "role", "content", "tool_calls", "tool_call_id", "reasoning_content"}));
                continue;
            }
            String text = row.isNull("content") ? "" : row.getString("content");
            if ("tool".equals(role)) {
                String id = row.getString("tool_call_id");
                if (responses) {
                    history.put(new JSONObject().put("type", "function_call_output").put("call_id", id)
                            .put("output", text));
                } else {
                    // Anthropic requires every result of a parallel batch in one user turn.
                    if (resultGroup == null) {
                        resultGroup = new JSONArray();
                        history.put(turn("user", resultGroup));
                    }
                    resultGroup.put(new JSONObject().put("type", "tool_result")
                            .put("tool_use_id", id).put("content", text));
                }
                continue;
            }
            resultGroup = null;
            if (!"assistant".equals(role)) {
                history.put(turn(role, text));
                continue;
            }
            if (nativeState != null && protocol.equals(nativeState.optString("protocol"))) {
                JSONArray blocks = nativeState.getJSONArray("blocks");
                if (anthropic) history.put(turn(role, blocks));
                else for (int j = 0; j < blocks.length(); j++) history.put(blocks.getJSONObject(j));
                continue;
            }
            JSONArray calls = row.optJSONArray("tool_calls");
            if (calls == null || calls.length() == 0) {
                history.put(turn(role, text));
                continue;
            }
            JSONArray blocks = new JSONArray();
            if (!text.isEmpty()) {
                if (responses) history.put(turn(role, text));
                else blocks.put(new JSONObject().put("type", "text").put("text", text));
            }
            for (int j = 0; j < calls.length(); j++) {
                JSONObject call = calls.getJSONObject(j), f = call.getJSONObject("function");
                JSONObject block = new JSONObject().put("name", f.getString("name"));
                if (anthropic) {
                    blocks.put(block.put("type", "tool_use").put("id", call.getString("id"))
                            .put("input", new JSONObject(f.getString("arguments"))));
                } else {
                    history.put(block.put("type", "function_call").put("call_id", call.getString("id"))
                            .put("arguments", f.getString("arguments")));
                }
            }
            if (anthropic) history.put(turn(role, blocks));
        }
    }

    private static JSONObject parseMessage(JSONObject reply, String protocol, Set<String> names)
            throws Exception {
        JSONObject message = new JSONObject().put("role", "assistant");
        StringBuilder text = new StringBuilder();
        JSONArray calls = new JSONArray();
        boolean refused = false;
        if ("chat".equals(protocol)) {
            JSONObject choice = reply.getJSONArray("choices").getJSONObject(0);
            String finish = choice.optString("finish_reason");
            if ("length".equals(finish)) throw new Failure("模型达到输出上限，未执行此条响应中的工具");
            if ("content_filter".equals(finish)) throw new Failure("模型服务拦截了本轮请求");
            JSONObject assistant = choice.getJSONObject("message");
            if (assistant.opt("content") instanceof String) text.append(assistant.optString("content"));
            if (assistant.opt("refusal") instanceof String && !assistant.optString("refusal").isEmpty()) {
                refused = true;
                text.append(assistant.optString("refusal"));
            }
            if (assistant.opt("reasoning_content") instanceof String) {
                message.put("reasoning_content", assistant.getString("reasoning_content"));
            }
            if (!assistant.isNull("tool_calls")) {
                JSONArray batch = assistant.getJSONArray("tool_calls");
                for (int i = 0; i < batch.length(); i++) {
                    JSONObject raw = batch.getJSONObject(i);
                    if (!"function".equals(raw.optString("type", "function"))) throw new Failure("未知工具类型");
                    JSONObject f = raw.getJSONObject("function");
                    calls.put(function(raw.opt("id"), f.opt("name"), f.opt("arguments")));
                }
            }
        } else {
            boolean anthropic = "anthropic".equals(protocol);
            if (anthropic) {
                String finish = reply.optString("stop_reason");
                if ("max_tokens".equals(finish) || "model_context_window_exceeded".equals(finish)) {
                    throw new Failure("达到模型长度上限，未执行此条响应中的工具");
                }
                refused = "refusal".equals(finish);
            } else if (!"completed".equals(reply.optString("status", "completed"))) {
                throw new Failure("模型没有完成响应，未执行此条响应中的工具");
            }
            JSONArray nativeBlocks = reply.getJSONArray(anthropic ? "content" : "output");
            for (int i = 0; i < nativeBlocks.length(); i++) {
                JSONObject block = nativeBlocks.getJSONObject(i);
                String type = block.getString("type");
                if (anthropic) {
                    if ("text".equals(type)) text.append(block.getString("text"));
                    else if ("tool_use".equals(type)) calls.put(function(block.opt("id"),
                            block.opt("name"), block.getJSONObject("input").toString()));
                    else if (!"thinking".equals(type) && !"redacted_thinking".equals(type)) {
                        throw new Failure("暂不支持此类 Anthropic 响应块");
                    }
                } else if ("function_call".equals(type)) {
                    if (!"completed".equals(block.optString("status", "completed"))) {
                        throw new Failure("工具参数未生成完毕，已停止");
                    }
                    calls.put(function(block.opt("call_id"), block.opt("name"), block.opt("arguments")));
                } else if ("message".equals(type)) {
                    JSONArray content = block.getJSONArray("content");
                    for (int j = 0; j < content.length(); j++) {
                        JSONObject part = content.getJSONObject(j);
                        if ("refusal".equals(part.optString("type"))) {
                            refused = true;
                            text.append(part.getString("refusal"));
                        } else if ("output_text".equals(part.optString("type"))) text.append(part.getString("text"));
                    }
                } else if (!"reasoning".equals(type)) throw new Failure("暂不支持此类 Responses 响应项");
            }
            // Replay only during this tool round. Signed thinking blocks and encrypted
            // reasoning must stay ordered and unchanged relative to their function calls.
            if (calls.length() > 0) {
                message.put(PRIVATE, new JSONObject().put("protocol", protocol).put("blocks", nativeBlocks));
            }
        }
        if (refused && calls.length() > 0) throw new Failure("模型拒绝了请求，未执行附带工具");
        if (calls.length() > 32) throw new Failure("一次返回过多工具请求，已停止");
        Set<String> ids = new HashSet<>();
        for (int i = 0; i < calls.length(); i++) {
            JSONObject call = calls.getJSONObject(i);
            if (!ids.add(call.getString("id")) || !names.contains(call.getJSONObject("function").getString("name"))) {
                throw new Failure("工具调用编号重复或请求了未启用的工具，未执行");
            }
        }
        if (text.toString().trim().isEmpty() && calls.length() == 0) {
            throw new Failure(refused ? "模型拒绝了请求" : "模型未返回正文或工具调用");
        }
        if (calls.length() > 0) message.put("tool_calls", calls);
        return message.put("content", text.toString());
    }

    private static JSONObject function(Object id, Object name, Object args) throws Exception {
        if (!(id instanceof String) || ((String) id).trim().isEmpty() || ((String) id).length() > 512 ||
                !(name instanceof String) || !(args instanceof String)) {
            throw new Failure("模型返回的工具调用格式无效");
        }
        try {
            object((String) args);
        } catch (JSONException invalid) {
            throw new Failure("工具参数不是 JSON 对象，未执行");
        }
        return new JSONObject().put("type", "function").put("id", id)
                .put("function", new JSONObject().put("name", name).put("arguments", args));
    }

    private static JSONObject object(String json) throws JSONException, Failure {
        // Android JSONTokener is recursive. Reject deeply nested remote input before parsing.
        int depth = 0, elements = 0;
        char quote = 0;
        for (int i = 0; i < json.length(); i++) {
            char c = json.charAt(i);
            if (quote != 0) {
                if (c == '\\') i++;
                else if (c == quote) quote = 0;
            } else if (c == '"') quote = c;
            else if (c == '[' || c == '{') {
                elements++;
                if (++depth > 80) throw new Failure("响应中的 JSON 嵌套过深");
            } else if (c == ']' || c == '}') depth--;
            else if (c == ',') elements++;
            else if (c == '/' || c == '#' || c == '\'' || c == ';' || c == '=' || c == 0) {
                throw new Failure("响应中包含无效 JSON");
            }
            if (elements > 100000) throw new Failure("响应中的 JSON 项目过多");
        }
        JSONTokener reader = new JSONTokener(json);
        Object parsed = reader.nextValue();
        if (!(parsed instanceof JSONObject) || reader.nextClean() != 0) throw new JSONException("invalid object");
        return (JSONObject) parsed;
    }

    private static JSONObject request(JSONObject profile, String key, String path, JSONObject body,
                                      AtomicBoolean cancelled) throws Exception {
        check(cancelled);
        String secret = key == null ? "" : key.trim();
        if (!secret.matches("[!-~]*")) throw new Failure("密钥中包含空格或非英文字符");
        URL url = endpoint(profile, path);
        HttpURLConnection connection = (HttpURLConnection) (loopback(url.getHost())
                ? url.openConnection(Proxy.NO_PROXY) : url.openConnection());
        connection.setInstanceFollowRedirects(false);
        connection.setUseCaches(false);
        connection.setConnectTimeout(20000);
        connection.setReadTimeout(body == null ? 30000 : 180000);
        connection.setRequestProperty("Accept", "application/json");
        if ("anthropic".equals(profile.optString("protocol"))) {
            connection.setRequestProperty("anthropic-version", "2023-06-01");
            if (!secret.isEmpty()) connection.setRequestProperty("x-api-key", secret);
        } else if (!secret.isEmpty()) connection.setRequestProperty("Authorization", "Bearer " + secret);
        byte[] payload = body == null ? null : body.toString().getBytes(StandardCharsets.UTF_8);
        if (payload != null && payload.length > MAX_REQUEST) throw new Failure("请求超过 8 MiB，请缩短对话或清理附件");
        AtomicBoolean stopped = new AtomicBoolean();
        FutureTask<JSONObject> pending = new FutureTask<>(() -> {
            try {
                check(stopped);
                if (payload != null) {
                    connection.setRequestMethod("POST");
                    connection.setDoOutput(true);
                    connection.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                    // No buffered redirect/auth challenge replay of a paid request.
                    connection.setFixedLengthStreamingMode(payload.length);
                    try (OutputStream output = connection.getOutputStream()) {
                        check(stopped);
                        output.write(payload);
                    }
                }
                int code = connection.getResponseCode();
                if (code < 200 || code >= 300) throw httpError(code);
                try (InputStream stream = connection.getInputStream()) {
                    ByteArrayOutputStream result = new ByteArrayOutputStream();
                    byte[] buffer = new byte[8192];
                    for (int n; (n = stream.read(buffer)) != -1;) {
                        check(stopped);
                        if (result.size() + n > MAX_RESPONSE) throw new Failure("单次响应超过 4 MiB");
                        result.write(buffer, 0, n);
                    }
                    JSONObject reply = object(result.toString("UTF-8"));
                    if (!reply.isNull("error")) throw new Failure("模型服务返回错误，请检查模型、额度和参数");
                    if (!secret.isEmpty() && echoes(reply, secret)) throw new Failure("服务回显了密钥，已拒绝此响应");
                    return reply;
                }
            } finally {
                connection.disconnect();
            }
        });
        Thread worker = new Thread(pending, "mw-model-http");
        worker.setDaemon(true);
        worker.start();
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(body == null ? 45 : 210);
        try {
            for (;;) {
                check(cancelled);
                try {
                    JSONObject result = pending.get(100, TimeUnit.MILLISECONDS);
                    check(cancelled);
                    return result;
                } catch (TimeoutException waiting) {
                    if (System.nanoTime() >= deadline) throw new Failure("等待模型超时，未自动重试");
                }
            }
        } catch (ExecutionException exception) {
            Throwable error = exception.getCause();
            if (error instanceof Failure) throw (Failure) error;
            if (error instanceof SocketTimeoutException) throw new Failure("连接或读取超时，未自动重试");
            if (error instanceof JSONException) throw new Failure("未收到 JSON 对象，请核对服务地址和协议");
            throw new Failure("连接失败，请检查网络、地址和 HTTPS 证书。未自动重试");
        } finally {
            if (!pending.isDone()) {
                stopped.set(true);
                pending.cancel(true);
                // Some URLConnection implementations block here during a read.
                Thread close = new Thread(connection::disconnect, "mw-model-cancel");
                close.setDaemon(true);
                close.start();
            }
        }
    }

    private static boolean echoes(Object value, String secret) {
        if (value instanceof String) return ((String) value).contains(secret);
        if (value instanceof JSONArray) {
            JSONArray a = (JSONArray) value;
            for (int i = 0; i < a.length(); i++) if (echoes(a.opt(i), secret)) return true;
        } else if (value instanceof JSONObject) {
            JSONObject object = (JSONObject) value;
            java.util.Iterator<?> names = object.keys();
            while (names.hasNext()) {
                String name = (String) names.next();
                if (name.contains(secret) || echoes(object.opt(name), secret)) return true;
            }
        }
        return false;
    }

    private static Failure httpError(int code) {
        String reason;
        if (code >= 300 && code <= 399) reason = "拒绝重定向，请填写服务最终地址";
        else if (code == 401 || code == 403) reason = "请检查 API 密钥及模型权限";
        else if (code == 404) reason = "请核对模型和基础地址是否需要 /v1";
        else if (code == 429) reason = "请求频率受限或可用额度不足";
        else if (code >= 500) reason = "模型服务暂不可用，未自动重试";
        else reason = "请检查协议、工具支持、推理强度和上下文长度";
        return new Failure("HTTP " + code + " · " + reason);
    }
}
