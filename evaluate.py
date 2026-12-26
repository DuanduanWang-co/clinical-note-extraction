"""在 MACCROBAT 上评测。用法：python evaluate.py --limit 1"""
import argparse
import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

from app.extract import SYSTEM_PROMPT_EN, SYSTEM_PROMPT_EN_V2, extract_with_usage
from app.schema import Item
from app.verify import contains, normalize, verify

DATA = Path("data/external/maccrobat")
OUTPUT = Path("outputs")
CATEGORIES = {
    "Disease_disorder": "problem",
    "Medication": "medication",
    "Sign_symptom": "problem",
}
# 数据集和模型对“疾病”“异常发现”的划分不一致，合并计分
PREDICTED = {"diagnosis": "problem", "abnormal_finding": "problem", "medication": "medication"}
PROMPTS = {"v1": SYSTEM_PROMPT_EN, "v2": SYSTEM_PROMPT_EN_V2}


def term(name: str) -> str:
    """用于比较的名称：归一化，并把最后一个词的常见复数还原。"""
    words = normalize(name).split()
    if words:
        last = words[-1]
        if last.endswith("sses"):
            words[-1] = last[:-2]
        elif len(last) > 3 and last.endswith("s") and not last.endswith(("ss", "is", "us")):
            words[-1] = last[:-1]
    return " ".join(words)


def dedupe(items: list) -> list:
    """类别、名称、状态都相同的条目只算一次。"""
    return list({(i["category"], term(i["name"]), i["status"]): i for i in items}.values())


def split(name: str) -> list:
    """固定划分：20 篇开发集，50 篇测试集。"""
    ids = sorted(p.stem for p in DATA.rglob("*.txt"))
    random.Random(42).shuffle(ids)
    return ids[:20] if name == "dev" else ids[20:70]


def load_gold(ann: str) -> list:
    """把 brat 标注转成 {category, name, status} 列表，按三者去重。"""
    spans, events, negated = {}, {}, set()
    for line in ann.splitlines():
        parts = line.split("\t")
        if line.startswith("T"):
            label, *offsets = parts[1].replace(";", " ").split()
            spans[parts[0]] = (label, int(offsets[0]), int(offsets[-1]), parts[2])
        elif line.startswith("E"):
            events[parts[0]] = re.split(r"[ :]", parts[1])[1]
        elif line.startswith("A"):
            fields = parts[1].split()
            if fields[0] == "POLARITY" and fields[2] == "NEG":
                negated.add(fields[1])
    negated_spans = {events.get(target, target) for target in negated}

    def inside(label: str, start: int, end: int) -> bool:
        return any(name == label and s <= start and end <= e for name, s, e, _ in spans.values())

    gold = []
    for key, (label, begin, stop, text) in spans.items():
        if label not in CATEGORIES:
            continue
        if key in negated_spans:
            status = "negated"
        elif inside("Family_history", begin, stop):
            status = "family"
        elif inside("History", begin, stop):
            status = "history"
        else:
            status = "present"
        gold.append({"category": CATEGORIES[label], "name": text, "status": status})
    return dedupe(gold)


def match(gold: list, predicted: list) -> list:
    """一对一匹配：类别相同且名称互相包含。优先名称完全一致，其次状态一致。"""
    pairs, used_gold, used_pred = [], set(), set()
    for exact, same_status in ((True, True), (True, False), (False, True), (False, False)):
        for i, p in enumerate(predicted):
            for j, g in enumerate(gold):
                if i in used_pred or j in used_gold or p["category"] != g["category"]:
                    continue
                if same_status and p["status"] != g["status"]:
                    continue
                a, b = term(p["name"]), term(g["name"])
                if a == b if exact else (contains(a, b) or contains(b, a)):
                    pairs.append((i, j))
                    used_pred.add(i)
                    used_gold.add(j)
    return pairs


def predict(doc: str, note: str, version: str, fresh: bool):
    """调用模型并缓存结果，返回 (条目列表, token 用量)。"""
    cache = OUTPUT / "cache" / f"{version}_{doc}.json"
    if cache.exists() and not fresh:
        data = json.loads(cache.read_text(encoding="utf-8"))
    else:
        result, usage = extract_with_usage(note, PROMPTS[version])
        data = {"items": [i.model_dump() for i in result.items],
                "usage": [usage.prompt_tokens, usage.completion_tokens]}
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return [Item(**i) for i in data["items"]], data["usage"]


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--prompt", choices=list(PROMPTS), default="v2")
    parser.add_argument("--fresh", action="store_true", help="忽略缓存，重新调用模型")
    args = parser.parse_args()

    ids = split(args.split)[: args.limit]
    if not ids:
        sys.exit("没有找到数据，请先把 MACCROBAT 解压到 data/external/maccrobat/")
    OUTPUT.mkdir(exist_ok=True)

    total, records = Counter(), []
    for doc in ids:
        print(f"处理 {doc} ...", flush=True)
        note = next(DATA.rglob(f"{doc}.txt")).read_text(encoding="utf-8")
        gold = load_gold(next(DATA.rglob(f"{doc}.ann")).read_text(encoding="utf-8"))
        try:
            items, usage = predict(doc, note, args.prompt, args.fresh)
        except Exception as error:
            print(f"{doc} 失败：{error}")
            total["failed"] += 1
            continue

        predicted = dedupe([
            {**i.model_dump(), "category": PREDICTED[i.category]} for i in items if i.category in PREDICTED
        ])
        pairs = match(gold, predicted)
        for category in sorted(set(CATEGORIES.values())):
            total[f"{category}.gold"] += sum(g["category"] == category for g in gold)
            total[f"{category}.pred"] += sum(p["category"] == category for p in predicted)
            total[f"{category}.hit"] += sum(predicted[i]["category"] == category for i, _ in pairs)
        for i, j in pairs:
            is_neg_gold = gold[j]["status"] == "negated"
            is_neg_pred = predicted[i]["status"] == "negated"
            total["status.pairs"] += 1
            total["status.hit"] += predicted[i]["status"] == gold[j]["status"]
            total["neg.gold"] += is_neg_gold
            total["neg.pred"] += is_neg_pred
            total["neg.hit"] += is_neg_gold and is_neg_pred
        total["items"] += len(items)
        total["not_found"] += sum(verify(i, note) == "not_found" for i in items)
        total["prompt_tokens"] += usage[0]
        total["completion_tokens"] += usage[1]

        matched_pred = {i for i, _ in pairs}
        matched_gold = {j for _, j in pairs}
        records.append({
            "doc": doc,
            "missed": [g for j, g in enumerate(gold) if j not in matched_gold],
            "extra": [p for i, p in enumerate(predicted) if i not in matched_pred],
            "status_wrong": [
                {"name": predicted[i]["name"], "predicted": predicted[i]["status"], "gold": gold[j]["status"]}
                for i, j in pairs if predicted[i]["status"] != gold[j]["status"]
            ],
        })

    def ratio(a: str, b: str) -> str:
        return f"{total[a] / total[b]:.1%} ({total[a]}/{total[b]})" if total[b] else "-"

    print(f"文档数 {len(records)}，失败 {total['failed']}")
    for c in sorted(set(CATEGORIES.values())):
        print(f"{c}: 准确率 {ratio(c + '.hit', c + '.pred')}，召回率 {ratio(c + '.hit', c + '.gold')}")
    print(f"状态正确率（仅匹配上的条目） {ratio('status.hit', 'status.pairs')}")
    print(f"否认识别（仅匹配上的条目）: 准确率 {ratio('neg.hit', 'neg.pred')}，"
          f"召回率 {ratio('neg.hit', 'neg.gold')}")
    print(f"无依据比例 {ratio('not_found', 'items')}")
    print(f"token 用量：输入 {total['prompt_tokens']}，输出 {total['completion_tokens']}")

    report = OUTPUT / f"{args.split}_{args.prompt}_errors.json"
    report.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"错误明细：{report}")


if __name__ == "__main__":
    main()
