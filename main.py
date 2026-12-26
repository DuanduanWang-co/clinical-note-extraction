"""用法：python main.py data/sample_note.txt"""
import sys
from pathlib import Path

from app.core.config import load_settings
from app.core.prompts import load_prompts
from app.providers.deepseek import DeepSeekProvider
from app.workflows.extraction import run_agent

LABELS = {"verified": "[通过]", "review": "[复核]", "not_found": "[无依据]"}


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    path = sys.argv[1] if len(sys.argv) > 1 else "data/sample_note.txt"
    note = Path(path).read_text(encoding="utf-8")

    provider = DeepSeekProvider(load_settings())
    prompts = load_prompts("extraction_zh_v1", "recall_zh_v1", "revise_zh_v1")
    result = run_agent(provider, note, prompts)
    for checked in result.items:
        item = checked.item
        print(f"{LABELS[checked.verdict]} {item.category} | {item.name} {item.detail} | {item.status}")
        print(f"      依据：{item.evidence}")
    for checked in result.dropped:
        print(f"[已删除] {checked.item.name}：原文中找不到依据")
    for notice in result.notices:
        print(f"[注意] {notice}")
    pending = sum(checked.needs_review for checked in result.items)
    print(f"\n共 {len(result.items)} 条，待人工复核 {pending} 条；调用模型 {result.calls} 次")
    print("结论：需要人工复核" if result.needs_review else "结论：全部通过自动核查")


if __name__ == "__main__":
    main()
