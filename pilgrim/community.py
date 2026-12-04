"""社区搜索工具 — 按关键词跨平台查游戏讨论/资讯。

来源：原 GameHub 仓库的多平台客户端，裁剪成无依赖的单文件工具
（不依赖 FastAPI / Celery / Postgres，只用 httpx）。

用法：
    python run.py community "GTA6"
    python run.py community "生化危机" --limit 10 --json

各平台现状（2026-12 实测）：
    小黑盒  可用，但只有首页资讯流（按关键词客户端过滤），不是全站搜索
    B站     可用，搜索接口无需登录
    TapTap   可用，只能拿到游戏条目（名字/评分），没有帖子正文
    NGA     不可用，Cloudflare 防护 + 旧 API 失效，保留占位不报错
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, Dict, List

import httpx

UA_PC = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
UA_XHH = ("Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
          "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 xiaoheihe/5.0.0")


def _clean(s: str) -> str:
    """去掉 B 站搜索返回里的 <em> 高亮标签和多余空白。"""
    return re.sub(r"<[^>]+>", "", s or "").strip()


def _ts(v: Any) -> str:
    try:
        return datetime.fromtimestamp(int(v)).strftime("%Y-%m-%d")
    except Exception:
        return ""


def search_xiaoheihe(keyword: str, limit: int = 10) -> List[Dict]:
    """小黑盒首页资讯流里按关键词过滤。

    这个接口没有全站搜索（搜索接口要 hkey 签名），只能过滤当日首页流。
    关键词没命中时回退成「今日热帖」，否则多数关键词都会返回空、工具就没用了。
    """
    out: List[Dict] = []
    headers = {"User-Agent": UA_XHH, "Referer": "https://www.xiaoheihe.cn/",
               "Accept": "application/json, text/plain, */*"}
    try:
        with httpx.Client(timeout=15, follow_redirects=True, headers=headers) as c:
            r = c.get("https://api.xiaoheihe.cn/bbs/web/home")
            if r.status_code != 200:
                return out
            links = ((r.json().get("result") or {}).get("links")) or []
        kw = keyword.lower()
        matched, fallback = [], []
        for it in links:
            title = (it.get("title") or "").strip()
            if not title:
                continue
            topic = ((it.get("topic") or {}).get("name") or "").strip()
            row = {
                "platform": "小黑盒",
                "title": title,
                "url": f"https://www.xiaoheihe.cn/app/bbs/post/{it.get('linkid')}",
                "heat": f"{it.get('click') or 0} 浏览 / {it.get('comment_num') or 0} 评论",
                "date": _ts(it.get("timestamp")),
                "extra": topic,
            }
            if kw in (title + " " + topic).lower():
                matched.append(row)
            fallback.append(row)
        if matched:
            out = matched
        else:
            out = [dict(r, extra=(r["extra"] + " · 今日热帖").strip(" ·"),
                        fallback=True) for r in fallback]
    except Exception:
        pass
    return out[:limit]


def search_bilibili(keyword: str, limit: int = 10) -> List[Dict]:
    """B 站视频搜索（接口无需登录）。"""
    out: List[Dict] = []
    url = ("https://api.bilibili.com/x/web-interface/search/type"
           f"?search_type=video&keyword={httpx.QueryParams({'k': keyword})['k']}&page=1")
    try:
        with httpx.Client(timeout=15, follow_redirects=True,
                          headers={"User-Agent": UA_PC,
                                   "Referer": "https://www.bilibili.com/"}) as c:
            data = c.get(url).json()
        for it in (data.get("data") or {}).get("result") or []:
            out.append({
                "platform": "B站",
                "title": _clean(it.get("title")),
                "url": it.get("arcurl") or f"https://www.bilibili.com/video/{it.get('bvid','')}",
                "heat": f"{it.get('play') or 0} 播放 / {it.get('danmaku') or 0} 弹幕",
                "date": _ts(it.get("pubdate")),
                "extra": it.get("author") or "",
            })
            if len(out) >= limit:
                break
    except Exception:
        pass
    return out


def search_taptap(keyword: str, limit: int = 10) -> List[Dict]:
    """TapTap 搜索页（2026-12 实测已失效）。

    改版后搜索结果是纯前端渲染，HTML 里既没有 /app/ 链接也没有 __NEXT_DATA__，
    静态请求拿不到任何条目。要恢复得走 Playwright 渲染，代价大于收益，先留占位。
    """
    return []


def search_nga(keyword: str, limit: int = 10) -> List[Dict]:
    """NGA 目前抓不了：Cloudflare 防护 + 旧接口全部失效。保留占位，不抛异常。"""
    return []


SOURCES = [
    ("小黑盒", search_xiaoheihe),
    ("B站", search_bilibili),
    ("TapTap", search_taptap),
    ("NGA", search_nga),
]

UNAVAILABLE_NOTE = {
    "TapTap": "（已失效：搜索页改纯前端渲染）",
    "NGA": "（已失效：Cloudflare 防护 + 旧接口下线）",
}


def search_all(keyword: str, limit: int = 10) -> Dict[str, List[Dict]]:
    """并发查所有平台，返回 {平台: [结果]}。单源失败不影响其他。"""
    from concurrent.futures import ThreadPoolExecutor

    def run(item):
        name, fn = item
        try:
            return name, fn(keyword, limit)
        except Exception:
            return name, []

    with ThreadPoolExecutor(max_workers=len(SOURCES)) as ex:
        rows = list(ex.map(run, SOURCES))
    return {name: res for name, res in rows}


def format_report(keyword: str, data: Dict[str, List[Dict]]) -> str:
    total = sum(len(v) for v in data.values())
    lines = [f"🔎 「{keyword}」· {total} 条", ""]
    for name, rows in data.items():
        if not rows:
            note = UNAVAILABLE_NOTE.get(name, "（无匹配）")
            lines.append(f"── {name} {note}")
            continue
        tag = "（关键词未命中，以下是今日热帖）" if any(r.get("fallback") for r in rows) else ""
        lines.append(f"── {name} · {len(rows)} 条{tag}")
        for r in rows:
            meta = " | ".join(x for x in (r.get("heat"), r.get("date"),
                                          r.get("extra")) if x)
            lines.append(f"  · {r['title'][:60]}")
            if meta:
                lines.append(f"    {meta}")
            lines.append(f"    {r['url']}")
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    kw = sys.argv[1] if len(sys.argv) > 1 else "GTA6"
    print(format_report(kw, search_all(kw)))
