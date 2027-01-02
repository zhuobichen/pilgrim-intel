"""Rendering contract, offline examples, source binding and real MIME partitioning."""
import asyncio
from email import message_from_string
from unittest.mock import Mock, patch

import pytest

from examples.preview import example, write_example
from pilgrim import engine, reader
from pilgrim.config import FeedDef, PilgrimConfig
from pilgrim.models import ContentItem


def item(name="测试", url="https://example.org/article", source="日报"):
    return ContentItem(name, url, source, "test")


def test_offline_sample(tmp_path):
    write_example(tmp_path)
    page = (tmp_path / "index.html").read_text("utf-8")
    note = (tmp_path / "mail.html").read_text("utf-8")
    md = (tmp_path / "sample.md").read_text("utf-8")
    assert "回望 · 样刊" in page and "回望 · 样刊" in note
    assert page.count('class="byline"') == md.count("[原文 · ") == 12
    for i, (feed, items, _) in enumerate(example(), 1):
        assert f'href="#feed-{i}"' in page and f'id="feed-{i}"' in page
        assert items[0].url in page and feed.name in note
    assert "<script" not in page and "<link rel=" not in page
    assert "<svg" in page and "<svg" not in note and "==" not in note


def test_legacy_and_list_only():
    feed = FeedDef({"id": "one", "name": "旧版"})
    old = "# 旧日报\n## 表格\n|名称|说明|\n|---|---|\n|甲|**材料**|\n\n> ⚠️ 机器核对提示\n> 已过期"
    page = engine.build_warm_editorial_html([(feed, [], old)])
    assert '<table class="digest-table"' in page and "<strong>材料</strong>" in page
    assert "已过期" not in page
    fallback = "# 旧版\n\nTotal 1 items\n\n- [日报] 测试"
    page = engine.build_warm_editorial_html([(feed, [item()], fallback)])
    assert '<details class="sources" open>' in page and "Total 1 items" not in page
    assert "本期暂无条目" in engine.build_warm_editorial_html([(feed, [], "")])
    assert "暂无可展示" in engine.build_warm_editorial_html([])


def test_sources_survive_formatting():
    link = "https://example.org/id_(a)?q=one&x=*word*&z=12%25"
    report = reader.bind_sources("## 政策\n文〔2024〕3号。〔1〕〔2〕\n## 无引用\n第二条。", [item(url=link)])
    doc = engine._markdown_to_html(report)
    assert "文〔2024〕3号。" in doc and doc.count("出处待核") == 2
    assert 'href="https://example.org/id_%28a%29?q=one&amp;x=*word*&amp;z=12%25"' in doc
    assert "invented.org" not in reader.bind_sources("[原文](https://invented.org) 〔1〕", [item()])


@pytest.mark.parametrize("bad", ['javascript:alert(1)', 'data:text/html,hello', 'https://x.invalid/"q', '//no-host'])
def test_unusable_sources_display_as_text(bad):
    entry = item("<script>hi</script>", bad, 'A & B')
    feed = FeedDef({"id": "one", "name": "<b>title</b>"})
    report = reader.bind_sources("## 标题\n新闻\n〔1〕", [entry])
    html = engine.build_warm_editorial_html([(feed, [entry], report)])
    assert '无原文链接' in html and 'target="_blank"' not in html
    assert '<script>' not in html and '&lt;script&gt;' in html
    assert '<b>title</b>' not in html and 'A &amp; B' in html


def test_bind_against_prompt_order_after_balancing_and_budget(monkeypatch):
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    feed = PilgrimConfig().get_feed("horizon")
    feed.enrich = {"context_chars": 220}
    runner = engine.FeedRunner(feed, Mock())
    runner.ai = Mock()
    call = runner.ai.chat.completions.create
    call.return_value.choices = [Mock(message=Mock(content="## 报道\n正文。\n〔2〕〔3〕"))]
    later = item("超预算", "https://excluded.org")
    later.summary = "x" * 300
    earlier = item("排序在前", "https://first.org")
    earlier.summary = "一段简介"
    second = item("次条", "https://second.org", source="B")
    report = runner.generate_digest([earlier, later, second])
    prompt = call.call_args.kwargs["messages"][0]["content"]
    assert "2. [B] 次条" in prompt and "超预算" not in prompt
    assert "{{READING_RULES}}" not in prompt and "一段简介" in prompt
    assert "second.org" in report and "出处待核" in report and "excluded.org" not in report


def test_no_eligible_material_skips_model(monkeypatch):
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    runner = engine.FeedRunner(PilgrimConfig().get_feed("gamehub"), Mock())
    runner.ai = Mock()
    assert "Total 0" in runner.generate_digest([])
    runner.ai.chat.completions.create.assert_not_called()


def test_no_extra_requests_for_summary(monkeypatch):
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    runner = engine.FeedRunner(PilgrimConfig().get_feed("gamehub"), Mock())
    response = Mock(status_code=200, text="""<rss xmlns:a="http://www.w3.org/2005/Atom">
        <item><title>RSS 新闻</title><description><![CDATA[<p>摘要</p><script>skip</script>]]></description></item>
        <a:entry><a:title>Atom 新闻</a:title><a:summary>另一个摘要</a:summary></a:entry></rss>""")
    with patch.object(engine.httpx, "AsyncClient") as client:
        get = client.return_value.__aenter__.return_value.get
        get.return_value = response
        items = asyncio.run(runner._fetch_rss(runner.feed.sources[0]))
        get.assert_awaited_once()
    assert [i.summary for i in items] == ["摘要", "另一个摘要"]


def test_real_recipient_body_and_attachment():
    rows = []
    for name in ("Alpha", "Beta"):
        feed = FeedDef({"id": name, "push": {"email": True, "email_to": name+"@example.org"}})
        rows.append((feed, [item(name)], f"## {name}独家\n正文。"))
    with patch.object(engine.smtplib, "SMTP_SSL") as smtp:
        assert engine.send_consolidated_email(rows) == 2
        for sent in smtp.return_value.__enter__.return_value.sendmail.call_args_list:
            _, to, raw = sent.args
            expected = to[0].split("@")[0]
            other = "Beta" if expected == "Alpha" else "Alpha"
            parts = [m.get_payload(decode=True).decode() for m in message_from_string(raw).walk()
                     if not m.is_multipart()]
            assert len(parts) == 2
            assert all(expected+"独家" in p and other+"独家" not in p for p in parts)
