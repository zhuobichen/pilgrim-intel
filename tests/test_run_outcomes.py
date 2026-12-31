"""Run status should match what happened without exposing upstream text."""
import asyncio
from unittest.mock import AsyncMock, Mock, patch

import pytest
import run
from pilgrim import engine
from pilgrim.config import FeedDef
from pilgrim.models import ContentItem, DigestResult


def feed(name="one", **push):
    return FeedDef({"id": name, "push": push})


@pytest.fixture
def storage(tmp_path, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr(engine.FeedRunner, "log", lambda *args: None)
    store = engine.PilgrimStore(str(tmp_path / "runs.db"))
    yield store
    store.close()


def test_failed_collection_finishes_row_without_exception_text(storage):
    runner = engine.FeedRunner(feed(), storage)
    runner.fetch_all_sources = AsyncMock(side_effect=RuntimeError("private-message"))
    with pytest.raises(RuntimeError):
        asyncio.run(runner.run())
    completed, error = storage.conn.execute("SELECT completed_at, errors FROM feed_runs").fetchone()
    assert completed and "RuntimeError" in error and "private-message" not in error


def test_smtp_failure_reaches_result_and_run_history(storage):
    f = feed(email=True, email_to="offline@example.invalid")
    runner = engine.FeedRunner(f, storage)
    runner.fetch_all_sources = AsyncMock(return_value=[])
    runner._build_html_email = Mock(return_value="<b>test</b>")
    with patch.object(engine.smtplib, "SMTP_SSL", side_effect=OSError("private-message")):
        result = asyncio.run(runner.run())
    assert result.errors
    error = storage.conn.execute("SELECT errors FROM feed_runs").fetchone()[0]
    assert error and "private-message" not in error


def test_render_error_isolated_by_recipient(capsys):
    rows = [(feed(n, email=True, email_to=n + "@example.invalid"), [], "test") for n in ("a", "b")]
    with patch.object(engine, "_build_mail_note", side_effect=[ValueError("private-message"), "ok"]), \
            patch.object(engine, "build_warm_editorial_html", return_value="<p>ok</p>"), \
            patch.object(engine.smtplib, "SMTP_SSL") as smtp:
        assert engine.send_consolidated_email(rows) == 1
        assert smtp.return_value.__enter__.return_value.sendmail.call_args.args[1] == ["b@example.invalid"]
    assert "private-message" not in capsys.readouterr().out


def test_failed_standalone_causes_nonzero_exit(monkeypatch):
    monkeypatch.setattr("sys.argv", ["run.py"])
    with patch.object(engine, "get_config") as cfg, patch.object(engine, "PilgrimStore") as db, \
            patch.object(engine.FeedRunner, "run", return_value=DigestResult("one", [], "", errors=["mail"])):
        cfg.return_value.enabled_feeds.return_value = [feed(standalone=True, email=True)]
        with pytest.raises(SystemExit) as stopped:
            run.main()
        assert stopped.value.code == 1
        db.return_value.close.assert_called_once()


def test_some_recipients_failed_sets_exit_code(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.argv", ["run.py"])
    feeds = [feed(n, email=True, email_to=n + "@example.invalid") for n in ("a", "b")]
    with patch.object(engine, "get_config") as cfg, patch.object(engine, "PilgrimStore"), \
            patch.object(engine.FeedRunner, "run", return_value=DigestResult("one", [], "ok")), \
            patch.object(engine, "build_warm_editorial_html", return_value="ok"), \
            patch.object(engine, "save_consolidated_html_file", return_value=tmp_path / "out.html"), \
            patch.object(engine, "send_consolidated_email", return_value=1):
        cfg.return_value.enabled_feeds.return_value = feeds
        with pytest.raises(SystemExit) as stopped:
            run.main()
        assert stopped.value.code == 1


def test_single_feed_reports_new_count_not_total(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["run.py", "run", "--feed", "one"])
    all_items = [ContentItem(name, "https://example.invalid", "source", "one") for name in ("old", "new")]
    with patch("pilgrim.config.get_config") as cfg, patch.object(engine, "PilgrimStore"), \
            patch.object(engine.FeedRunner, "run", return_value=DigestResult("one", all_items, "ok")) as task:
        cfg.return_value.get_feed.return_value = feed()
        task.return_value.items_new = 1
        run.main()
        assert "1 新增" in capsys.readouterr().out


def test_batch_failure_excludes_exception_body_and_closes_store(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr("sys.argv", ["run.py"])
    with patch.object(engine, "get_config") as cfg, patch.object(engine, "PilgrimStore") as db, \
            patch.object(engine.FeedRunner, "run", side_effect=OSError("private-message")), \
            patch.object(engine, "build_warm_editorial_html", return_value="ok"), \
            patch.object(engine, "save_consolidated_html_file", return_value=tmp_path / "out.html"), \
            patch.object(engine, "send_consolidated_email", return_value=0):
        cfg.return_value.enabled_feeds.return_value = [feed()]
        with pytest.raises(SystemExit):
            run.main()
        assert "private-message" not in (tmp_path / "out.md").read_text(encoding="utf-8")
        assert "private-message" not in capsys.readouterr().out
        db.return_value.close.assert_called_once()


def test_repeat_run_counts_only_new_rows(storage):
    runner = engine.FeedRunner(feed(), storage)
    runner.fetch_all_sources = AsyncMock(return_value=[
        ContentItem("same", "https://example.invalid", "source", "one")
    ])
    assert asyncio.run(runner.run()).items_new == 1
    second = asyncio.run(runner.run())
    assert len(second.items) == 1
    assert second.items_new == 0
    assert not second.errors


def test_cancelled_run_still_records_end_time(storage):
    """取消（CancelledError 是 BaseException，旧代码的 except Exception 抓不到）
    也必须落库结束时间，并把「被中断」记进 errors，且取消不能被吞掉。"""
    runner = engine.FeedRunner(feed(), storage)
    fetching = asyncio.Event()

    async def slow_fetch():
        fetching.set()
        await asyncio.sleep(30)   # 停在这里被取消，模拟 fetch 等待中 Ctrl+C

    async def scenario():
        runner.fetch_all_sources = slow_fetch
        task = asyncio.create_task(runner.run())
        await fetching.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    completed, error = storage.conn.execute("SELECT completed_at, errors FROM feed_runs").fetchone()
    assert completed, "取消也必须写完成时间"
    assert error and "interrupt" in error.lower()


def test_keyboard_interrupt_marks_run_interrupted(storage):
    """Ctrl+C（KeyboardInterrupt，同样是 BaseException）要继续抛出，但记录要收尾。"""
    runner = engine.FeedRunner(feed(), storage)
    runner.fetch_all_sources = AsyncMock(side_effect=KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(runner.run())
    completed, error = storage.conn.execute("SELECT completed_at, errors FROM feed_runs").fetchone()
    assert completed, "中断也必须写完成时间"
    assert error and "interrupt" in error.lower()


def test_complete_delivery_returns_success(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.argv", ["run.py"])
    feeds = [feed(n, email=True, email_to="shared@example.invalid") for n in ("a", "b")]
    with patch.object(engine, "get_config") as cfg, patch.object(engine, "PilgrimStore"), \
            patch.object(engine.FeedRunner, "run", return_value=DigestResult("one", [], "ok")), \
            patch.object(engine, "build_warm_editorial_html", return_value="ok"), \
            patch.object(engine, "save_consolidated_html_file", return_value=tmp_path / "out.html"), \
            patch.object(engine, "send_consolidated_email", return_value=1):
        cfg.return_value.enabled_feeds.return_value = feeds
        run.main()
