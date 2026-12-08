"""Prefix reads use a range on the primary key, so SQLite answers them from the index."""

import pytest

from flocks.storage.storage import Storage


@pytest.fixture
async def storage(tmp_path):
    Storage._initialized = False
    Storage._db_path = None
    await Storage.init(db_path=tmp_path / "prefix.db")
    yield tmp_path / "prefix.db"
    await Storage.shutdown()
    Storage._initialized = False
    Storage._db_path = None


def test_upper_bound_is_the_next_string_after_the_prefix():
    assert Storage._prefix_upper_bound("message_parts:ses_a:") == "message_parts:ses_a;"
    assert Storage._prefix_upper_bound("a\U0010ffff") == "b"
    assert Storage._prefix_upper_bound("\U0010ffff") is None
    assert Storage._prefix_upper_bound("") is None
    assert Storage._prefix_upper_bound("x퟿") == "x"


async def test_prefix_reads_match_exactly_what_starts_with_the_prefix(storage):
    keys = [
        "message_parts:ses_A:1",
        "message_parts:ses_A:2",
        "message_parts:ses_a:1",  # differs only in case: not the same session
        "message_parts:ses_A_x:1",  # "_" is not a wildcard
        "message_parts:ses_A;",  # the first key past the range
        "message_parts:ses_%:1",
        "session:ses_A",
    ]
    for key in keys:
        await Storage.set(key, {"k": key})

    assert sorted(await Storage.list_keys("message_parts:ses_A:")) == [
        "message_parts:ses_A:1",
        "message_parts:ses_A:2",
    ]
    assert [key for key, _ in await Storage.list_entries("message_parts:ses_%:")] == ["message_parts:ses_%:1"]
    page, total = await Storage.list_entries_page("message_parts:ses_A", limit=2, offset=1)
    assert total == 4  # ses_A:1, ses_A:2, ses_A_x:1, ses_A;
    assert [key for key, _ in page] == ["message_parts:ses_A:2", "message_parts:ses_A;"]

    assert await Storage.clear("message_parts:ses_A:") == 2
    assert sorted(await Storage.list_keys("message_parts:")) == [
        "message_parts:ses_%:1",
        "message_parts:ses_A;",
        "message_parts:ses_A_x:1",
        "message_parts:ses_a:1",
    ]


async def test_prefix_query_uses_the_primary_key_index(storage):
    where, params = Storage._prefix_range("message_parts:ses_A:")
    async with Storage.connect() as db:
        async with db.execute(f"EXPLAIN QUERY PLAN SELECT key, value FROM storage WHERE {where}", params) as cursor:
            plan = " ".join(str(row[-1]) for row in await cursor.fetchall())
    assert "USING INDEX" in plan or "USING PRIMARY KEY" in plan, plan
    assert "SCAN storage" not in plan, plan
