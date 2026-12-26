"""读取 configs/prompts/ 下的提示词。

评测缓存按版本号命名，所以已有版本不要改内容，要改就新建一个版本。
"""
from app.core.config import ROOT

PROMPTS = ROOT / "configs" / "prompts"


def load_prompt(name: str) -> str:
    return (PROMPTS / f"{name}.md").read_text(encoding="utf-8").removesuffix("\n")
