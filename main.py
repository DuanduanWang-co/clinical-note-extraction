"""Usage: python main.py data/sample_note.txt"""
import argparse
import sys
from pathlib import Path

from app.core.config import load_settings
from app.core.prompts import CURRENT, load_prompts
from app.providers.chat import ChatProvider
from app.workflows.extraction import run_agent

LABELS = {"verified": "[verified]", "review": "[review]", "not_found": "[no evidence]"}


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("path", nargs="?", default="data/sample_note.txt")
    parser.add_argument("--recall", action="store_true",
                        help="ask for missed items (off by default; always sent to review)")
    settings = load_settings()
    parser.add_argument("--model", choices=[model.id for model in settings.models], default="deepseek")
    args = parser.parse_args()
    note = Path(args.path).read_text(encoding="utf-8")

    provider = ChatProvider(settings.model(args.model), settings)
    prompts = load_prompts(*CURRENT)
    result = run_agent(provider, note, prompts, args.recall)
    for checked in result.items:
        item = checked.item
        label = "[recalled]" if checked.origin == "recall" else LABELS[checked.verdict]
        print(f"{label} {item.category} | {item.name} {item.detail} | {item.status}")
        print(f"      evidence: {item.evidence}")
    for checked in result.dropped:
        print(f"[dropped] {checked.item.name}: no evidence in the note")
    for notice in result.notices:
        print(f"[notice] {notice}")
    pending = sum(checked.needs_review for checked in result.items)
    print(f"\n{len(result.items)} items, {pending} to review; {result.calls} model calls")
    print("Result: human review needed" if result.needs_review
          else "Result: all items passed the automatic check")


if __name__ == "__main__":
    main()
