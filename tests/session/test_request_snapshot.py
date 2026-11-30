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
