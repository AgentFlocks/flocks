from flocks.session.request_snapshot import build_request_snapshot
from flocks.provider.provider import ChatMessage


def snapshot(messages, **kwargs):
    return build_request_snapshot(messages=messages, tools=[{"name": "bash"}],
                                  options=kwargs.pop("options", {}), provider_id="p", model_id="m", **kwargs)


def test_snapshot_is_detached_and_keeps_input_order_tools_options():
    messages = [ChatMessage(role="system", content="rules"), ChatMessage(role="user", content="question")]
    result = snapshot(messages, options={"temperature": 0.2})
    messages[1].content = "changed"
    assert [m["content"] for m in result["payload"]["messages"]] == ["rules", "question"]
    assert result["payload"]["tools"] == [{"name": "bash"}]
    assert result["payload"]["options"] == {"temperature": 0.2}
    assert not result["truncated"]


def test_snapshot_reports_redaction_and_bounds_large_input():
    result = snapshot([{"role": "user", "content": "data:image/png;base64,SECRET"}],
                      options={"api_key": "SECRET", "extra_headers": {"Authorization": "SECRET"}})
    assert "SECRET" not in str(result)
    assert result["redacted"]
    long = snapshot([{"content": "x" * 10000}], max_chars=100)
    assert long["truncated"]
    assert len(str(long)) < 1000


def test_tool_schema_names_are_not_secret_values():
    schema = {"type": "object", "properties": {
        "password": {"type": "string", "description": "Account password"},
        "headers": {"type": "object", "properties": {"authorization": {"type": "string"}}},
    }}
    result = build_request_snapshot(messages=[], tools=[
        {"type": "function", "function": {"name": "login", "parameters": schema}},
        {"name": "login", "input_schema": schema},
    ], options={"password": "SECRET", "headers": {"authorization": "SECRET"}}, provider_id="p", model_id="m")
    assert result["payload"]["tools"][0]["function"]["parameters"] == schema
    assert result["payload"]["tools"][1]["input_schema"] == schema
    assert "SECRET" not in str(result)



CSV = {"mime_type": "text/csv", "data": "name,price\ncoffee,3"}


def _with_csv(*content):
    call = {"id": "c1", "type": "function", "function": {"name": "save", "arguments": {"file": CSV}}}
    messages = [ChatMessage(role="user", content=list(content)),
                ChatMessage(role="assistant", content="", tool_calls=[call])]
    tools = [{"type": "function", "function": {"name": "save", "parameters": {
        "type": "object", "properties": {"file": {"type": "object", "default": CSV}}}}}]
    return build_request_snapshot(messages=messages, tools=tools, options={"extra_body": {"file": CSV}},
                                  provider_id="p", model_id="m")


def test_image_bytes_do_not_crowd_out_tools_and_options():
    # The runner's own image block carries raw base64 beside its MIME type, not
    # a data: URL; a screenshot of about 800 KB used to fill the whole budget.
    image = {"type": "image", "mimeType": "image/png", "data": "iVBORw0KGgo" + "A" * 1_200_000}
    native = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "/9j/" + "B" * 50}}
    gemini = {"inline_data": {"mime_type": "image/webp", "data": "UklGR" + "C" * 50}}
    result = _with_csv({"type": "text", "text": "what is this"}, image, native, gemini)
    content = result["payload"]["messages"][0]["content"]
    assert content[1] == {"type": "image", "mimeType": "image/png", "data": "[inline binary omitted]"}
    assert content[2]["source"] == {"type": "base64", "media_type": "image/jpeg", "data": "[inline binary omitted]"}
    assert content[3] == {"inline_data": {"mime_type": "image/webp", "data": "[inline binary omitted]"}}
    # Text that merely sits beside a MIME type is input, wherever it appears.
    assert result["payload"]["messages"][1]["tool_calls"][0]["function"]["arguments"] == {"file": CSV}
    assert result["payload"]["tools"][0]["function"]["parameters"]["properties"]["file"]["default"] == CSV
    assert result["payload"]["options"] == {"extra_body": {"file": CSV}}
    assert result["redacted"] and not result["truncated"]


def test_text_beside_a_mime_type_is_ordinary_input():
    result = _with_csv({"type": "text", "text": "save this"})
    assert "[inline binary omitted]" not in str(result)
    assert not result["redacted"] and not result["truncated"]
    # Structured tool arguments are the model's own output, not a media block.
    link = {"type": "image", "data": "https://example.test/a.png"}
    call = {"id": "c2", "type": "function", "function": {"name": "fetch", "arguments": {"image": link}}}
    rewritten = snapshot([ChatMessage(role="assistant", content="", tool_calls=[call])])
    assert rewritten["payload"]["messages"][0]["tool_calls"][0]["function"]["arguments"] == {"image": link}
