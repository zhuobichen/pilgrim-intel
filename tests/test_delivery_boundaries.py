"""Synthetic storage and message boundaries. All delivery is intercepted."""
import asyncio
import sqlite3
from unittest.mock import patch
from datetime import datetime, timedelta
from email import message_from_string

import pytest

from pilgrim import engine
from pilgrim.config import FeedDef
from pilgrim.models import ContentItem
from pilgrim.storage import PilgrimStore


def item(title, feed="one", days=0):
    return ContentItem(title, "https://example.invalid/", "unit", feed,
                       fetched_at=(datetime.now() - timedelta(days=days)).isoformat())


@pytest.fixture
def store(tmp_path):
    s = PilgrimStore(str(tmp_path / "db.sqlite"))
    try:
        yield s
    finally:
        s.close()


def test_fallback_honors_both_filters(store):
    store.upsert_many([item("今日乡村一"), item("今日乡村二", "two"), item("昨日乡村三", days=20)])
    assert [r["title"] for r in store.search("乡村", feed_id="one", since_days=7)] == ["今日乡村一"]


def test_literal_like_characters(store):
    store.upsert_many([item("A_B%"), item("AXBY")])
    assert [r["title"] for r in store.search("_")] == ["A_B%"]
    assert [r["title"] for r in store.search("%")] == ["A_B%"]


def test_batch_only_keeps_first_occurrence(store):
    a, b = item("new"), item("old")
    store.upsert_content(b)
    assert [(r.title, r.feed_id) for r in store.filter_new([a, b, a, item("new", "two")])] == [
        ("new", "one"), ("new", "two")]


def test_storage_errors_are_not_reported_as_new_content(store):
    store.conn.close()
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        store.filter_new([item("new")])


def test_invalid_batch_rolls_back_instead_of_partial_success(store):
    bad = item("broken")
    bad.extra = {"bad": object()}
    with pytest.raises(TypeError):
        store.upsert_many([item("ok"), bad])
    assert store.get_recent() == []


def feed(name, **push):
    return FeedDef({"id": name, "push": push})


def test_recipient_partition_body_and_attachment(monkeypatch):
    monkeypatch.setenv("EMAIL_TO", "first@example.invalid")
    monkeypatch.delenv("UNSET_TEST_ADDRESS", raising=False)
    rows = [(feed("first", email=True), [], "first"),
            (feed("first2", email=True), [], "first2"),
            (feed("second", email=True, email_to="second@example.invalid"), [], "second"),
            (feed("offline", email=False), [], "offline"),
            (feed("unset", email=True, email_to="$" + "{UNSET_TEST_ADDRESS}"), [], "unset")]
    render = lambda batch: ",".join(f.id for f, _, _ in batch)
    with patch.object(engine, "_build_mail_note", render), \
            patch.object(engine, "build_warm_editorial_html", render), \
            patch.object(engine.smtplib, "SMTP_SSL") as smtp:
        engine.send_consolidated_email(rows)
        messages = smtp.return_value.__enter__.return_value.sendmail.call_args_list
        sent = {}
        for call in messages:
            _, recipients, body = call.args
            assert len(recipients) == 1
            mime = message_from_string(body)
            sent[recipients[0]] = [part.get_payload(decode=True).decode()
                                    for part in mime.walk() if not part.is_multipart()]
        assert len(messages) == 2
        assert sent == {"first@example.invalid": ["first,first2"] * 2,
                        "second@example.invalid": ["second"] * 2}


def test_missing_explicit_address_does_not_inherit_default(monkeypatch, store):
    monkeypatch.setenv("EMAIL_TO", "default@example.invalid")
    monkeypatch.delenv("UNSET_TEST_ADDRESS", raising=False)
    f = feed("one", email=True, email_to="$" + "{UNSET_TEST_ADDRESS}")
    with patch.object(engine.smtplib, "SMTP_SSL") as smtp, patch.object(engine.FeedRunner, "log"):
        engine.FeedRunner(f, store).push_email("subject", "body")
        smtp.assert_not_called()


def test_consolidated_sources_match_digest_input(store, monkeypatch, tmp_path):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    old, new = item("old"), item("new")
    store.upsert_content(old)
    f = feed("one", email=False)
    with patch.object(engine, "get_config") as cfg, \
            patch.object(engine, "PilgrimStore", return_value=store), \
            patch.object(engine.FeedRunner, "fetch_all_sources", return_value=[old, new]), \
            patch.object(engine.FeedRunner, "log"), \
            patch.object(engine, "build_warm_editorial_html", return_value="") as render, \
            patch.object(engine, "save_consolidated_html_file", return_value=tmp_path / "out.html"), \
            patch.object(engine.smtplib, "SMTP_SSL") as smtp, \
            patch.object(engine, "send_consolidated_email"):
        cfg.return_value.enabled_feeds.return_value = [f]
        asyncio.run(engine.run_all_feeds_consolidated())
        assert render.call_args.args[0][0][1] == [new]
        smtp.assert_not_called()
