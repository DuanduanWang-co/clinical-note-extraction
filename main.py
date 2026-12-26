"""用法：python main.py data/sample_note.txt"""
import sys
from pathlib import Path

from app.extract import extract
from app.verify import verify

LABELS = {"verified": "[通过]", "review": "[复核]", "not_found": "[无依据]"}


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    path = sys.argv[1] if len(sys.argv) > 1 else "data/sample_note.txt"
    note = Path(path).read_text(encoding="utf-8")

    for item in extract(note).items:
        label = LABELS[verify(item, note)]
        print(f"{label} {item.category} | {item.name} {item.detail} | {item.status}")
        print(f"      依据：{item.evidence}")


if __name__ == "__main__":
    main()
