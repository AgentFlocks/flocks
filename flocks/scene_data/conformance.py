"""
What every scene data store answers alike: the cases each store's tests run.

flocks' tests run them on the SQLite store; the enterprise edition's run the
same cases on PostgreSQL, through its core.  Each case takes a
:class:`~flocks.scene_data.client.SceneData` on a scene of its own and raises
``AssertionError`` when the store answers otherwise.
"""

from __future__ import annotations

import math
from typing import Any, Callable

from .protocol import INT_MAX, INT_MIN, MAX_GROUPS, Conflict, InvalidArgument, SceneDataError, TooLarge


def _expect(actual: Any, expected: Any, what: str) -> None:
    if actual != expected:
        raise AssertionError(f"{what}: expected {expected!r}, got {actual!r}")


def _raises(kind: type, call: Callable[[], Any], what: str, text: str = "") -> SceneDataError:
    try:
        call()
    except SceneDataError as exc:
        if not isinstance(exc, kind) or text not in str(exc):
            raise AssertionError(f"{what}: expected {kind.__name__} with {text!r}, got {exc!r}") from None
        return exc
    raise AssertionError(f"{what}: expected {kind.__name__}, the call succeeded")


def _ids(rows: list[dict]) -> list[str]:
    return [row["id"] for row in rows]


def insert_and_get(db: Any) -> None:
    first = db.insert("items", {"name": "a", "n": 1})
    _expect((type(first), len(first)), (str, 26), "a new id")
    record = db.get("items", first)
    _expect((record["id"], record["name"], record["n"]), (first, "a", 1), "the record")
    _expect(type(record["_created_at"]) is int and record["_created_at"] == record["_updated_at"], True, "times")
    _expect(db.insert("items", [{"id": "k1", "v": [1, {"x": None}]}, {"id": "k2"}]), ["k1", "k2"], "given ids")
    _expect(db.get("items", "k1")["v"], [1, {"x": None}], "nested value")
    _expect(db.get("items", "missing"), None, "a missing id")
    _expect(db.get("other", "k1"), None, "another collection")


def insert_is_all_or_nothing(db: Any) -> None:
    db.insert("items", {"id": "k1"})
    _raises(Conflict, lambda: db.insert("items", [{"id": "k2"}, {"id": "k1"}]), "a taken id", "k1")
    _expect(db.get("items", "k2"), None, "nothing of a refused insert")
    _raises(TooLarge, lambda: db.insert("items", {"blob": "x" * (1 << 20)}), "a record over 1 MiB")
    _expect(db.count("items"), 1, "count")


def values_come_back_as_stored(db: Any) -> None:
    values = {
        "text": '多语言 😀 "quote" \\ back\nline', "big": 9007199254740993, "neg": -5, "max": INT_MAX, "min": INT_MIN,
        "tenth": 0.1, "small": 1e-07, "whole": 3.0, "yes": True, "no": False, "none": None,
        "nested": {"a": {"b": [1, "2", None, {"c": []}]}}, "empty": {}, "list": [], "zero": 0, "neg_float": -2.5,
    }
    record = db.get("v", db.insert("v", values))
    for key, value in values.items():
        _expect((record[key], type(record[key])), (value, type(value)), f"value {key}")


def floats_stay_floats(db: Any) -> None:
    floats = {
        "e16": 1e16, "e22": 1e22, "huge": -1.5e300, "max": 1.7976931348623157e308, "tiny": 5e-324,
        "small": 2.5e-10, "e15": 1e15, "whole": 123456789.0,
    }
    rid = db.insert("f", dict(floats, zero=-0.0))
    record = db.get("f", rid)
    for key, value in floats.items():
        _expect((record[key], type(record[key])), (value, float), f"float {key}")
    _expect((record["zero"], math.copysign(1.0, record["zero"])), (0.0, 1.0), "-0.0 comes back as 0.0")
    changed = db.update("f", rid, set={"later": 1e17})
    _expect((changed["later"], type(changed["later"])), (1e17, float), "a float set by update")
    _expect(type(db.get("f", rid)["e16"]), float, "floats an update leaves alone")
    db.update_many("f", {}, set={"many": 2e20})
    _expect(type(db.get("f", rid)["many"]), float, "a float set by update_many")
    _expect(type(db.upsert("f", {"id": "u", "v": 3e18})["v"]), float, "a float in an upsert")
    _expect(_ids(db.find("f", {"e16": 10**16})), [rid], "1e16 equals the integer 10**16")
    group = db.count("f", group_by="e22")["groups"][0]
    _expect((group["value"], type(group["value"])), (1e22, float), "a float as a group's value")


def big_floats_keep_their_value(db: Any) -> None:
    big = 1.0000000000000001e18  # exactly 1000000000000000128; Python writes it 1.0000000000000001e+18
    near = 1000000000000000100  # the integer that writing spells, not the float's value
    db.insert("n", [{"id": "f", "t": big, "l": [big]}, {"id": "i", "t": near, "l": [near]}])
    _expect(_ids(db.find("n", {"t": near})), ["i"], "a big integer is not the float near it")
    _expect(_ids(db.find("n", {"t": big})), ["f"], "a big float equals itself")
    _expect(_ids(db.find("n", {"t": {"gt": near}})), ["f"], "the float is above the integer")
    _expect(_ids(db.find("n", {"t": {"in": [near]}})), ["i"], "in")
    _expect(_ids(db.find("n", {"l": {"has": near}})), ["i"], "has")
    _expect(_ids(db.find("n", order_by="-t")), ["f", "i"], "ordered by value")
    _expect(db.delete_many("n", {"t": near}), 1, "deleting by the integer leaves the float")
    _expect((db.get("n", "f")["t"], type(db.get("n", "f")["t"])), (big, float), "the float as stored")


def record_size_counts_numbers_as_written(db: Any) -> None:
    rid = db.insert("z", {"v": [1e-300] * 4000})  # 28 KB as written; each has 300 digits in full
    _expect(db.update("z", rid, set={"done": True})["done"], True, "an update of a record of tiny floats")
    _expect(db.update_many("z", {}, set={"n": 1}), 1, "update_many of it")
    _expect(db.get("z", rid)["v"][:2], [1e-300, 1e-300], "the floats as stored")


def equality(db: Any) -> None:
    db.insert("r", [
        {"id": "a", "s": "x", "n": 1}, {"id": "b", "s": "X", "n": 1.0}, {"id": "c", "s": None, "n": "1"},
        {"id": "d", "n": True}, {"id": "e", "s": ["x"], "n": [1]}, {"id": "f", "s": {"x": 1}},
    ])
    _expect(_ids(db.find("r", {"s": "x"})), ["a"], "eq text is exact")
    _expect(_ids(db.find("r", {"n": 1})), ["a", "b"], "eq 1 matches 1 and 1.0, not '1' or true")
    _expect(_ids(db.find("r", {"n": "1"})), ["c"], "eq '1'")
    _expect(_ids(db.find("r", {"n": True})), ["d"], "eq true")
    _expect(_ids(db.find("r", {"s": None})), ["c", "d"], "eq null matches null and missing")
    _expect(_ids(db.find("r", {"s": {"ne": None}})), ["a", "b", "e", "f"], "ne null")
    _expect(_ids(db.find("r", {"s": {"ne": "x"}})), ["b", "c", "d", "e", "f"], "ne matches missing too")
    _expect(_ids(db.find("r", {"s": {"in": ["X", None]}})), ["b", "c", "d"], "in with null")
    _expect(_ids(db.find("r", {"n": {"in": [1, True]}})), ["a", "b", "d"], "in mixes types by value")
    _expect(_ids(db.find("r", {"n": {"nin": [1, "1"]}})), ["d", "e", "f"], "nin")
    _expect(_ids(db.find("r", {"n": {"in": []}})), [], "in nothing")
    _expect(_ids(db.find("r", {"n": {"nin": []}})), ["a", "b", "c", "d", "e", "f"], "nin nothing")


def comparisons_stay_within_a_type(db: Any) -> None:
    db.insert("r", [
        {"id": "a", "v": 5}, {"id": "b", "v": 10.5}, {"id": "c", "v": "9"}, {"id": "d", "v": "10"},
        {"id": "e", "v": True}, {"id": "f", "v": None}, {"id": "g"}, {"id": "h", "v": [20]},
        {"id": "i", "v": 9007199254740993}, {"id": "j", "v": -1},
    ])
    _expect(_ids(db.find("r", {"v": {"gt": 5}})), ["b", "i"], "gt number")
    _expect(_ids(db.find("r", {"v": {"gte": 5, "lt": 11}})), ["a", "b"], "a range")
    _expect(_ids(db.find("r", {"v": {"gt": 9007199254740992}})), ["i"], "past 2**53, exactly")
    _expect(_ids(db.find("r", {"v": {"lte": "9"}})), ["c", "d"], "strings compare as text")
    _expect(_ids(db.find("r", {"v": {"gt": "1"}})), ["c", "d"], "text order")


def text_operators(db: Any) -> None:
    db.insert("r", [
        {"id": "a", "t": "Phishing Drill"}, {"id": "b", "t": "phishing"}, {"id": "c", "t": "ÄRGER"},
        {"id": "d", "t": ["phishing"]}, {"id": "e", "t": "50% off_"}, {"id": "f"}, {"id": "g", "t": "ärger"},
    ])
    _expect(_ids(db.find("r", {"t": {"contains": "hish"}})), ["a", "b"], "contains, text only")
    _expect(_ids(db.find("r", {"t": {"contains": "Drill"}})), ["a"], "contains is case-sensitive")
    _expect(_ids(db.find("r", {"t": {"icontains": "DRILL"}})), ["a"], "icontains")
    _expect(_ids(db.find("r", {"t": {"icontains": "Ärger"}})), ["c"], "icontains folds A-Z only")
    _expect(_ids(db.find("r", {"t": {"icontains": "äRGER"}})), ["g"], "ä is not Ä")
    _expect(_ids(db.find("r", {"t": {"contains": "% off_"}})), ["e"], "no wildcards")
    _expect(_ids(db.find("r", {"t": {"starts_with": "phish"}})), ["b"], "starts_with")
    _expect(_ids(db.find("r", {"t": {"starts_with": "ÄR"}})), ["c"], "starts_with past ASCII")
    _expect(_ids(db.find("r", {"t": {"contains": ""}})), ["a", "b", "c", "e", "g"], "empty text is in every text")


def lists_paths_and_presence(db: Any) -> None:
    db.insert("r", [
        {"id": "a", "tags": ["x", 1, None, True], "m": {"o": {"k": "v"}}},
        {"id": "b", "tags": "x", "m": {"o": [{"k": "v"}]}},
        {"id": "c", "tags": [["x"]], "m": {"o": None}},
        {"id": "d", "tags": [1.0], "m": "o"},
        {"id": "e", "m.o": "dotted"},
    ])
    _expect(_ids(db.find("r", {"tags": {"has": "x"}})), ["a"], "has looks in a list only, one level")
    _expect(_ids(db.find("r", {"tags": {"has": 1}})), ["a", "d"], "has 1 finds 1.0")
    _expect(_ids(db.find("r", {"tags": {"has": None}})), ["a"], "has null")
    _expect(_ids(db.find("r", {"tags": {"has": True}})), ["a"], "has true")
    _expect(_ids(db.find("r", {"m.o.k": "v"})), ["a"], "a path walks objects, never lists")
    _expect(_ids(db.find("r", {"m.o": {"exists": True}})), ["a", "b", "c"], "exists counts null")
    _expect(_ids(db.find("r", {"m.o": {"exists": False}})), ["d", "e"], "missing")
    _expect(_ids(db.find("r", {"m.o": None})), ["c", "d", "e"], "null or missing")


def and_or(db: Any) -> None:
    db.insert("r", [{"id": str(i), "a": i % 2, "b": i % 3} for i in range(6)])
    _expect(_ids(db.find("r", {"a": 1, "b": 0})), ["3"], "and")
    _expect(_ids(db.find("r", {"$or": [{"a": 0, "b": 1}, {"b": 2}]})), ["2", "4", "5"], "or")
    _expect(_ids(db.find("r", {"a": 1, "$or": [{"b": 0}, {"$or": [{"b": 1}]}]})), ["1", "3"], "nested or")
    _expect(_ids(db.find("r", {"$or": [{}, {"a": 5}]})), ["0", "1", "2", "3", "4", "5"], "an empty branch is all")


def ordering(db: Any) -> None:
    db.insert("r", [
        {"id": "a", "v": "b"}, {"id": "b", "v": 2}, {"id": "c", "v": True}, {"id": "d"},
        {"id": "e", "v": {"x": 1}}, {"id": "f", "v": -1.5}, {"id": "g", "v": "B"}, {"id": "h", "v": False},
        {"id": "i", "v": None}, {"id": "j", "v": [1]}, {"id": "k", "v": "é"}, {"id": "l", "v": 2},
    ])
    _expect(_ids(db.find("r", order_by="v")), list("fblgakhcejdi"), "ascending: numbers, text, false, true, "
            "objects and lists, then null and missing; ties by id")
    _expect(_ids(db.find("r", order_by="-v")), list("blfkagchejdi"), "descending keeps the type order")
    _expect(_ids(db.find("r", order_by=["-v", "-id"])), list("lbfkagchjeid"), "a second key")
    _expect(_ids(db.find("r", order_by="-id", limit=3)), ["l", "k", "j"], "by id")
    _expect(_ids(db.find("r", order_by="v", limit=2, offset=3)), ["g", "a"], "limit and offset")


def default_order_and_projection(db: Any) -> None:
    ids = db.insert("r", [{"n": i, "extra": {"big": "x" * 10}} for i in range(5)])
    _expect(_ids(db.find("r")), ids, "oldest first, then by id")
    later = db.insert("r", {"n": 9})
    _expect(_ids(db.find("r", order_by=["-_created_at", "-id"], limit=1)), [later], "by creation time")
    rows = db.find("r", {"n": {"lt": 2}}, fields=["n"])
    _expect(rows, [{"n": 0, "id": ids[0]}, {"n": 1, "id": ids[1]}], "fields keep id")
    _expect(db.find("r", {"n": 9}, fields=["missing"]), [{"id": later}], "a field a record lacks")


def counting(db: Any) -> None:
    db.insert("r", [
        {"k": "b"}, {"k": "b"}, {"k": "a"}, {"k": 2}, {"k": 10}, {"k": 10}, {"k": True}, {"k": False},
        {"k": None}, {}, {"k": [1, 2]}, {"k": {"x": 1, "y": [2]}}, {"k": {"x": 1, "y": [2]}}, {"k": 1.0}, {"k": 1},
    ])
    _expect(db.count("r"), 15, "count")
    _expect(db.count("r", {"k": {"gt": 1}}), 3, "count with where")
    groups = db.count("r", group_by="k")
    _expect(groups["truncated"], False, "truncated")
    _expect(groups["groups"], [
        {"value": 1, "count": 2}, {"value": 10, "count": 2}, {"value": "b", "count": 2},
        {"value": {"x": 1, "y": [2]}, "count": 2}, {"value": None, "count": 2},
        {"value": 2, "count": 1}, {"value": "a", "count": 1}, {"value": False, "count": 1},
        {"value": True, "count": 1}, {"value": [1, 2], "count": 1},
    ], "groups: most first, then numbers, text, false, true, lists and objects, null")


def counting_past_the_group_limit(db: Any) -> None:
    for start in range(0, MAX_GROUPS + 1, 1000):
        db.insert("r", [{"k": i} for i in range(start, min(start + 1000, MAX_GROUPS + 1))])
    groups = db.count("r", group_by="k")
    _expect((len(groups["groups"]), groups["truncated"]), (MAX_GROUPS, True), "groups past the limit")
    _expect(groups["groups"][0], {"value": 0, "count": 1}, "the first group")


def updating(db: Any) -> None:
    rid = db.insert("r", {"n": 1, "s": "a", "f": 1.5, "o": {"k": 1}})
    before = db.get("r", rid)
    after = db.update("r", rid, set={"s": "b", "o": {"j": 2}}, unset=["f"], inc={"n": 2, "fresh": 5})
    _expect({k: after[k] for k in ("n", "s", "o", "fresh")}, {"n": 3, "s": "b", "o": {"j": 2}, "fresh": 5}, "changes")
    _expect("f" in after, False, "unset")
    _expect(after["_created_at"], before["_created_at"], "creation time stays")
    _expect(after["_updated_at"] >= before["_updated_at"], True, "update time moves")
    _expect(db.get("r", rid), after, "what update returns is what is stored")
    _expect(db.update("r", rid, set={"s": "c"}, where={"s": "nope"}), None, "where does not match")
    _expect(db.update("r", "missing", set={"s": "c"}), None, "no such record")
    _raises(InvalidArgument, lambda: db.update("r", rid, inc={"s": 1}), "inc on text", "string")
    db.update("r", rid, set={"g": 2.0})
    _raises(InvalidArgument, lambda: db.update("r", rid, inc={"g": 1}), "inc on a float", "fractional")
    db.update("r", rid, set={"m": INT_MAX})
    _raises(InvalidArgument, lambda: db.update("r", rid, inc={"m": 1}), "inc past int64", "64-bit")
    _expect(db.get("r", rid)["m"], INT_MAX, "a refused update changes nothing")
    _raises(TooLarge, lambda: db.update("r", rid, set={"blob": "x" * (1 << 20)}), "an update past 1 MiB")


def updating_many(db: Any) -> None:
    for start in (0, 600):
        db.insert("r", [{"id": f"r{i:04d}", "n": i, "even": i % 2 == 0} for i in range(start, start + 600)])
    _expect(db.update_many("r", {"even": True}, inc={"n": 1000}, set={"seen": True}), 600, "update_many")
    _expect(db.count("r", {"seen": True}), 600, "changed")
    _expect(db.get("r", "r0002")["n"], 1002, "inc")
    _expect(db.update_many("r", {}, unset=["seen"]), 1200, "all of a collection")
    _expect(db.count("r", {"seen": {"exists": True}}), 0, "unset everywhere")
    db.insert("r", {"id": "text", "n": "x"})
    _raises(InvalidArgument, lambda: db.update_many("r", {}, inc={"n": 1}), "one bad record stops all")
    _expect(db.get("r", "r0001")["n"], 1, "nothing changed")


def upserting(db: Any) -> None:
    first = db.upsert("r", {"id": "k", "a": 1})
    _expect((first["a"], first["id"]), (1, "k"), "a new record")
    again = db.upsert("r", {"id": "k", "b": 2})
    _expect(("a" in again, again["b"], again["_created_at"]), (False, 2, first["_created_at"]), "replaced whole")
    _expect(db.get("r", "k"), again, "stored")
    _expect(db.count("r"), 1, "one record")


def deleting(db: Any) -> None:
    db.insert("r", [{"id": str(i), "n": i} for i in range(5)])
    db.insert("other", {"id": "0"})
    _expect(db.delete("r", "0"), True, "delete")
    _expect(db.delete("r", "0"), False, "delete again")
    _expect(db.delete_many("r", {"n": {"gte": 3}}), 2, "delete_many")
    _expect(_ids(db.find("r")), ["1", "2"], "left")
    _expect(db.delete_many("r", {}), 2, "delete_many all")
    _expect(db.collections(), [{"name": "other", "count": 1}], "other collections stay")


def batches(db: Any) -> None:
    results = db.batch([
        {"method": "insert", "collection": "a", "records": [{"id": "1", "n": 1}, {"id": "2", "n": 2}]},
        {"method": "update", "collection": "a", "id": "1", "inc": {"n": 10}},
        {"method": "find", "collection": "a", "where": {"n": {"gt": 1}}, "fields": ["n"]},
        {"method": "count", "collection": "a"},
        {"method": "delete", "collection": "a", "id": "2"},
        {"method": "upsert", "collection": "b", "record": {"id": "x"}},
    ])
    _expect(results[0], ["1", "2"], "insert in a batch")
    _expect(results[1]["n"], 11, "update in a batch")
    _expect(results[2], [{"n": 11, "id": "1"}, {"n": 2, "id": "2"}], "a batch sees its own writes")
    _expect((results[3], results[4], results[5]["id"]), (2, True, "x"), "count, delete, upsert")
    failed = _raises(Conflict, lambda: db.batch([
        {"method": "insert", "collection": "a", "records": {"id": "3"}},
        {"method": "insert", "collection": "a", "records": {"id": "1"}},
    ]), "a failing batch", "batch: ops[1]")
    _expect(str(failed).startswith("conflict: batch: ops[1]:"), True, "which op failed")
    _expect(db.get("a", "3"), None, "a failed batch writes nothing")
    _expect(db.collections(), [{"name": "a", "count": 1}, {"name": "b", "count": 1}], "collections")


def batch_answer_past_its_limit_changes_nothing(db: Any) -> None:
    db.insert("big", {"id": "b", "text": "x" * 3000})
    ops = [{"method": "insert", "collection": "log", "records": {"id": "l1"}},
           {"method": "get", "collection": "big", "id": "b"}]
    _raises(TooLarge, lambda: db.batch(ops, answer_limit=2000), "a batch whose answer is over its limit")
    _expect(db.get("log", "l1"), None, "its writes are rolled back")
    _expect(len(db.batch(ops, answer_limit=4000)), 2, "the same batch with room for its answer")


def batch_answer_counts_text_as_written(db: Any) -> None:
    html = "<p>&</p>" * 500  # 4,000 bytes; written with HTML escapes (\u003c ...) it would be 16,500
    db.insert("pages", {"id": "p", "html": html})
    ops = [{"method": "insert", "collection": "log", "records": {"id": "l1"}},
           {"method": "find", "collection": "pages", "fields": ["html"]},
           {"method": "get", "collection": "pages", "id": "p"}]
    results = db.batch(ops, answer_limit=10_000)
    _expect(results[1], [{"html": html, "id": "p"}], "a projected find answers the text as stored")
    _expect(results[2]["html"], html, "get answers the text as stored")
    _expect(db.get("log", "l1") is not None, True, "the batch was done")


CASES: list[Callable[[Any], None]] = [
    insert_and_get,
    insert_is_all_or_nothing,
    values_come_back_as_stored,
    floats_stay_floats,
    big_floats_keep_their_value,
    record_size_counts_numbers_as_written,
    equality,
    comparisons_stay_within_a_type,
    text_operators,
    lists_paths_and_presence,
    and_or,
    ordering,
    default_order_and_projection,
    counting,
    counting_past_the_group_limit,
    updating,
    updating_many,
    upserting,
    deleting,
    batches,
    batch_answer_past_its_limit_changes_nothing,
    batch_answer_counts_text_as_written,
]

__all__ = ["CASES"]
