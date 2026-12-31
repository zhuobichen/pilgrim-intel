"""检索语义回归测试：用户输入只当字面/分词匹配，不当 FTS 查询语法。

对应审计项：`PilgrimStore.search` 把用户输入原样塞进 `content_fts MATCH ?`，
FTS5 于是把裸 `OR` / `NEAR()` / `*` 当算符执行 —— 测 `search("Other OR AI")`
返回 Other、AI News 等（布尔或生效），`search("AI*")` 变成前缀查询；而 FTS 无命中
时的 LIKE 回退路径是字面子串匹配。两条路径语义不一致，用户输入可以**扩大**结果集。
这里锁定改为「按空白切词、逐词加引号、词间 AND」后的行为。
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pilgrim.models import ContentItem
from pilgrim.storage import PilgrimStore


def make_item(title, url="https://example.com/a", feed_id="test-feed", summary=""):
    return ContentItem(title=title, url=url, source="unit", feed_id=feed_id, summary=summary)


@pytest.fixture()
def store(tmp_path):
    s = PilgrimStore(str(tmp_path / "s.db"))
    yield s
    s.close()


def test_or_operator_is_not_query_syntax(store):
    """旧代码：FTS 把 "Other OR AI" 当布尔或查询，返回两条（结果集被放大）。"""
    store.upsert_content(make_item("Other things", url="https://example.com/1"))
    store.upsert_content(make_item("AI Weekly", url="https://example.com/2"))
    assert store.search("Other OR AI") == []


def test_star_is_not_prefix_operator(store):
    """旧代码："Art*" 是前缀查询，命中 Artificial Intelligence。"""
    store.upsert_content(make_item("Artificial Intelligence", url="https://example.com/ai"))
    assert store.search("Art*") == []


def test_detail_star_is_stripped(store):
    """AI* 只按词元 AI 匹配（与 LIKE 的字面口径一致），不是前缀查询。"""
    store.upsert_content(make_item("Artificial Intelligence", url="https://example.com/ai"))
    store.upsert_content(make_item("AI Weekly", url="https://example.com/ai2"))
    titles = [row["title"] for row in store.search("AI*")]
    assert titles == ["AI Weekly"]


def test_unbalanced_quote_is_literal_not_syntax_error(store):
    """旧代码：裸引号让 MATCH 语法错误、LIKE 也按字面找不到。"""
    store.upsert_content(make_item("AI Weekly", url="https://example.com/ai"))
    titles = [row["title"] for row in store.search('"AI')]
    assert titles == ["AI Weekly"]


def test_blank_query_returns_nothing(store):
    """空查询没有可匹配的词元：旧代码经 LIKE 回退把整表都返回了。"""
    store.upsert_content(make_item("AI Weekly", url="https://example.com/1"))
    store.upsert_content(make_item("Other things", url="https://example.com/2"))
    assert store.search("") == []
    assert store.search("   \t ") == []


def test_symbol_only_query_returns_nothing(store):
    """纯符号查询确定返回空（不构造 MATCH，交给 LIKE 字面匹配）。"""
    store.upsert_content(make_item("AI Weekly", url="https://example.com/1"))
    assert store.search("***") == []
    assert store.search("!!!") == []


def test_fts_match_query_builds_literal_tokens():
    """产物里不能残留任何 FTS 算符，且内部引号被转义。"""
    assert PilgrimStore._fts_match_query("Other OR AI") == '"Other" AND "OR" AND "AI"'
    assert "*" not in PilgrimStore._fts_match_query("AI*")
    assert PilgrimStore._fts_match_query("***") == ""
    assert PilgrimStore._fts_match_query('say "hi"') == '"say" AND """hi"""'


def test_plain_words_still_match(store):
    """正常查询照旧命中（FTS 路径没被拧坏）。"""
    store.upsert_content(make_item("AI Weekly", url="https://example.com/1"))
    store.upsert_content(make_item("Other things", url="https://example.com/2"))
    assert [row["title"] for row in store.search("AI Weekly")] == ["AI Weekly"]


def test_summary_is_searchable(store):
    store.upsert_content(make_item("No title keyword", url="https://example.com/1",
                                   summary="正文里提到 Rust 生态"))
    assert [row["title"] for row in store.search("Rust")] == ["No title keyword"]


def test_feed_filter_kept(store):
    """只改 FTS 词元构造，feed_id 过滤语义不变。"""
    store.upsert_content(make_item("AI Weekly", url="https://example.com/a", feed_id="feed-a"))
    store.upsert_content(make_item("AI Weekly", url="https://example.com/b", feed_id="feed-b"))
    rows = store.search("AI", feed_id="feed-a")
    assert [row["feed_id"] for row in rows] == ["feed-a"]


def test_chinese_substring_still_falls_back_to_like(store):
    """unicode61 把连续汉字当一个词元，中文子串仍靠 LIKE 兜底（原行为保留）。"""
    store.upsert_content(make_item("和美乡村建设观察", url="https://example.com/cn"))
    assert [row["title"] for row in store.search("乡村")] == ["和美乡村建设观察"]
