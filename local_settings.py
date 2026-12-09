import json
import os
import re
import tempfile
from pathlib import Path

import budget

DEFAULT_DIR = Path.home() / "Library/Application Support/X Growth Agent"
STATE = Path(os.environ.get("X_GROWTH_DATA", str(DEFAULT_DIR))).expanduser()
DEFAULT_SOURCES = [
    ("OpenAI", "OpenAI", "official"), ("AnthropicAI", "Anthropic", "official"),
    ("GoogleDeepMind", "Google DeepMind", "official"), ("cursor_ai", "Cursor", "official"),
    ("antigravity", "Google Antigravity", "official"), ("ByteDanceSeed_", "字节跳动 Seed", "official"),
    ("huggingface", "Hugging Face", "official"), ("xai", "xAI", "official"),
    ("dotey", "宝玉", "peer"), ("op7418", "归藏", "peer"),
    ("simonw", "Simon Willison", "peer"), ("karpathy", "Andrej Karpathy", "peer"),
    ("swyx", "Swyx", "peer"), ("sama", "Sam Altman", "insider")
]


def private_write(path, value):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=str(path.parent), prefix=".saving-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(value, file, ensure_ascii=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def sources(rows):
    seen, result = set(), []
    if not isinstance(rows, list) or len(rows) > 60:
        raise ValueError("请填写 1 至 60 个信源")
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("信源格式无效")
        handle = str(row.get("handle", "")).strip().lstrip("@")
        kind = row.get("kind")
        if not re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle) or kind not in ("official","insider","peer"):
            raise ValueError("请检查信源账号和类型")
        if handle.lower() in seen:
            raise ValueError("账号重复：" + handle)
        seen.add(handle.lower())
        result.append({"handle":handle,"kind":kind,"name":str(row.get("name") or handle).strip()[:64]})
    if not result:
        raise ValueError("请至少保留一个信源")
    return result


def load():
    config = {"client_id":"","client_secret":"","bearer":"","redirect_uri":"http://127.0.0.1:8877/callback",
              "sources":[dict(handle=h,name=n,kind=k) for h,n,k in DEFAULT_SOURCES],
              "daily_limit":25,"own_limit":10,"cap_mills":budget.MAX_MILLS,"mode":"poll","group_poll":True,"owned_verified":False,
              "enabled":False, "own_enabled":False, "model":"qwen3.5:9b","ai_auto":True}
    if (STATE/"settings.json").exists():
        config.update(json.loads((STATE/"settings.json").read_text()))
    return config


def save(config):
    private_write(STATE/"settings.json",config)
