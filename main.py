"""用法：python main.py data/sample_note.txt"""
import sys
from pathlib import Path

from app.core.config import load_settings
from app.core.prompts import load_prompt
from app.providers.deepseek import DeepSeekProvider
from app.workflows.extraction import run

LABELS = {"verified": "[通过]", "review": "[复核]", "not_found": "[无依据]"}


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    path = sys.argv[1] if len(sys.argv) > 1 else "data/sample_note.txt"
    note = Path(path).read_text(encoding="utf-8")

    provider = DeepSeekProvider(load_settings())
    for checked in run(provider, note, load_prompt("extraction_zh_v1")).items:
        item = checked.item
        print(f"{LABELS[checked.verdict]} {item.category} | {item.name} {item.detail} | {item.status}")
        print(f"      依据：{item.evidence}")


if __name__ == "__main__":
    main()
