"""Tests for tool parameter JSON schema generation."""

from __future__ import annotations


from flocks.tool.registry import ToolRegistry


def test_question_schema_questions_items_is_object() -> None:
    ToolRegistry.init()
    schema = ToolRegistry.get_schema("question")
    assert schema is not None

    json_schema = schema.to_json_schema()
    questions = json_schema["properties"]["questions"]
    assert questions["type"] == "array"
    assert questions["items"]["type"] == "object"
    assert "question" in questions["items"]["properties"]


def test_run_workflow_schema_workflow_anyof_object_or_string() -> None:
    ToolRegistry.init()
    schema = ToolRegistry.get_schema("run_workflow")
    assert schema is not None

    json_schema = schema.to_json_schema()
    workflow = json_schema["properties"]["workflow"]
    assert "anyOf" in workflow

    any_of = workflow["anyOf"]
    types = {entry.get("type") for entry in any_of}
    assert "object" in types
    assert "string" in types



def _free_form_objects_without_key_rule(node, path, hits) -> None:
    """Collect object nodes that declare no properties and say nothing about extra keys."""
    if not isinstance(node, dict):
        return
    node_type = node.get("type")
    is_object = node_type == "object" or (isinstance(node_type, list) and "object" in node_type)
    if (
        is_object
        and not node.get("properties")
        and "additionalProperties" not in node
        and "patternProperties" not in node
        and "unevaluatedProperties" not in node
    ):
        hits.append(path)
    for name, sub in (node.get("properties") or {}).items():
        _free_form_objects_without_key_rule(sub, f"{path}.{name}", hits)
    for key in ("anyOf", "oneOf", "allOf"):
        for index, sub in enumerate(node.get(key) or []):
            _free_form_objects_without_key_rule(sub, f"{path}.{key}[{index}]", hits)
    for key in ("items", "additionalProperties"):
        if isinstance(node.get(key), dict):
            _free_form_objects_without_key_rule(node[key], f"{path}.{key}", hits)


def test_free_form_object_params_allow_any_keys() -> None:
    """Grammar-constrained decoders read a missing additionalProperties as false and
    could only emit {} for these maps (device_manage update looped on fields={})."""
    ToolRegistry.init()

    fields = ToolRegistry.get_schema("device_manage").to_json_schema()["properties"]["fields"]
    assert fields["type"] == "object"
    assert fields["additionalProperties"] is True

    values = ToolRegistry.get_schema("scene_config").to_json_schema()["properties"]["values"]
    assert values["additionalProperties"] is True

    workflow = ToolRegistry.get_schema("run_workflow").to_json_schema()["properties"]["workflow"]
    object_branch = next(entry for entry in workflow["anyOf"] if entry.get("type") == "object")
    assert object_branch["additionalProperties"] is True

    config = ToolRegistry.get_schema("flocks_mcp").to_json_schema()["properties"]["config"]
    assert config["additionalProperties"] is False
    assert config["properties"]["auth"]["additionalProperties"] is True
    assert config["properties"]["headers"]["additionalProperties"] == {"type": "string"}
    assert "additionalProperties" not in config["properties"]["command"]


def test_no_registered_tool_leaves_free_form_object_closed() -> None:
    ToolRegistry.init()
    hits: list[str] = []
    for info in ToolRegistry.list_tools():
        schema = ToolRegistry.get_schema(info.name)
        if schema is None:
            continue
        for name, prop in schema.to_json_schema()["properties"].items():
            _free_form_objects_without_key_rule(prop, f"{info.name}.{name}", hits)
    assert hits == []


def test_object_key_rule_is_added_without_touching_declared_schemas() -> None:
    import copy

    from flocks.tool.registry import ParameterType, ToolInfo, ToolParameter

    declared = {
        "type": "object",
        "properties": {
            "filters": {"type": "object", "description": "free-form"},
            "rows": {"type": "array", "items": {"type": ["object", "null"]}},
            "named": {"type": "object", "properties": {"id": {"type": "string"}}},
            "closed": {"type": "object", "additionalProperties": False},
            "pattern": {"type": "object", "patternProperties": {"^x-": {"type": "string"}}},
            "unevaluated": {"type": "object", "unevaluatedProperties": False},
        },
        "required": ["filters"],
    }
    either = {"anyOf": [{"type": "object"}, {"type": "string"}], "default": {"type": "object"}}
    snapshot = copy.deepcopy((declared, either))
    info = ToolInfo(
        name="schema_probe",
        description="probe",
        parameters=[
            ToolParameter(name="query", type=ParameterType.OBJECT, json_schema=declared),
            ToolParameter(name="either", type=ParameterType.OBJECT, json_schema=either),
            ToolParameter(name="plain", type=ParameterType.OBJECT, required=False),
            ToolParameter(name="names", type=ParameterType.ARRAY, required=False),
        ],
    )

    props = info.get_schema().to_json_schema()["properties"]

    query = props["query"]
    assert "additionalProperties" not in query
    assert query["properties"]["filters"]["additionalProperties"] is True
    assert query["properties"]["rows"]["items"]["additionalProperties"] is True
    assert "additionalProperties" not in query["properties"]["named"]
    assert query["properties"]["closed"]["additionalProperties"] is False
    assert "additionalProperties" not in query["properties"]["pattern"]
    assert "additionalProperties" not in query["properties"]["unevaluated"]
    assert props["either"]["anyOf"][0]["additionalProperties"] is True
    assert props["either"]["default"] == {"type": "object"}
    assert props["plain"] == {"type": "object", "description": "", "properties": {}, "additionalProperties": True}
    assert props["names"] == {"type": "array", "description": "", "items": {"type": "string"}}
    assert (declared, either) == snapshot
