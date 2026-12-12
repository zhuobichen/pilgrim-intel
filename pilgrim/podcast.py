"""每日新闻播报 — 把当天日报改写成 30 分钟口播稿，合成 mp3 并可选发邮件。

参考实现：zhaowen-cli/audio-brief（weflow 的公众号音频简报），做法一致：
    读当天日报 → 按板块写口播稿（qwen-flash 逐段写）→ edge-tts 合成 → ffmpeg 拼接

与 audio-brief 的差异：那边的输入是公众号全文、主题是 AI 深度；这边是 Pilgrim 的
四板块新闻，口播风格更接近「新闻联播」，所以要更短更直、按板块切。

用法：
    python run.py podcast                    # 今天，合成 + 发邮件
    python run.py podcast --date 2026-12-11  # 指定日期
    python run.py podcast --no-tts --no-mail # 只出稿子
"""
from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
REPORTS = HERE / "reports"

VOICE = "zh-CN-YunyangNeural"   # 男声，新闻播报感
RATE = "-8%"                    # 略慢，适合通勤听
CHARS_PER_MIN = 292             # 偏慢语速下的字数基准（沿用 audio-brief 实测值）
TARGET_MIN = 30
TOTAL_CHARS = CHARS_PER_MIN * TARGET_MIN     # ≈ 8760 字

# 按板块分配字数：开场/结尾固定，正文按权重分
SEGMENTS = [
    ("abstract-culture", "国内社会", 0.26),
    ("trendradar", "国际新闻", 0.26),
    ("gamehub", "游戏", 0.22),
    ("horizon", "科技", 0.22),
]
OPENING_CHARS = 320
CLOSING_CHARS = 220


def log(msg: str) -> None:
    print(msg, flush=True)


def _load_env() -> None:
    """直接 `python -m pilgrim.podcast` 时不会经过 run.py，得自己读 .env。"""
    env = HERE / ".env"
    if not env.exists():
        return
    for ln in env.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#") and "=" in ln:
            k, v = ln.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env()


# ---------------------------------------------------------------- 素材

def load_reports(date: str) -> dict:
    """从 SQLite 取当天各板块的 AI 日报正文。"""
    import sqlite3
    db = HERE / "data" / "pilgrim.db"
    conn = sqlite3.connect(db)
    out = {}
    for fid, _, _ in SEGMENTS:
        row = conn.execute(
            "select ai_report from feed_runs where feed_id=? and started_at like ? "
            "and ai_report is not null order by id desc limit 1",
            (fid, date + "%")).fetchone()
        if row and row[0] and len(row[0]) > 200:
            out[fid] = row[0]
    conn.close()
    return out


def strip_markdown(text: str) -> str:
    """去掉 Markdown 标记，只留可读文字，减少模型被格式带跑。"""
    t = re.sub(r"^#{1,6}\s*", "", text, flags=re.M)
    t = re.sub(r"\*\*(.+?)\*\*", r"\1", t)
    t = re.sub(r"\*(.+?)\*", r"\1", t)
    t = re.sub(r"^>\s?", "", t, flags=re.M)
    t = re.sub(r"^-{3,}$", "", t, flags=re.M)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


# ---------------------------------------------------------------- 写稿

WRITE_PROMPT = """你是电台早间新闻的撰稿人。把下面这段 {board} 素材，改写成可以直接念出来的口播稿。

要求：
- 只说人话：短句，口语，不用书面连接词，不用「据悉」「综上」这类
- 不要 Markdown、不要标题符号、不要括号注释、不要序号
- 数字要念得出来：「3.8 万」写成「三万八千」，「12.4%」写成「百分之十二点四」
- 人名、公司名、游戏名保留原名；英文缩写可以直接念字母
- 每条新闻讲清楚：谁、做了什么、为什么值得知道，一句带过背景，不要展开分析
- 按重要程度排，最重要的放前面；共约 {chars} 字
- 结尾不要总结、不要说「以上就是」——下一段会接上

素材：
{text}
"""

OPENING_PROMPT = """你在写电台新闻播报的开场白。今天是 {date_cn}。

下面是今天四个板块的真实内容摘要（只许用这些，不许编别的新闻）：
{headlines}

请写一段开场白，约 {chars} 字。

要求：
- 第一句就报出日期「{date_cn}」，一个字都不能改
- 用上面摘要里真实发生的事，各板块点一两条，不要编造
- 口语，像跟人说话；不要「欢迎收听」之类超过一句，不要自我介绍
- 不要 Markdown、不要括号、数字写成中文读法
"""

CLOSING_PROMPT = """你是电台新闻播报的收尾撰稿人。写一段收尾（约 {chars} 字）。

要求：
- 口语，简短，不要总结全文，不要「感谢收听」套话堆砌
- 顺着今天的内容说一句感受或提醒，然后自然结束
- 不要 Markdown、不要括号

今天的内容板块：{boards}
"""


def _chat(prompt: str, max_tokens: int = 3000) -> str:
    """调 qwen-flash 写一段稿子。"""
    from openai import OpenAI
    key = os.getenv("DASHSCOPE_API_KEY", "")
    if not key:
        raise RuntimeError("缺少 DASHSCOPE_API_KEY")
    client = OpenAI(api_key=key,
                    base_url="https://dashscope.aliyuncs.com/compatible-mode/v1")
    r = client.chat.completions.create(
        model="qwen-flash",
        messages=[{"role": "user", "content": prompt}],
        temperature=0.6, max_tokens=max_tokens)
    return (r.choices[0].message.content or "").strip()


def clean_script(text: str) -> str:
    """清掉 Markdown，并把「一句一行」的短句合并成连续段落。

    TTS 只认标点不认换行；模型常把结尾写成一句一行的排比句，
    不合并的话合成的音频会在每句中间塞长停顿，听着很碎。
    """
    t = re.sub(r"^#{1,6}\s*", "", text, flags=re.M)
    t = re.sub(r"\*\*(.+?)\*\*", r"\1", t)
    t = re.sub(r"^[-*•]\s+", "", t, flags=re.M)
    lines = [ln.strip() for ln in t.split("\n") if ln.strip()]
    out = ""
    for ln in lines:
        if out and not out.endswith(("。", "！", "？", "，", "；", "：", "、", "…")):
            out += "。"
        out += ln
    return out.strip()


def _headlines(report: str, n: int = 4, width: int = 90) -> list[str]:
    """从日报正文里抽几条要点，给开场白当真实素材（防止模型凭空编新闻）。"""
    text = strip_markdown(report)
    out = []
    for ln in text.split("\n"):
        ln = ln.strip()
        # 跳过标题行：太短、以 emoji/符号开头、或整行就是板块名
        if len(ln) < 40:
            continue
        if not re.match(r"^[\u4e00-\u9fff]", ln):
            continue
        if re.match(r"^(国际新闻简报|游戏日报|今日社会文化观察日报|科技日报)", ln):
            continue
        ln = re.sub(r"^\d+[.、)]\s*", "", ln)
        out.append(ln[:width])
        if len(out) >= n:
            break
    return out


_DATE_CN = ["〇", "一", "二", "三", "四", "五", "六", "七", "八", "九"]


def _date_cn(d: str) -> str:
    """2026-12-11 → 二〇二六年十二月十一日"""
    y, m, dd = d.split("-")
    yy = "".join(_DATE_CN[int(c)] for c in y)
    mm = int(m)
    day = int(dd)
    return f"{yy}年{'十' if mm == 10 else '十' + _DATE_CN[mm - 10] if mm > 10 else _DATE_CN[mm]}月" \
           f"{'十' if day == 10 else '十' + _DATE_CN[day - 10] if day > 10 else _DATE_CN[day]}日"


def build_script(reports: dict, date: str = "") -> list[tuple[str, str]]:
    """返回 [(段名, 口播稿)]，按播出顺序。"""
    boards = "、".join(label for fid, label, _ in SEGMENTS if fid in reports)
    date = date or datetime.now().strftime("%Y-%m-%d")
    parts: list[tuple[str, str]] = []

    # 开场：给真实素材，否则模型会凭空编当天新闻
    heads = []
    for fid, label, _ in SEGMENTS:
        if fid not in reports:
            continue
        items = _headlines(reports[fid])
        if items:
            heads.append(f"【{label}】" + " / ".join(items))
    log("  写开场…")
    parts.append(("开场", clean_script(_chat(
        OPENING_PROMPT.format(chars=OPENING_CHARS, date_cn=_date_cn(date),
                              headlines="\n".join(heads)), 600))))

    for fid, label, weight in SEGMENTS:
        if fid not in reports:
            continue
        chars = int(TOTAL_CHARS * weight)
        log(f"  写「{label}」段（目标 {chars} 字）…")
        body = strip_markdown(reports[fid])[:9000]
        text = clean_script(_chat(
            WRITE_PROMPT.format(board=label, chars=chars, text=body),
            max_tokens=4000))
        parts.append((label, text))

    log("  写收尾…")
    parts.append(("收尾", clean_script(
        _chat(CLOSING_PROMPT.format(chars=CLOSING_CHARS, boards=boards), 500))))
    return parts


# ---------------------------------------------------------------- 合成

def _ffmpeg() -> str:
    """优先用系统 ffmpeg，没有就用 imageio-ffmpeg 自带的。"""
    import shutil
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


async def _synth_one(text: str, out: Path) -> None:
    import edge_tts
    await edge_tts.Communicate(text, VOICE, rate=RATE).save(str(out))


def synth_parts(parts: list[tuple[str, str]], workdir: Path) -> list[Path]:
    """逐段合成 mp3（edge-tts 单次文本过长会断，分段最稳）。"""
    files = []
    for i, (name, text) in enumerate(parts, 1):
        # 单段太长就再切，按句号切，每块 ≤ 1600 字
        chunks = _split_text(text, 1600)
        for j, chunk in enumerate(chunks, 1):
            out = workdir / f"{i:02d}-{j:02d}.mp3"
            log(f"  合成 {name} {j}/{len(chunks)}（{len(chunk)} 字）…")
            asyncio.run(_synth_one(chunk, out))
            files.append(out)
    return files


def _split_text(text: str, limit: int) -> list[str]:
    if len(text) <= limit:
        return [text]
    out, buf = [], ""
    for sent in re.split(r"(?<=[。！？!?])", text):
        if len(buf) + len(sent) > limit and buf:
            out.append(buf)
            buf = sent
        else:
            buf += sent
    if buf.strip():
        out.append(buf)
    return out


def concat_mp3(files: list[Path], out: Path) -> None:
    """用 ffmpeg concat demuxer 拼接，参数一致时可直接 copy。"""
    if len(files) == 1:
        files[0].replace(out)
        return
    lst = out.parent / "_concat.txt"
    lst.write_text("".join(f"file '{f.as_posix()}'\n" for f in files), encoding="utf-8")
    cmd = [_ffmpeg(), "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
           "-c", "copy", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not out.exists():
        raise RuntimeError(f"拼接失败: {r.stderr[-400:]}")
    lst.unlink(missing_ok=True)


def duration(path: Path) -> float:
    try:
        r = subprocess.run([_ffmpeg(), "-i", str(path), "-f", "null", "-"],
                           capture_output=True, text=True)
        m = re.search(r"time=(\d+):(\d+):(\d+\.\d+)", r.stderr)
        if m:
            h, mi, s = m.groups()
            return int(h) * 3600 + int(mi) * 60 + float(s)
    except Exception:
        pass
    return 0.0


# ---------------------------------------------------------------- 输出

def send_mail(mp3: Path, script: Path, minutes: float, date: str) -> None:
    """把 mp3 + 文字稿发到邮箱（复用 .env 里的 SMTP 配置）。"""
    import smtplib
    from email.mime.application import MIMEApplication
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from email.utils import formataddr

    to_addr = os.getenv("EMAIL_TO", "")
    user = os.getenv("EMAIL_USER", "")
    if not to_addr or not user:
        log("  ! 未配置 EMAIL_TO/EMAIL_USER，跳过发信")
        return
    mime = MIMEMultipart()
    mime["Subject"] = f"Pilgrim 播报 {date}"
    mime["From"] = formataddr(("Pilgrim Intel", user))
    mime["To"] = to_addr
    size_mb = mp3.stat().st_size / 1024 / 1024
    mime.attach(MIMEText(
        f"<div style='font-family:-apple-system,PingFang SC,sans-serif;color:#1a1714'>"
        f"<p>今天这期播报约 <b>{minutes:.0f} 分钟</b>（{size_mb:.1f} MB）。</p>"
        f"<p style='color:#8a8175;font-size:13px'>附 mp3 与文字稿。"
        f"晨跑、通勤路上听。</p></div>", "html", "utf-8"))
    for path, sub, name in ((mp3, "mpeg", mp3.name), (script, "plain", script.name)):
        part = MIMEApplication(path.read_bytes(), _subtype=sub)
        part.add_header("Content-Disposition", "attachment",
                        filename=("utf-8", "", name))
        mime.attach(part)
    with smtplib.SMTP_SSL(os.getenv("EMAIL_HOST", "smtp.qq.com"),
                          int(os.getenv("EMAIL_PORT", "465")), timeout=120) as s:
        s.login(user, os.getenv("EMAIL_PASSWORD", ""))
        s.sendmail(user, [to_addr], mime.as_string())
    log(f"  已发送 -> {to_addr}")


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    date = datetime.now().strftime("%Y-%m-%d")
    if "--date" in argv:
        date = argv[argv.index("--date") + 1]
    no_tts = "--no-tts" in argv
    no_mail = "--no-mail" in argv

    log(f"Pilgrim 播报 · {date}")
    reports = load_reports(date)
    if not reports:
        log(f"! {date} 没有可用的日报（DB 里没有 ai_report）")
        return 1
    log("  素材：" + "、".join(f"{k}({len(v)}字)" for k, v in reports.items()))

    parts = build_script(reports, date)
    total_chars = sum(len(t) for _, t in parts)
    log(f"  稿子完成：{len(parts)} 段，{total_chars} 字 ≈ {total_chars / CHARS_PER_MIN:.0f} 分钟")

    REPORTS.mkdir(exist_ok=True)
    txt = REPORTS / f"podcast-{date}.txt"
    txt.write_text("\n\n".join(f"【{n}】\n{t}" for n, t in parts), encoding="utf-8")
    log(f"  文字稿：{txt}")

    if no_tts:
        return 0

    with tempfile.TemporaryDirectory() as td:
        workdir = Path(td)
        files = synth_parts(parts, workdir)
        mp3 = REPORTS / f"podcast-{date}.mp3"
        concat_mp3(files, mp3)
    secs = duration(mp3)
    log(f"  音频：{mp3}（{secs / 60:.1f} 分钟，{mp3.stat().st_size / 1024 / 1024:.1f} MB）")

    if not no_mail:
        send_mail(mp3, txt, secs / 60, date)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
