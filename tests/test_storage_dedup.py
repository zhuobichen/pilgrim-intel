"""存储层去重计数回归测试。

对应审计项：`upsert_content` / `upsert_many` 用 `conn.total_changes` 判断"本次是否插入"，
而它是连接级累计值，重复插入时依然 >0，会把重复项算成新增。
这里锁定改为游标 `rowcount` 后的行为。
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pilgrim.models import ContentItem
from pilgrim.storage import PilgrimStore


def make_item(title="标题A", url="https://example.com/a", feed_id="test-feed"):
    return ContentItem(title=title, url=url, source="unit", feed_id=feed_id)


@pytest.fixture()
def store(tmp_path):
    s = PilgrimStore(str(tmp_path / "t.db"))
    yield s
    s.close()


def test_first_insert_is_reported_as_new(store):
    assert store.upsert_content(make_item()) is True


def test_duplicate_insert_is_reported_as_not_new(store):
    item = make_item()
    assert store.upsert_content(item) is True
    assert store.upsert_content(item) is False, "重复项不能算新增"


def test_other_item_still_counts(store):
    store.upsert_content(make_item(title="标题A", url="https://example.com/a"))
    assert store.upsert_content(make_item(title="标题B", url="https://example.com/b")) is True


def test_upsert_many_counts_only_new(store):
    batch = [make_item(title=f"标题{i}", url=f"https://example.com/{i}") for i in range(3)]
    assert store.upsert_many(batch) == 3
    assert store.upsert_many(batch) == 0, "整批重复不应计新增"


def test_upsert_many_mixed_batch(store):
    store.upsert_content(make_item(title="旧", url="https://example.com/old"))
    batch = [
        make_item(title="旧", url="https://example.com/old"),
        make_item(title="新", url="https://example.com/new"),
    ]
    assert store.upsert_many(batch) == 1
