"""YAML-based configuration loader."""
import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Any

# Try to load yaml, fallback gracefully
try:
    import yaml
except ImportError:
    yaml = None

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "feeds.yaml"

_ENV_RE = re.compile(r'\$\{(\w+)\}')

def resolve_env(val: str) -> str:
    """Resolve ${VAR} placeholders in a string.

    变量未设置时解析为**空串**（而不是保留 "${VAR}" 字面量）——否则下游
    会把未解析的占位符当成一个合法的收件人地址，尝试发信后才失败。
    """
    if not isinstance(val, str):
        return val
    def _replace(m):
        return os.environ.get(m.group(1), "")
    return _ENV_RE.sub(_replace, val)


class SourceDef:
    def __init__(self, data: dict):
        self.id: str = data.get("id", "")
        self.name: str = data.get("name", "")
        self.type: str = data.get("type", "rss")
        self.url: str = data.get("url", "")
        self.enabled: bool = data.get("enabled", True)
        self.extra: dict = data.get("extra", {})

    def __repr__(self):
        return f"SourceDef({self.id}:{self.type})"


class FeedDef:
    def __init__(self, data: dict):
        self.id: str = data["id"]
        self.name: str = data.get("name", self.id)
        self.description: str = data.get("description", "")
        self.sources: List[SourceDef] = [SourceDef(s) for s in data.get("sources", [])]
        self.llm_model: str = data.get("llm", {}).get("model", "deepseek-chat")
        self.llm_api_key_env: str = data.get("llm", {}).get("api_key_env", "DEEPSEEK_API_KEY")
        self.llm_api_base: str = data.get("llm", {}).get("api_base", "https://api.deepseek.com")
        self.llm_temperature: float = data.get("llm", {}).get("temperature", 0.8)
        self.llm_max_tokens: int = data.get("llm", {}).get("max_tokens", 4000)
        push = data.get("push", {})
        self.push_email: bool = push.get("email") is True
        self._has_recipient = "email_to" in push
        recipient = push.get("email_to")
        self.push_email_to = resolve_env(recipient).strip() if isinstance(recipient, str) else ""
        if isinstance(recipient, str) and any(not os.getenv(v) for v in _ENV_RE.findall(recipient)):
            self.push_email_to = ""
        # standalone=True：不并入合并邮件，自己单独发一封（用于申论时政素材等独立频道）
        self.push_standalone: bool = data.get("push", {}).get("standalone", False)
        self.prompt_template: str = data.get("prompt_template", "")
        # 正文增强：{article: true, per_source: 6, max_chars: 900}
        # 只对 source.extra.article == true 的源抓正文，否则只拿标题
        self.enrich: dict = data.get("enrich", {})
        self.schedule: str = data.get("schedule", "daily 18:30")
        self.enabled: bool = data.get("enabled", True)
        self.lang: str = data.get("lang", "zh")
        # Custom fetcher module (e.g. "abstract_culture.fetcher" for existing code)
        self.legacy_fetcher: str = data.get("legacy_fetcher", "")


    def email_recipient(self) -> str:
        """Never redirect a missing explicit address to a different inbox."""
        if not self.push_email:
            return ""
        if self._has_recipient:
            return self.push_email_to
        return os.getenv("EMAIL_TO", "").strip()


class PilgrimConfig:
    def __init__(self, path: str = None):
        if path is None:
            path = str(DEFAULT_CONFIG_PATH)
        self.path = path
        self.data: dict = self._load(path)
        self.feeds: List[FeedDef] = [FeedDef(f) for f in self.data.get("feeds", [])]

    def _load(self, path: str) -> dict:
        if yaml:
            with open(path, "r", encoding="utf-8") as f:
                return yaml.safe_load(f) or {}
        # Fallback: parse minimal structure
        return {"feeds": []}

    def get_feed(self, feed_id: str) -> Optional[FeedDef]:
        for f in self.feeds:
            if f.id == feed_id:
                return f
        return None

    def enabled_feeds(self) -> List[FeedDef]:
        return [f for f in self.feeds if f.enabled]


# Global singleton
_config: Optional[PilgrimConfig] = None


def get_config(path: str = None) -> PilgrimConfig:
    global _config
    requested = str(DEFAULT_CONFIG_PATH if path is None else path)
    if _config is None or _config.path != requested:
        _config = PilgrimConfig(requested)
    return _config
