"""Streaming model/tool loop with explicit host policy and effect callbacks.

The host owns prompts, authorization, tool execution, receipts, resources and
context policy. This module only assembles a complete model step, validates its
tool batch and supplies results to the following model step. It never retries.
"""
from __future__ import annotations

import json

from ai_platform.contracts.inference import InferenceError


def run_turn(messages, schemas, request, *, output, cancel_event, client_factory,
             execute_tool, check_cancel, context_guard, before_request=None,
             on_response=None, max_rounds, max_calls, max_result_bytes):
    """Yield provider events and execute only a complete, validated tool batch.

``execute_tool(call)`` returns the host's JSON-compatible result payload and is
responsible for policy checks and receipts. ``check_cancel(event)`` and
``context_guard(messages, schemas, output)`` retain the host's error policy.
The caller owns resources and must close them when this generator is closed.
"""
    client = None
    total_calls = 0
    for round_number in range(max_rounds):
        check_cancel(cancel_event)
        context_guard(messages, schemas, output)
        if client is None:
            client = client_factory(cancel_event=cancel_event)
        if before_request is not None:
            before_request(messages, schemas, output, round_number + 1)
        stream = client.stream(messages, model=request.get("model", "auto"), max_tokens=output,
                               local_options=request.get("local_options", {}), tools=schemas, tool_choice="auto",
                               cancel_event=cancel_event, on_response=on_response)
        calls, content, finish = {}, [], None
        try:
            for event in stream:
                check_cancel(cancel_event)
                if not isinstance(event, dict) or "error" in event:
                    raise InferenceError("本地模型返回错误；本轮工具未继续执行。")
                for choice in event.get("choices", []):
                    if choice.get("index", 0) != 0:
                        raise InferenceError("文件工具入口仅支持一个候选答复。")
                    delta = choice.get("delta", {})
                    if isinstance(delta.get("content"), str):
                        content.append(delta["content"])
                    for fragment in delta.get("tool_calls", []):
                        index = fragment.get("index")
                        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < 8:
                            raise InferenceError("工具调用序号无效，尚未执行。")
                        call = calls.setdefault(index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                        if fragment.get("type", "function") != "function":
                            raise InferenceError("不支持此工具类型。")
                        for key in ("id",):
                            if key in fragment:
                                if not isinstance(fragment[key], str):
                                    raise InferenceError("工具调用格式无效。")
                                call[key] += fragment[key]
                        function = fragment.get("function", {})
                        for key in ("name", "arguments"):
                            if key in function:
                                if not isinstance(function[key], str):
                                    raise InferenceError("工具调用参数无效。")
                                call["function"][key] += function[key]
                        if len(json.dumps(call)) > 65536:
                            raise InferenceError("工具调用超过大小上限，尚未执行。")
                    if choice.get("finish_reason") is not None:
                        finish = choice["finish_reason"]
                yield event
        finally:
            close = getattr(stream, "close", None)
            if close:
                close()
        check_cancel(cancel_event)
        if finish == "length":
            raise InferenceError("模型输出达到上限，工具参数可能未完成；本轮工具未执行。")
        if not calls:
            if finish != "stop":
                raise InferenceError("模型未返回明确完成状态，不能确认任务完成。")
            return
        if finish != "tool_calls":
            raise InferenceError("工具调用未完整结束，尚未执行。")
        if round_number == max_rounds - 1 or total_calls + len(calls) > max_calls:
            raise InferenceError("已达到本轮文件任务步骤上限；后续工具未执行。请核对现有回执后继续。")
        assembled = [calls[key] for key in sorted(calls)]
        if any(not call["id"] or not call["function"]["name"] for call in assembled) or len({call["id"] for call in assembled}) != len(assembled):
            raise InferenceError("工具调用标识不完整或重复，尚未执行。")
        messages.append({"role": "assistant", "content": "".join(content) or None, "tool_calls": assembled})
        for call in assembled:
            check_cancel(cancel_event)
            total_calls += 1
            payload = execute_tool(call)
            check_cancel(cancel_event)
            rendered = json.dumps(payload, ensure_ascii=False)
            if len(rendered.encode("utf-8")) > max_result_bytes:
                raise InferenceError("工具返回超过本轮材料上限；已完成操作请核对回执，未继续调用模型。")
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": rendered})
