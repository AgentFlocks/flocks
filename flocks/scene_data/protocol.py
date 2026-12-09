"""
The scene data service's calls: what each takes, the one form every backend
runs (``Store.call(method, request)``), and what each returns.

A scene keeps its data as records (JSON objects) in collections.  Every record
has an ``id`` and the service's own ``_created_at`` / ``_updated_at``
(milliseconds since the epoch).  A call names the scene and, but for
``collections`` and ``batch``, a collection.  The calls, their parameters and
their limits are the same for code in the server, a workflow node, a script
over HTTP and every backend: requests are checked and put in canonical form
here, before any backend sees them.
"""

from __future__ import annotations

import json
import math
import os
import re
import string
import threading
import time
from collections.abc import Mapping
from typing import Any, Callable, Optional, Protocol

SCENE_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
COLLECTION_RE = re.compile(r"^[a-z0-9]+(?:[_-][a-z0-9]+)*$")
MAX_SCENE = 64
MAX_COLLECTION = 64
MAX_ID = 128
MAX_RECORD_BYTES = 1 << 20
MAX_REQUEST_BYTES = 16 << 20
MAX_RESPONSE_BYTES = 64 << 20  # what one find or batch may return
MAX_RECORDS = 1000  # records one insert writes
MAX_LIMIT = 1000  # records one find returns
DEFAULT_LIMIT = 100
MAX_OFFSET = 1_000_000
MAX_SORT_KEYS = 4
MAX_FIELDS = 64
MAX_PATH = 8
MAX_SEGMENT = 64
MAX_CONDITIONS = 50
MAX_NESTING = 4
MAX_IN = 1000  # values in all of one where's in / nin lists
MAX_OPS = 100
MAX_GROUPS = 1000
MAX_JSON_DEPTH = 64
INT_MIN = -(1 << 63)
INT_MAX = (1 << 63) - 1
SYSTEM_FIELDS = ("id", "_created_at", "_updated_at")
OPERATORS = ("eq", "ne", "gt", "gte", "lt", "lte", "in", "nin", "contains", "icontains", "starts_with", "has", "exists")


class SceneDataError(Exception):
    """A scene data call failed; ``code`` says how (``str(err)`` starts with it)."""

    code = "internal"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


class InvalidArgument(SceneDataError):
    """The call is malformed: an unknown method or parameter, an invalid id, field, filter or value."""

    code = "invalid_argument"


class Conflict(SceneDataError):
    """``insert`` named an id the collection already has."""

    code = "conflict"


class TooLarge(SceneDataError):
    """A record, or the whole call, is over the service's size limits."""

    code = "too_large"


class Unavailable(SceneDataError):
    """The service cannot answer now (not running, read-only, timed out); a write may or may not have happened."""

    code = "unavailable"


class Unauthenticated(SceneDataError):
    """A call over HTTP without the service's current token."""

    code = "unauthenticated"


class Forbidden(SceneDataError):
    """A call over HTTP not made straight to 127.0.0.1 by a program on this machine."""

    code = "forbidden"


class InternalError(SceneDataError):
    """The service failed for a reason of its own."""

    code = "internal"


_ERRORS = {cls.code: cls for cls in (InvalidArgument, Conflict, TooLarge, Unavailable, Unauthenticated, Forbidden,
                                      InternalError)}


def error_from(code: Any, message: Any) -> SceneDataError:
    """The error a ``{"code", "message"}`` pair names; an unknown code is ``internal``."""
    cls = _ERRORS.get(code, InternalError) if isinstance(code, str) else InternalError
    return cls(str(message) if message else "the scene data service failed")


class Store(Protocol):
    """A backend: runs one canonical request, all of it or none of it."""

    def call(self, method: str, request: dict) -> dict: ...


# -- values ---------------------------------------------------------------

_SURROGATE = re.compile("[\ud800-\udfff]")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_SEGMENT_BAD = re.compile(r"[.\x00-\x1f\x7f\"'\\\[\]$*]")
_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


def ascii_lower(text: str) -> str:
    """*text* with A-Z folded to a-z and nothing else (what ``icontains`` compares)."""
    return text.translate(_ASCII_LOWER)


def _text(text: str, where: str) -> str:
    if "\x00" in text:
        raise InvalidArgument(f"{where}: text may not contain the NUL character (U+0000)")
    if _SURROGATE.search(text):
        raise InvalidArgument(f"{where}: text holds an unpaired surrogate (U+D800 to U+DFFF)")
    return text


def json_value(value: Any, where: str, depth: int = 0) -> Any:
    """*value* as the service stores it; ``InvalidArgument`` when it is not a JSON value it keeps."""
    if value is None or value is True or value is False:
        return value
    if isinstance(value, str):
        return _text(str(value), where)
    if isinstance(value, bool):
        return bool(value)
    if isinstance(value, int):
        number = int(value)
        if not INT_MIN <= number <= INT_MAX:
            raise InvalidArgument(f"{where}: integer {number} is outside the 64-bit range; store it as a string")
        return number
    if isinstance(value, float):
        if not math.isfinite(value):
            raise InvalidArgument(f"{where}: {value} is not a JSON number")
        return float(value) + 0.0  # -0.0 becomes 0.0: PostgreSQL keeps no negative zero
    if depth >= MAX_JSON_DEPTH:
        raise InvalidArgument(f"{where}: nested deeper than {MAX_JSON_DEPTH} levels")
    if isinstance(value, Mapping):
        out = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise InvalidArgument(f"{where}: object keys are strings, not {type(key).__name__}")
            out[_text(key, where)] = json_value(item, where, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [json_value(item, where, depth + 1) for item in value]
    raise InvalidArgument(f"{where}: a {type(value).__name__} is not a JSON value")


def encode(value: Any) -> str:
    """The canonical JSON text of *value*: compact, keys sorted, UTF-8 as is."""
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def now_ms() -> int:
    return time.time_ns() // 1_000_000


_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_id_lock = threading.Lock()
_id_last = [0, 0]


def new_id() -> str:
    """A new record id: 26 characters, ordered by creation within this process (ULID layout)."""
    with _id_lock:
        ms = now_ms()
        if ms <= _id_last[0]:
            ms, random_part = _id_last[0], _id_last[1] + 1
            if random_part >> 80:
                ms, random_part = ms + 1, int.from_bytes(os.urandom(10), "big") >> 1
        else:
            # The top bit stays clear: room to count up within one millisecond.
            random_part = int.from_bytes(os.urandom(10), "big") >> 1
        _id_last[0], _id_last[1] = ms, random_part
    value = ((ms & ((1 << 48) - 1)) << 80) | random_part
    return "".join(_CROCKFORD[(value >> shift) & 31] for shift in range(125, -5, -5))


# -- names ----------------------------------------------------------------


def check_scene(scene: Any) -> str:
    if not isinstance(scene, str) or len(scene) > MAX_SCENE or not SCENE_RE.fullmatch(scene):
        raise InvalidArgument(
            f"scene {scene!r} is not a scene id (lowercase letters, digits and '-', at most {MAX_SCENE})"
        )
    return scene


def check_collection(collection: Any) -> str:
    if not isinstance(collection, str) or len(collection) > MAX_COLLECTION or not COLLECTION_RE.fullmatch(collection):
        raise InvalidArgument(
            f"collection {collection!r} is not a collection name "
            f"(lowercase letters, digits, '_' and '-', at most {MAX_COLLECTION})"
        )
    return collection


def check_id(value: Any, where: str = "id") -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_ID or _CONTROL.search(value):
        raise InvalidArgument(f"{where}: a record id is a string of 1 to {MAX_ID} characters without control characters")
    return _text(value, where)


def parse_path(text: Any, where: str) -> list[str]:
    """The names a field path such as ``"status"`` or ``"meta.owner"`` walks through."""
    if not isinstance(text, str) or not text:
        raise InvalidArgument(f"{where}: a field is named by a non-empty string such as 'status' or 'meta.owner'")
    segments = text.split(".")
    if len(segments) > MAX_PATH or any(
        not segment or len(segment) > MAX_SEGMENT or _SEGMENT_BAD.search(segment) or _SURROGATE.search(segment)
        for segment in segments
    ):
        raise InvalidArgument(
            f"{where}: {text!r} is not a field path (at most {MAX_PATH} names of 1 to {MAX_SEGMENT} characters "
            "joined by '.', without quotes, backslashes, brackets, '$' or '*')"
        )
    if segments[0].startswith("_") and segments[0] not in SYSTEM_FIELDS:
        raise InvalidArgument(f"{where}: {text!r}: fields starting with '_' are the service's own (_created_at, _updated_at)")
    return segments


def _field(name: Any, where: str) -> str:
    """A top-level field a call may change."""
    segments = parse_path(name, where)
    if len(segments) != 1:
        raise InvalidArgument(f"{where}: {name!r}: only top-level fields change; set the whole object instead")
    if name in SYSTEM_FIELDS:
        raise InvalidArgument(f"{where}: {name!r} is kept by the service")
    return name


def _int(value: Any, where: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise InvalidArgument(f"{where} is an integer from {low} to {high}")
    return int(value)


# -- filters, order, fields -----------------------------------------------


def _scalar(value: Any, where: str) -> Any:
    if value is not None and not isinstance(value, (bool, int, float, str)):
        raise InvalidArgument(f"{where}: compare with a string, a number, true, false or null, not a {type(value).__name__}")
    return json_value(value, where)


def _condition(path: list[str], key: str, op: Any, operand: Any, budget: list[int], what: str) -> dict:
    budget[0] += 1
    if budget[0] > MAX_CONDITIONS:
        raise InvalidArgument(f"{what}: more than {MAX_CONDITIONS} conditions")
    where = f"{what}.{key}"
    if op in ("eq", "ne", "has"):
        value: Any = _scalar(operand, where)
    elif op in ("gt", "gte", "lt", "lte"):
        if isinstance(operand, bool) or not isinstance(operand, (int, float, str)):
            raise InvalidArgument(f"{where}: {op!r} compares with a number or a string")
        value = json_value(operand, where)
    elif op in ("in", "nin"):
        if not isinstance(operand, (list, tuple)):
            raise InvalidArgument(f"{where}: {op!r} takes a list of strings, numbers, true, false or null")
        budget[1] += len(operand)
        if budget[1] > MAX_IN:
            raise InvalidArgument(f"{what}: more than {MAX_IN} values in 'in' and 'nin' lists")
        value = [_scalar(item, where) for item in operand]
    elif op in ("contains", "icontains", "starts_with"):
        if not isinstance(operand, str):
            raise InvalidArgument(f"{where}: {op!r} takes a string")
        value = _text(operand, where)
        if op == "icontains":
            value = ascii_lower(value)
    elif op == "exists":
        if not isinstance(operand, bool):
            raise InvalidArgument(f"{where}: 'exists' takes true or false")
        value = operand
    else:
        raise InvalidArgument(f"{where}: unknown operator {op!r} ({', '.join(OPERATORS)})")
    return {"path": path, "op": op, "value": value}


def _where_node(where: Mapping, depth: int, budget: list[int], what: str) -> Optional[dict]:
    if depth > MAX_NESTING:
        raise InvalidArgument(f"{what}: '$or' nested deeper than {MAX_NESTING} levels")
    parts: list[dict] = []
    for key, value in where.items():
        if key == "$or":
            if not isinstance(value, (list, tuple)) or not value:
                raise InvalidArgument(f"{what}: '$or' takes a non-empty list of conditions")
            branches, always = [], False
            for item in value:
                if not isinstance(item, Mapping):
                    raise InvalidArgument(f"{what}: each '$or' entry is an object of conditions")
                node = _where_node(item, depth + 1, budget, what)
                if node is None:
                    always = True
                else:
                    branches.append(node)
            if not always:
                parts.append(branches[0] if len(branches) == 1 else {"or": branches})
            continue
        path = parse_path(key, what)
        if isinstance(value, Mapping):
            if not value:
                raise InvalidArgument(f"{what}.{key}: give an operator such as {{'gte': 60}}")
            parts.extend(_condition(path, key, op, operand, budget, what) for op, operand in value.items())
        else:
            parts.append(_condition(path, key, "eq", value, budget, what))
    if not parts:
        return None
    return parts[0] if len(parts) == 1 else {"and": parts}


def normalize_where(where: Any, what: str = "where") -> Optional[dict]:
    """The canonical filter tree (``and`` / ``or`` / conditions), or None for every record."""
    if where is None:
        return None
    if not isinstance(where, Mapping):
        raise InvalidArgument(f"{what} is an object of conditions such as {{'status': 'open'}}")
    return _where_node(where, 1, [0, 0], what)


def normalize_order(order_by: Any) -> list[dict]:
    if order_by is None:
        return []
    keys = [order_by] if isinstance(order_by, str) else order_by
    if not isinstance(keys, (list, tuple)) or len(keys) > MAX_SORT_KEYS:
        raise InvalidArgument(f"order_by is a field, or a list of at most {MAX_SORT_KEYS}; '-' before one sorts it descending")
    out = []
    for key in keys:
        if not isinstance(key, str):
            raise InvalidArgument("order_by names fields as strings, such as '-score'")
        desc = key.startswith("-")
        out.append({"path": parse_path(key[1:] if desc else key, "order_by"), "desc": desc})
    return out


def normalize_fields(fields: Any) -> Optional[list[str]]:
    if fields is None:
        return None
    names = [fields] if isinstance(fields, str) else fields
    if not isinstance(names, (list, tuple)) or len(names) > MAX_FIELDS:
        raise InvalidArgument(f"fields is a list of at most {MAX_FIELDS} top-level fields")
    out: list[str] = []
    for name in names:
        if len(parse_path(name, "fields")) != 1:
            raise InvalidArgument(f"fields: {name!r}: list top-level fields")
        if name not in out:
            out.append(name)
    if "id" not in out:
        out.append("id")
    return out


# -- records and changes ----------------------------------------------------


def _record(record: Any, now: int, where: str) -> tuple[dict, int]:
    if not isinstance(record, Mapping):
        raise InvalidArgument(f"{where} is a record: an object of fields")
    data: dict[str, Any] = {}
    record_id = None
    for key, value in record.items():
        if not isinstance(key, str):
            raise InvalidArgument(f"{where}: field names are strings")
        if key == "id":
            record_id = value
            continue
        if key.startswith("_"):
            raise InvalidArgument(f"{where}: {key!r}: fields starting with '_' are the service's own")
        data[_text(key, where)] = json_value(value, f"{where}.{key}")
    record_id = new_id() if record_id is None else check_id(record_id, f"{where}.id")
    data.update({"id": record_id, "_created_at": now, "_updated_at": now})
    size = len(encode(data).encode("utf-8"))
    if size > MAX_RECORD_BYTES:
        raise TooLarge(f"{where}: {size} bytes, over the {MAX_RECORD_BYTES} byte limit of one record")
    return {"id": record_id, "data": data}, size


def _changes(params: Mapping, method: str) -> dict:
    changes: dict[str, Any] = {"set": {}, "unset": [], "inc": {}}
    set_, unset, inc = params.get("set"), params.get("unset"), params.get("inc")
    if set_ is not None:
        if not isinstance(set_, Mapping):
            raise InvalidArgument(f"{method}: set is an object of fields and their new values")
        for name, value in set_.items():
            changes["set"][_field(name, f"{method}: set")] = json_value(value, f"{method}: set.{name}")
    if unset is not None:
        names = [unset] if isinstance(unset, str) else unset
        if not isinstance(names, (list, tuple)):
            raise InvalidArgument(f"{method}: unset is a list of fields")
        for name in names:
            if _field(name, f"{method}: unset") not in changes["unset"]:
                changes["unset"].append(name)
    if inc is not None:
        if not isinstance(inc, Mapping):
            raise InvalidArgument(f"{method}: inc is an object of fields and integers to add")
        for name, value in inc.items():
            changes["inc"][_field(name, f"{method}: inc")] = _int(value, f"{method}: inc.{name}", INT_MIN, INT_MAX)
    names = [*changes["set"], *changes["unset"], *changes["inc"]]
    if not names:
        raise InvalidArgument(f"{method}: nothing to change; give set, unset or inc")
    if len(set(names)) != len(names):
        raise InvalidArgument(f"{method}: a field appears in more than one of set, unset and inc")
    if changes["set"] and len(encode(changes["set"]).encode("utf-8")) > MAX_RECORD_BYTES:
        raise TooLarge(f"{method}: set is over the {MAX_RECORD_BYTES} byte limit of one record")
    return changes


# -- methods --------------------------------------------------------------


def _take(params: Any, method: str, allowed: tuple[str, ...], required: tuple[str, ...]) -> Mapping:
    if not isinstance(params, Mapping):
        raise InvalidArgument(f"{method}: params is an object")
    for key in params:
        if key not in allowed:
            raise InvalidArgument(f"{method}: unknown parameter {key!r} (takes {', '.join(allowed)})")
    for key in required:
        if params.get(key) is None:
            raise InvalidArgument(f"{method}: {key!r} is required")
    return params


def _target(p: Mapping) -> dict:
    return {"scene": check_scene(p["scene"]), "collection": check_collection(p["collection"])}


def _prepare_insert(p: Mapping, now: int) -> tuple[dict, Any]:
    records = p["records"]
    single = isinstance(records, Mapping)
    items = [records] if single else records
    if not isinstance(items, (list, tuple)) or not items:
        raise InvalidArgument("insert: records is a record (an object) or a non-empty list of records")
    if len(items) > MAX_RECORDS:
        raise TooLarge(f"insert: at most {MAX_RECORDS} records at a time")
    out, seen, total = [], set(), 0
    for index, item in enumerate(items):
        entry, size = _record(item, now, "record" if single else f"records[{index}]")
        if entry["id"] in seen:
            raise InvalidArgument(f"insert: id {entry['id']!r} appears twice")
        seen.add(entry["id"])
        total += size
        out.append(entry)
    if total > MAX_REQUEST_BYTES:
        raise TooLarge(f"insert: {total} bytes, over the {MAX_REQUEST_BYTES} byte limit of one call")
    return {**_target(p), "records": out, "now": now}, single


def _present_insert(result: dict, request: dict, single: Any) -> Any:
    ids = [entry["id"] for entry in request["records"]]
    return ids[0] if single else ids


def _prepare_get(p: Mapping, now: int) -> tuple[dict, Any]:
    return {**_target(p), "id": check_id(p["id"])}, None


def _prepare_find(p: Mapping, now: int) -> tuple[dict, Any]:
    limit = p.get("limit")
    offset = p.get("offset")
    return {
        **_target(p),
        "where": normalize_where(p.get("where")),
        "order": normalize_order(p.get("order_by")),
        "limit": DEFAULT_LIMIT if limit is None else _int(limit, "limit", 1, MAX_LIMIT),
        "offset": 0 if offset is None else _int(offset, "offset", 0, MAX_OFFSET),
        "fields": normalize_fields(p.get("fields")),
    }, None


def _prepare_count(p: Mapping, now: int) -> tuple[dict, Any]:
    group_by = p.get("group_by")
    return {
        **_target(p),
        "where": normalize_where(p.get("where")),
        "group_by": None if group_by is None else parse_path(group_by, "group_by"),
    }, None


def _group_order(group: dict) -> tuple:
    value = group["value"]
    if value is None:
        rank, key = 5, 0
    elif value is False or value is True:
        rank, key = (3 if value else 2), 0
    elif isinstance(value, (int, float)):
        rank, key = 0, value
    elif isinstance(value, str):
        rank, key = 1, value  # code point order is UTF-8 byte order
    else:
        rank, key = 4, encode(value)
    return -group["count"], rank, key


def _present_count(result: dict, request: dict, context: Any) -> Any:
    if request["group_by"] is None:
        return result["count"]
    # Stores order groups the same way up to how they write a list or object;
    # sorting here again makes even those come out alike.
    groups = sorted(result["groups"], key=_group_order)
    return {"groups": groups, "truncated": bool(result["truncated"])}


def _prepare_update(p: Mapping, now: int) -> tuple[dict, Any]:
    return {**_target(p), "id": check_id(p["id"]), **_changes(p, "update"),
            "where": normalize_where(p.get("where")), "now": now}, None


def _prepare_update_many(p: Mapping, now: int) -> tuple[dict, Any]:
    return {**_target(p), "where": normalize_where(p["where"]), **_changes(p, "update_many"), "now": now}, None


def _prepare_upsert(p: Mapping, now: int) -> tuple[dict, Any]:
    record = p["record"]
    if not isinstance(record, Mapping) or record.get("id") is None:
        raise InvalidArgument("upsert: record is an object with an 'id'")
    entry, _ = _record(record, now, "record")
    return {**_target(p), "record": entry, "now": now}, None


def _prepare_delete(p: Mapping, now: int) -> tuple[dict, Any]:
    return {**_target(p), "id": check_id(p["id"])}, None


def _prepare_delete_many(p: Mapping, now: int) -> tuple[dict, Any]:
    return {**_target(p), "where": normalize_where(p["where"])}, None


def _prepare_collections(p: Mapping, now: int) -> tuple[dict, Any]:
    return {"scene": check_scene(p["scene"])}, None


def _prepare_batch(p: Mapping, now: int) -> tuple[dict, Any]:
    scene = check_scene(p["scene"])
    ops = p["ops"]
    if not isinstance(ops, (list, tuple)) or not ops or len(ops) > MAX_OPS:
        raise InvalidArgument(f"batch: ops is a list of 1 to {MAX_OPS} calls")
    canonical, contexts = [], []
    for index, op in enumerate(ops):
        if not isinstance(op, Mapping) or not isinstance(op.get("method"), str):
            raise InvalidArgument(f"batch: ops[{index}] is an object with a 'method'")
        spec = METHODS.get(op["method"])
        if spec is None or not spec.in_batch:
            raise InvalidArgument(
                f"batch: ops[{index}]: {op['method']!r} cannot run in a batch "
                f"({', '.join(name for name, s in METHODS.items() if s.in_batch)})"
            )
        if "scene" in op:
            raise InvalidArgument(f"batch: ops[{index}]: the batch names the scene; its calls do not")
        params = {key: value for key, value in op.items() if key != "method"}
        try:
            request, context = spec.prepare({**params, "scene": scene}, now)
        except SceneDataError as exc:
            raise type(exc)(f"batch: ops[{index}]: {exc.message}") from None
        canonical.append({"method": spec.name, "request": request})
        contexts.append((spec, context))
    limit = p.get("answer_limit")
    if limit is None:
        limit = MAX_RESPONSE_BYTES
    elif isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_RESPONSE_BYTES:
        raise InvalidArgument(f"batch: answer_limit is an integer from 1 to {MAX_RESPONSE_BYTES}")
    # The store checks the answer before it commits: what it returns, plus the ids the inserts answer
    # with, which are known now.
    ids = [entry["id"] for op in canonical if op["method"] == "insert" for entry in op["request"]["records"]]
    room = limit - len(encode(ids).encode("utf-8"))
    if room < 0:
        raise TooLarge(f"batch: the ids its inserts answer with are over the {limit} byte limit of its answer")
    return {"scene": scene, "ops": canonical, "now": now, "answer_limit": room}, contexts


#: What a store says when a batch's answer would be over its limit (it then changes nothing).
BATCH_ANSWER_TOO_LARGE = (
    "batch: the answer is over its byte limit, so nothing in the batch was done; "
    "ask for fewer records (limit, fields) or split the batch"
)


def _present_batch(result: dict, request: dict, contexts: Any) -> Any:
    return [
        spec.present(item, op["request"], context)
        for item, op, (spec, context) in zip(result["results"], request["ops"], contexts)
    ]


def _key(name: str) -> Callable[[dict, dict, Any], Any]:
    return lambda result, request, context: result[name]


class Method:
    """One call of the service: its parameters, its canonical request and what it returns."""

    def __init__(
        self,
        name: str,
        params: tuple[str, ...],
        required: tuple[str, ...],
        prepare: Callable[[Mapping, int], tuple[dict, Any]],
        present: Callable[[dict, dict, Any], Any],
        *,
        read: bool = False,
        in_batch: bool = True,
    ) -> None:
        self.name = name
        self.params = params
        self.required = required
        self._prepare = prepare
        self.present = present
        self.read = read
        self.in_batch = in_batch

    def prepare(self, params: Any, now: int) -> tuple[dict, Any]:
        return self._prepare(_take(params, self.name, self.params, self.required), now)


_SC = ("scene", "collection")
METHODS: dict[str, Method] = {
    method.name: method
    for method in (
        Method("insert", (*_SC, "records"), (*_SC, "records"), _prepare_insert, _present_insert),
        Method("get", (*_SC, "id"), (*_SC, "id"), _prepare_get, _key("record"), read=True),
        Method("find", (*_SC, "where", "order_by", "limit", "offset", "fields"), _SC, _prepare_find,
               _key("items"), read=True),
        Method("count", (*_SC, "where", "group_by"), _SC, _prepare_count, _present_count, read=True),
        Method("update", (*_SC, "id", "set", "unset", "inc", "where"), (*_SC, "id"), _prepare_update,
               _key("record")),
        Method("update_many", (*_SC, "where", "set", "unset", "inc"), (*_SC, "where"), _prepare_update_many,
               _key("updated")),
        Method("upsert", (*_SC, "record"), (*_SC, "record"), _prepare_upsert, _key("record")),
        Method("delete", (*_SC, "id"), (*_SC, "id"), _prepare_delete, _key("deleted")),
        Method("delete_many", (*_SC, "where"), (*_SC, "where"), _prepare_delete_many, _key("deleted")),
        Method("batch", ("scene", "ops", "answer_limit"), ("scene", "ops"), _prepare_batch, _present_batch,
               in_batch=False),
        Method("collections", ("scene",), ("scene",), _prepare_collections, _key("collections"), read=True,
               in_batch=False),
    )
}
#: Methods that change nothing.
READ_METHODS = frozenset(name for name, method in METHODS.items() if method.read)


def dispatch(store: Store, method: Any, params: Any, *, now: Optional[int] = None) -> Any:
    """Run one call of the service on *store*: check it, run it, and return what the call returns."""
    spec = METHODS.get(method) if isinstance(method, str) else None
    if spec is None:
        raise InvalidArgument(f"unknown method {method!r} ({', '.join(METHODS)})")
    request, context = spec.prepare(params, now_ms() if now is None else now)
    if not spec.read and len(encode(request).encode("utf-8")) > MAX_REQUEST_BYTES:
        raise TooLarge(f"{spec.name}: over the {MAX_REQUEST_BYTES} byte limit of one call")
    result = spec.present(store.call(spec.name, request), request, context)
    # Only these answer with many records; a store may refuse sooner (PostgreSQL's core past 128 MiB).
    if spec.name in ("find", "batch") and len(encode(result).encode("utf-8")) > MAX_RESPONSE_BYTES:
        raise TooLarge(
            f"{spec.name}: the answer is over the {MAX_RESPONSE_BYTES} byte limit; "
            "ask for fewer records (limit) or fewer fields (fields)"
        )
    return result


def drop_scene(store: Store, scene: str) -> int:
    """Delete every record *scene* keeps (uninstalling it with its data); how many there were."""
    return int(store.call("drop_scene", {"scene": check_scene(scene)})["deleted"])


__all__ = [
    "Conflict",
    "DEFAULT_LIMIT",
    "INT_MAX",
    "INT_MIN",
    "InternalError",
    "InvalidArgument",
    "MAX_GROUPS",
    "MAX_LIMIT",
    "MAX_RECORDS",
    "MAX_RECORD_BYTES",
    "MAX_REQUEST_BYTES",
    "MAX_RESPONSE_BYTES",
    "BATCH_ANSWER_TOO_LARGE",
    "METHODS",
    "Method",
    "READ_METHODS",
    "SceneDataError",
    "Store",
    "TooLarge",
    "Unauthenticated",
    "Unavailable",
    "ascii_lower",
    "check_collection",
    "check_id",
    "check_scene",
    "dispatch",
    "drop_scene",
    "encode",
    "error_from",
    "json_value",
    "new_id",
    "normalize_where",
    "now_ms",
    "parse_path",
]
