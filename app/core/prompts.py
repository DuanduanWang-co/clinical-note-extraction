"""读取 configs/prompts/ 下的提示词。

评测缓存按版本号命名，所以已有版本不要改内容，要改就新建一个版本。
"""
from dataclasses import dataclass

from app.core.config import ROOT

PROMPTS = ROOT / "configs" / "prompts"
# 各语言当前使用的版本：抽取、补漏、修正
CURRENT = {
    "zh": ("extraction_zh_v1", "recall_zh_v2", "revise_zh_v2"),
    "en": ("extraction_en_v2", "recall_en_v2", "revise_en_v2"),
}


@dataclass(frozen=True)
class Prompts:
    extract: str  # 系统提示词，三种提问共用，保证规则一致
    recall: str   # 补漏的提问模板，含 {note} 和 {items}
    revise: str   # 修正的提问模板，含 {note} 和 {items}


def load_prompt(name: str) -> str:
    return (PROMPTS / f"{name}.md").read_text(encoding="utf-8").removesuffix("\n")


def load_prompts(extraction: str, recall: str, revise: str) -> Prompts:
    return Prompts(load_prompt(extraction), load_prompt(recall), load_prompt(revise))
