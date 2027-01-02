"""Render the offline sample without a model, a database or any delivery."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pilgrim import engine
from pilgrim.config import PilgrimConfig
from pilgrim.models import ContentItem
from pilgrim.reader import bind_sources

SAMPLE = "2024 年度回望 · 样刊"


def example():
    cfg = PilgrimConfig()
    data = json.loads(Path(__file__).with_name("annual.json").read_text(encoding="utf-8"))
    rows = []
    for key, stories in data.items():
        items = []
        parts = []
        for i, row in enumerate(stories, 1):
            items.append(ContentItem(row["original"], row["url"], row["source"], key))
            parts.extend(["## " + row["title"], row["body"]])
            if row.get("note"):
                parts.append("> " + row["note"])
            parts.append(f"〔{i}〕")
        rows.append((cfg.get_feed(key), items, bind_sources("\n\n".join(parts), items)))
    return rows


def write_example(dest):
    dest.mkdir(parents=True, exist_ok=True)
    rows = example()
    pages = {
        "index.html": engine.build_warm_editorial_html(rows, sample=SAMPLE),
        "mail.html": engine._build_mail_note(rows, sample=SAMPLE),
        "sample.md": f"# Pilgrim Intel · {SAMPLE}\n\n" + "\n\n---\n\n".join(
            f"# {feed.name}\n\n{report}" for feed, _, report in rows) + "\n",
    }
    for name, content in pages.items():
        (dest / name).write_text(content, encoding="utf-8")
    print(dest.resolve() / "index.html")


if __name__ == "__main__":
    write_example(ROOT / "reports" / "example")
