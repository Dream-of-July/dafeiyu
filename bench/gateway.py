"""Translate Chat Completions to the local gateway's JSON-only protocol."""

import json
import re
from time import time
from uuid import uuid4

DEV_OUTPUT = 8000
MODEL = "gpt-6.1-terra"
ROUTE_CHANGED = "Benchmark stopped: the gateway is not using the route this run asked for."
IMAGE = re.compile(r"^data:image/(jpeg|png|gif|webp);base64,")


def translate(body, model):
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages or any(
        not isinstance(message, dict) or message.get("role") not in
        ("system", "developer", "user", "assistant", "tool", "function")
        for message in messages
    ):
        raise ValueError("invalid messages")
    for message in messages:
        content = message.get("content")
        if isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    raise ValueError("invalid content part")
                if part.get("type") == "image_url":
                    image = part.get("image_url")
                    if not isinstance(image, dict) or not isinstance(image.get("url"), str) or not IMAGE.match(image["url"]):
                        raise ValueError("expected an inline image")

    format_ = body.get("response_format") or {}
    tools = body.get("tools") or []
    if not isinstance(format_, dict) or not isinstance(tools, list):
        raise ValueError("invalid response format or tools")
    upstream = dict(model=model, max_tokens=DEV_OUTPUT, stream=False,
                    response_format={"type": "json_object"})
    mode = format_.get("type")
    if (len(messages) == 2 and messages[0]["role"] == "system"
            and isinstance(messages[0].get("content"), str) and messages[1]["role"] == "user"
            and body.get("stream") is False and mode == "json_object"
            and not any(key in body for key in ("tools", "tool_choice", "functions", "function_call"))):
        validate_user(messages[1].get("content"))
        return dict(body, model=model, max_tokens=DEV_OUTPUT), "native", ()

    system, conversation = [], []
    for message in messages:
        if message["role"] in ("system", "developer"):
            content = message.get("content")
            if isinstance(content, str):
                system.append(content)
            elif isinstance(content, list) and all(
                part.get("type") == "text" and isinstance(part.get("text"), str) for part in content
            ):
                system.append("\n".join(part["text"] for part in content))
            else:
                raise ValueError("invalid instructions")
        else:
            conversation.append(message)
    if len(conversation) == 1 and conversation[0]["role"] == "user":
        user = conversation[0].get("content")
    else:
        user = transcript(conversation)
    validate_user(user)

    if tools:
        names = []
        functions = []
        for tool in tools:
            function = tool.get("function") if isinstance(tool, dict) and tool.get("type") == "function" else None
            if not isinstance(function, dict) or not isinstance(function.get("name"), str) or not function["name"]:
                raise ValueError("invalid function definition")
            names.append(function["name"])
            functions.append({key: function[key] for key in ("name", "description", "parameters") if key in function})
        system.extend((
            'Return one JSON object of the form {"content": string or null, "tool_calls": '
            '[{"name": string, "arguments": object}]}. Use an empty array for no tool calls.',
            "Function definitions: " + json.dumps(functions, ensure_ascii=False),
            tool_choice(body.get("tool_choice")),
        ))
        mode = "tools"
    else:
        names = []
        if mode in ("json_object", "json_schema"):
            system.append("Return the requested JSON object directly, without an enclosing content field.")
            if mode == "json_schema":
                system.append("JSON schema: " + json.dumps(format_.get("json_schema"), ensure_ascii=False))
            mode = "json"
        else:
            system.append('Return one JSON object of the form {"content": string}.')
            mode = "text"
    upstream["messages"] = [{"role": "system", "content": "\n\n".join(system)},
                            {"role": "user", "content": user}]
    return upstream, mode, names


def validate_user(content):
    if isinstance(content, str):
        return
    if not isinstance(content, list) or not 1 <= len(content) <= 5 or any(
        part.get("type") != "image_url"
        and (part.get("type") != "text" or not isinstance(part.get("text"), str))
        for part in content
    ):
        raise ValueError("invalid user message")


def transcript(messages):
    lines, images = [], []
    for message in messages:
        content = message.get("content")
        if isinstance(content, list):
            parts = []
            for part in content:
                if part.get("type") == "image_url":
                    images.append(part)
                    part = {"type": "image_url", "image_index": len(images)}
                parts.append(part)
            message = dict(message, content=parts)
        lines.append(json.dumps(message, ensure_ascii=False))
    text = "\n".join(lines)
    return [{"type": "text", "text": text}, *images] if images else text


def tool_choice(choice):
    if choice is None or choice == "auto":
        return 'Tool choice "auto" allows zero or more calls.'
    if choice == "none":
        return 'Tool choice "none" requires an empty tool_calls array.'
    if choice == "required":
        return 'Tool choice "required" requires at least one call.'
    if isinstance(choice, dict) and choice.get("type") == "function":
        function = choice.get("function")
        if isinstance(function, dict) and isinstance(function.get("name"), str):
            return "The tool choice requires calling " + json.dumps(function["name"], ensure_ascii=False) + "."
    raise ValueError("invalid tool choice")


def json_object(data):
    def reject_constant(_):
        raise ValueError("invalid JSON constant")

    value = json.loads(data, parse_constant=reject_constant)
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def tool_call(call):
    """Accept the requested shape and the native function-call shape, with arguments as an object or as JSON text."""
    if isinstance(call, dict) and isinstance(call.get("function"), dict):
        call = call["function"]
    if not isinstance(call, dict) or not isinstance(call.get("name"), str):
        raise ValueError("invalid tool call")
    arguments = call.get("arguments", {})
    if isinstance(arguments, str):
        arguments = json_object(arguments or "{}")
    if not isinstance(arguments, dict):
        raise ValueError("invalid tool call")
    return call["name"], arguments


def completion(data, model, mode, names):
    upstream = json_object(data)
    choices = upstream.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise ValueError("invalid gateway choices")
    choice = choices[0]
    message = choice.get("message")
    if choice.get("finish_reason") != "stop" or not isinstance(message, dict) or not isinstance(message.get("content"), str):
        raise ValueError("incomplete gateway response")
    raw_content = message["content"]
    value = json_object(raw_content)
    response_id = uuid4().hex
    answer = {"role": "assistant"}
    reason = "stop"
    if mode == "json":
        answer["content"] = raw_content
    elif mode == "text" and isinstance(value.get("content"), str):
        answer["content"] = value["content"]
    elif (mode == "tools" and value.keys() & {"content", "tool_calls"}
            and isinstance(value.get("content"), (str, type(None)))
            and isinstance(value.get("tool_calls"), (list, type(None)))):
        # A left-out field means the same as an empty one, as long as the other one says something.
        if "tool_calls" not in value and not value["content"]:
            raise ValueError("invalid model JSON")
        answer["content"] = value.get("content")
        calls = []
        for index, call in enumerate(value.get("tool_calls") or []):
            name, arguments = tool_call(call)
            if name not in names:
                raise ValueError("invalid tool call")
            calls.append({
                "id": f"call_{response_id}_{index}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
            })
        if calls:
            answer["tool_calls"] = calls
            reason = "tool_calls"
    else:
        raise ValueError("invalid model JSON")
    result = {"id": "chatcmpl-" + response_id, "object": "chat.completion", "created": int(time()),
              "model": model, "choices": [{"index": 0, "message": answer, "finish_reason": reason}]}
    if isinstance(upstream.get("usage"), dict):
        result["usage"] = upstream["usage"]
    return result


def events(result, include_usage):
    base = {key: result[key] for key in ("id", "model", "created")}
    base["object"] = "chat.completion.chunk"
    if include_usage:
        base["usage"] = None
    choice = result["choices"][0]
    message = choice["message"]

    def chunk(delta, finish=None):
        return dict(base, choices=[{"index": 0, "delta": delta, "finish_reason": finish}])

    yield chunk({"role": "assistant"})
    if message["content"] is not None:
        yield chunk({"content": message["content"]})
    for index, call in enumerate(message.get("tool_calls", [])):
        yield chunk({"tool_calls": [dict(call, index=index)]})
    yield chunk({}, choice["finish_reason"])
    if include_usage and "usage" in result:
        yield dict(base, choices=[], usage=result["usage"])
