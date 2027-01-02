"""Shared editorial rules, source binding and offline rendering. No new dependencies."""
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from html import escape
from html.parser import HTMLParser
import math
from pathlib import Path
import re
from urllib.parse import urlsplit

ASSETS = Path(__file__).with_name("reader_assets")
RULES = """本期日期 {{DATE}}。请用简体中文，保留必要的专名和版本号。
只依据下方素材，按读者需要排序，同一事件合并。最多选 6 件，有几件可靠的就写几件。
素材不足可以只写一件，或写“本期暂无足够资料”。没有日期依据时不用“今天”。
直接从最值得读的一篇开始。每篇按以下格式输出，各段间空一行，勿写总标题、分隔线、编号或网址。
## 一句具体的新闻标题（建议 12 至 24 字，写出谁或什么发生了变化）
第一句交代最重要的事实，其后补必要的细节和范围。每篇通常 60 至 130 字。只有标题就只做一句短讯并注明“仅据标题”，不能补写原因、反应、数字或引语。
> 如确实有帮助，另写一句观察，说明读者如何理解这件事、适用限制或仍待确认之处。不重复正文，不将推测当事实；只有标题时省去此段。
〔1〕
最后一行是出处。把示例的 1 换成对应的素材编号，多源并写如 〔2〕〔5〕。只能引用实际支持正文的素材。
可以用 ==短语== 强调一个关键限定条件，每篇最多一次。不要写例行总结、无依据的趋势或重复导语。
"""


class _Excerpt(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        if tag in ("p", "br", "li", "div"):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def excerpt(value, title):
    parser = _Excerpt()
    try:
        parser.feed(value[:12000])
        parser.close()
    except (ValueError, AssertionError):
        return ""
    text = " ".join("".join(parser.parts).split())
    return text[:600] if text != title else ""


def web_url(url):
    """Only a web URL may become a link, including for old database records."""
    url = (url or "").strip()
    if re.search(r'[\s<>"\\\x00-\x1f\x7f]', url):
        return ""
    try:
        parts = urlsplit(url)
        if parts.scheme in ("https", "http") and parts.hostname and not parts.username:
            return url
    except ValueError:
        pass
    return ""


def bind_sources(report, selected):
    """Map citations against the exact post-budget list supplied to the model."""
    def citation(match):
        index = int(match[1])
        if not 1 <= index <= len(selected):
            return "〔出处待核〕"
        item = selected[index - 1]
        name = re.sub(r'[\[\]<>*\x00-\x1f`]', "", item.source or "").strip() or "来源未署名"
        url = web_url(item.url)
        if not url:
            return f"〔{name} · 无原文链接〕"
        url = url.replace("(", "%28").replace(")", "%29")
        return f"[原文 · {name}]({url})"

    # A model-written link cannot replace the URL of a numbered reference.
    report = re.sub(r'\[([^\]\n]+)\]\([^\n)]*\)', r'\1', report)
    # Keep document numbers such as 〔2024〕3号 in the body intact.
    def sources(match):
        refs = re.sub(r'〔(\d+)〕', citation, match[0].strip())
        return ("" if match.start() == 0 or match.string[match.start()-1] == "\n" else "\n\n") + refs

    stories = re.split(r'(?m)(?=^##[ \t]+\S)', report)
    for idx, part in enumerate(stories):
        text, n = re.subn(r'(?m)(?:[ \t]*〔\d{1,6}〕)+[ \t]*$', sources, part.rstrip())
        if not n and part.startswith("## "):
            text += "\n\n〔出处待核〕"
        stories[idx] = text.strip()
    return "\n\n".join(filter(None, stories))


@lru_cache(maxsize=4)
def _asset(name):
    return (ASSETS / name).read_text(encoding="utf-8")


def _plain(text):
    text = re.sub(r'\[原文 · [^\]]*\]\([^)]+\)', '', text)
    text = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', text)
    return re.sub(r'\*\*?|==|`|</?u>|^\s*(?:#{1,6}|>|[-•]|\d+[.、)])\s*', '', text).strip()


def _short(text, limit):
    return text[:limit].rstrip("，。；：、 ") + "…" if len(text) > limit else text


@dataclass
class Section:
    name: str
    items: list
    report: str

    @property
    def list_only(self):
        return not self.report.strip() or bool(re.match(
            r'^# .*?\n+Total \d+ items\b', self.report.strip()))

    def preview(self):
        if self.list_only:
            return (self.items[0].title, "本期提供来源清单，可直接查看原文。") if self.items else ("本期暂无条目", "")
        lines = [s.strip() for s in self.report.splitlines() if s.strip()]
        lines = [s for s in lines if not s.startswith(('# ', '---', '>')) and _plain(s)]
        if not lines:
            lines = [self.report.strip().splitlines()[0]]
        title = _plain(lines[0])
        body = ""
        if (lines[0].startswith('#') and len(lines) > 1 and not lines[1].startswith('#')
                and not lines[1].startswith("〔出处待核")):
            body = _plain(lines[1])
        if not body and len(title) > 36:
            title, body = title[:36] + "…", ""
        return title, body

    def count_text(self):
        if self.list_only:
            return " ".join(it.title for it in self.items)
        return " ".join(_plain(s) for s in self.report.splitlines())


def _link(item):
    title = escape(item.title or "未命名条目")
    url = web_url(item.url)
    if not url:
        return title
    return (f'<a href="{escape(url)}" rel="noreferrer noopener" target="_blank">'
            f'{title}<span aria-hidden="true"> ↗</span></a>')


def _sources(section):
    if not section.items:
        return ""
    rows = "".join(f'<li><span>{escape(it.source or "未署名")}</span><div>{_link(it)}</div></li>'
                   for it in section.items)
    opened = ' open' if section.list_only else ''
    return (f'<details class="sources"{opened}><summary>本栏素材 <span>共 {len(section.items)} 条</span>'
            f'</summary><ul>{rows}</ul></details>')


def _balanced(match):
    # Keep short Chinese title clauses together, including on a narrow screen.
    return '<span class="clause">' + match[1] + '</span><span class="clause">' + match[2] + '</span>'


def _story_html(md, render):
    """Use each ## as a story boundary. Older free-form Markdown stays readable."""
    chunks = re.split(r'(?m)(?=^##[ \t]+\S)', md)
    out = []
    for chunk in chunks:
        if not chunk.strip():
            continue
        html = render(chunk.strip())
        if chunk.startswith("## "):
            html = html.replace("<h4 class='digest-h'>", '<h3 class="headline">', 1).replace("</h4>", "</h3>", 1)
            html = re.sub(r'(?<=class="headline">)([^<，]{3,12}，)([^<，]{3,13})(?=</h3>)', _balanced, html)
        html = re.sub(r'<p>(?=(?:<a [^>]*>原文 · |〔出处待核〕|〔[^〕]+ · 无原文链接〕))',
                      '<p class="byline">', html)
        if 'class="byline"' in html:
            html = html.replace('<blockquote class="digest-quote">',
                                '<blockquote class="digest-quote"><b>观察</b>')
        out.append(f'<article>{html}</article>')
    return "".join(out)


def _channel(section, n, render):
    if section.list_only:
        content = ("本期仅提供来源清单，请查阅下方条目。" if section.items else "本期暂无条目。")
        content = f'<p>{content}</p>'
    else:
        content = _story_html(section.report, render)
    return f'''<section class="channel" id="feed-{n}" tabindex="-1" aria-labelledby="title-{n}">
      <h2 id="title-{n}"><span class="no">{n:02}</span><span class="rule"></span>{escape(section.name)}</h2>
      <div class="digest">{content}</div>
      <div class="end">{_sources(section)}<a href="#top" class="return">返回页首 ↑</a></div>
    </section>'''


def _index(sections):
    rows = []
    for n, section in enumerate(sections, 1):
        title, _ = section.preview()
        rows.append(f'''<a href="#feed-{n}"><span class="index-num">{n:02}</span>
        <span class="index-name">{escape(section.name)}</span><span class="arr" aria-hidden="true">↘</span>
        <span class="teaser">{escape(_short(title, 38))}</span></a>''')
    return "".join(rows)


def _stats(sections):
    count = sum(len(s.items) for s in sections)
    chars = sum(len(re.sub(r'\s+', '', s.count_text())) for s in sections)
    mins = math.ceil(chars / 320)
    stats = [f'{len(sections)} 个频道']
    stats.append(f'{count} 条素材')
    if mins:
        stats.append(f'约 {mins} 分钟读完')
    return stats


def _edition(now, sample):
    if sample:
        return sample
    return f'{now.year} 年 {now.month} 月 {now.day} 日　星期{"一二三四五六日"[now.weekday()]}'


def page(sections, render, *, sample=""):
    now = datetime.now()
    edition = escape(_edition(now, sample))
    stats = "".join(f'<span>{s}</span>' for s in _stats(sections))
    body = "".join(_channel(s, n, render) for n, s in enumerate(sections, 1))
    body = body or '<p>本期暂无可展示的频道。</p>'
    guide = f'''<nav aria-label="本期导读"><h2><span aria-hidden="true"></span>本期导读</h2>
      <div class="links">{_index(sections)}</div></nav>''' if sections else ""
    credit = "历史资料选编 · 阅读样刊" if sample else f"生成于 {now:%H:%M} · 自动汇编"
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>Pilgrim Intel · {edition}</title>
<style>{_asset("reader.css")}</style></head>
<body id="top">
<a class="skip" href="#main">跳至正文</a>
<input type="checkbox" class="pref" id="large" aria-label="放大正文字号">
<input type="checkbox" class="pref" id="night" aria-label="夜间阅读">
<div class="paper"><div class="wrap">
<header>
  <div class="utility"><div class="issue">
    <svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round">
    <path d="M2 16h20M5 20h14M6 16a6 6 0 0 1 12 0M12 3v3M3 7l2 2M21 7l-2 2M1.5 12l1 .3M22.5 12l-1 .3"/></svg>
    <b>每日简报</b><span>{edition}</span></div>
    <div class="prefs">
      <label for="large" title="切换正文字号"><span>A</span>A</label>
      <label for="night" title="切换日间或夜间模式">
      <svg width="19" height="19" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M20.8 14A9.2 9.2 0 0 1 10 3.2 9.2 9.2 0 1 0 20.8 14Z"/></svg>
      </label>
    </div>
  </div>
  <div class="mast">
    <div class="cover">{_asset("landscape.svg")}</div>
    <h1>Pilgrim <em>Intel</em></h1>
    <div class="stats">{stats}</div>
  </div>
</header>
<div class="columns">
{guide}
<main id="main" tabindex="-1">{body}</main>
</div>
<footer><span>Pilgrim <em>Intel</em>　·　{credit}</span><span>摘要供参考，引用请核对原文。</span></footer>
</div></div>
</body></html>'''


def _lede(text):
    if len(text) <= 112:
        return text
    sentences = re.split(r'(?<=[。！？])', text)
    if len(sentences[0]) <= 112:
        return sentences[0]
    return _short(text, 112)


def note(sections, *, sample=""):
    """Email-safe text preview. No external assets and no new delivery path."""
    now = datetime.now()
    edition = escape(_edition(now, sample))
    rows = []
    for n, section in enumerate(sections, 1):
        title, intro = section.preview()
        lede = f'<div style="font-size:15px;color:#494740;line-height:1.8;margin-top:6px">{escape(_lede(intro))}</div>' if intro else ""
        rows.append(f'''<div style="border-bottom:1px solid #ded8cd;padding:18px 0">
        <div style="color:#9f3c1e;font-size:13px;font-weight:bold">{n:02}　{escape(section.name)}</div>
        <div style="font-family:Georgia,SimSun,serif;font-size:20px;font-weight:bold;line-height:1.45;margin-top:5px">{escape(_short(title, 48))}</div>{lede}</div>''')
    attachment = "index.html" if sample else f"Pilgrim-Intel-{now:%Y-%m-%d}.html"
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Pilgrim Intel · {edition}</title></head>
<body style="margin:0;background:#f9f6ed;color:#262822;font-family:Arial,'Microsoft YaHei',sans-serif">
<div style="max-width:590px;margin:auto;padding:24px 20px;overflow-wrap:anywhere">
<div style="font-size:14px;color:#6a6057">每日简报　·　{edition}</div>
<h1 style="font:bold 40px Georgia,serif;margin:14px 0">Pilgrim <i style="color:#a73c1d">Intel</i></h1>
<div style="font-size:13px;line-height:1.8;color:#5a574f;border-bottom:3px double #383a33;padding-bottom:14px">{'　·　'.join(_stats(sections))}</div>
{''.join(rows)}
<p style="font-size:15px;line-height:1.8">用浏览器打开{'同目录下的' if sample else '附件'} <b>{attachment}</b>，阅读全文，查看出处。</p>
<p style="font-size:13px;color:#635e54">Pilgrim Intel　·　摘要供参考，引用请核对原文。</p>
</div></body></html>'''
