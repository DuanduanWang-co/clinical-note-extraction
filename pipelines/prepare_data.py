"""准备评测数据：读取 → 校验 → 转换 → 写入 JSONL。

用法：python -m pipelines.prepare_data

只要有一条错误就不写任何文件，避免用有问题的标注算指标。
"""
import argparse
import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

SOURCE = Path("data/external/maccrobat")
PROCESSED = Path("data/processed")
SPLIT_SIZES = {"dev": 20, "test": 50}

CATEGORIES = {
    "Disease_disorder": "problem",
    "Medication": "medication",
    "Sign_symptom": "problem",
}
# 检查和化验：数据集有标注，但不属于诊断或异常，抽到时不算对也不算错
IGNORED_LABELS = {"Diagnostic_procedure": "tests", "Lab_value": "values"}
# 影响指标的标签；其他标签有问题只警告
SCORED_LABELS = {*CATEGORIES, *IGNORED_LABELS, "History", "Family_history"}


# ---------- 读取 ----------

def read_documents(source: Path) -> tuple[dict, list]:
    """返回 ({编号: (原文, 标注)}, 错误列表)。"""
    texts = {p.stem: p for p in source.rglob("*.txt")}
    anns = {p.stem: p for p in source.rglob("*.ann")}
    errors = [f"{doc}: 缺少 .ann 文件" for doc in sorted(texts.keys() - anns.keys())]
    errors += [f"{doc}: 缺少 .txt 文件" for doc in sorted(anns.keys() - texts.keys())]
    documents = {}
    for doc in sorted(texts.keys() & anns.keys()):
        try:
            documents[doc] = (texts[doc].read_text(encoding="utf-8"), anns[doc].read_text(encoding="utf-8"))
        except UnicodeDecodeError as error:
            errors.append(f"{doc}: 不是 UTF-8 编码（{error.reason}）")
    return documents, errors


def parse_ann(ann: str) -> tuple[dict, dict, set]:
    """解析 brat 标注，返回 (实体, 事件指向的实体, 被否定的编号)。

    实体为 {编号: (标签, [(起, 止), ...], 文字)}，不连续的实体有多段。
    """
    spans, events, negated = {}, {}, set()
    for line in ann.split("\n"):
        key, *fields = line.split("\t", 2)
        if key.startswith("T"):
            label, offsets = fields[0].split(" ", 1)
            pieces = [tuple(map(int, piece.split())) for piece in offsets.split(";")]
            spans[key] = (label, pieces, fields[1])
        elif key.startswith("E"):
            events[key] = re.split(r"[ :]", fields[0])[1]
        elif key.startswith("A"):
            attribute = fields[0].split()
            if attribute[0] == "POLARITY" and attribute[2] == "NEG":
                negated.add(attribute[1])
    return spans, events, negated


# ---------- 校验 ----------

def validate(text: str, ann: str) -> tuple[list, list]:
    """检查单篇文档，返回 (错误, 警告)。"""
    if not text.strip():
        return ["原文为空"], []
    try:
        spans, events, negated = parse_ann(ann)
    except (IndexError, ValueError) as error:
        return [f"标注格式无法解析（{error}）"], []

    errors, warnings = [], []
    for key, (label, pieces, expected) in spans.items():
        actual = " ".join(text[start:end] for start, end in pieces)
        if actual != expected:
            target = errors if label in SCORED_LABELS else warnings
            target.append(f"{key} {label} 与原文位置不符：标注 {expected!r}，原文 {actual!r}")
    for key, target_key in events.items():
        if target_key not in spans:
            errors.append(f"{key} 指向不存在的实体 {target_key}")
    for key in sorted(negated):
        if key not in spans and key not in events:
            errors.append(f"否定标记指向不存在的 {key}")
    if not any(label in CATEGORIES for label, _, _ in spans.values()):
        warnings.append("没有任何可计分的标注")
    return errors, warnings


def find_duplicates(documents: dict) -> list:
    """正文相同的文档会让开发集和测试集互相泄漏。"""
    seen, errors = {}, []
    for doc, (text, _) in documents.items():
        body = " ".join(text.split())
        if body and body in seen:
            errors.append(f"{doc}: 正文与 {seen[body]} 重复")
        seen.setdefault(body, doc)
    return errors


# ---------- 转换 ----------

def load_gold(ann: str) -> list:
    """转成 {category, name, status, start, end} 列表，保留每一次出现，去重由评测负责。"""
    spans, events, negated = parse_ann(ann)
    negated_spans = {events.get(target, target) for target in negated}
    bounds = [(label, pieces[0][0], pieces[-1][1]) for label, pieces, _ in spans.values()]

    def inside(label: str, start: int, end: int) -> bool:
        return any(name == label and s <= start and end <= e for name, s, e in bounds)

    gold = []
    for key, (label, pieces, text) in spans.items():
        if label not in CATEGORIES:
            continue
        start, end = pieces[0][0], pieces[-1][1]
        if key in negated_spans:
            status = "negated"
        elif inside("Family_history", start, end):
            status = "family"
        elif inside("History", start, end):
            status = "history"
        else:
            status = "present"
        gold.append({"category": CATEGORIES[label], "name": text, "status": status,
                     "start": start, "end": end})
    return gold


def load_ignored(ann: str) -> dict:
    """返回 {"tests": 检查项目, "values": 结果值}，各自去重。"""
    spans, _, _ = parse_ann(ann)
    return {
        kind: list(dict.fromkeys(text for name, _, text in spans.values() if name == label))
        for label, kind in IGNORED_LABELS.items()
    }


def split_ids(ids) -> dict:
    """固定划分。改动这里会让新旧评测结果无法比较。"""
    ids = sorted(ids)
    random.Random(42).shuffle(ids)
    result, begin = {}, 0
    for name, size in SPLIT_SIZES.items():
        result[name] = ids[begin:begin + size]
        begin += size
    return result


# ---------- 写入 ----------

def write_jsonl(path: Path, records: list) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as file:
        for record in records:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")


def prepare(source: Path, output: Path) -> dict:
    """跑完整流程，返回报告。有错误时 report["errors"] 非空，且不写数据文件。"""
    documents, errors = read_documents(source)
    warnings = []
    errors += find_duplicates(documents)
    for doc, (text, ann) in documents.items():
        doc_errors, doc_warnings = validate(text, ann)
        errors += [f"{doc}: {message}" for message in doc_errors]
        warnings += [f"{doc}: {message}" for message in doc_warnings]
    needed = sum(SPLIT_SIZES.values())
    if len(documents) < needed:
        errors.append(f"只有 {len(documents)} 篇有效文档，划分至少需要 {needed} 篇")

    report = {"documents": len(documents), "errors": errors, "warnings": warnings, "splits": {}}
    if errors:
        return report

    output.mkdir(parents=True, exist_ok=True)
    for name, ids in split_ids(documents).items():
        records = [
            {"id": doc, "source": "maccrobat", "lang": "en",
             "text": documents[doc][0], "gold": load_gold(documents[doc][1]),
             "ignored": load_ignored(documents[doc][1])}
            for doc in ids
        ]
        write_jsonl(output / f"{name}.jsonl", records)
        gold = [item for record in records for item in record["gold"]]
        report["splits"][name] = {
            "documents": len(records),
            "category": dict(Counter(item["category"] for item in gold)),
            "status": dict(Counter(item["status"] for item in gold)),
        }
    (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--output", type=Path, default=PROCESSED)
    args = parser.parse_args()

    report = prepare(args.source, args.output)
    print(f"读取 {report['documents']} 篇，错误 {len(report['errors'])}，警告 {len(report['warnings'])}")
    for message in report["warnings"]:
        print(f"[警告] {message}")
    for message in report["errors"]:
        print(f"[错误] {message}")
    if report["errors"]:
        sys.exit("校验未通过，没有写入任何数据。")
    for name, stats in report["splits"].items():
        print(f"{name}: {stats['documents']} 篇，类别 {stats['category']}，状态 {stats['status']}")
    print(f"已写入 {args.output}")


if __name__ == "__main__":
    main()
