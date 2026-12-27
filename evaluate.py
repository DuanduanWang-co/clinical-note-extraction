"""在 MACCROBAT 上评测。用法：python evaluate.py --limit 1"""
import argparse
import json
import sys
from collections import Counter
from dataclasses import replace
from functools import cache, partial
from pathlib import Path

from app.core.config import load_settings
from app.core.prompts import load_prompt, load_prompts
from app.providers.base import ProviderError
from app.providers.deepseek import DeepSeekProvider
from app.schema import Item
from app.services.verification import contains, normalize
from app.workflows.extraction import CheckedItem, ExtractionResult, check, refine, run
from pipelines.prepare_data import CATEGORIES, PROCESSED, SPLIT_SIZES

OUTPUT = Path("outputs")
# 数据集和模型对“疾病”“异常发现”的划分不一致，合并计分
PREDICTED = {"diagnosis": "problem", "abnormal_finding": "problem", "medication": "medication"}
# 改动补漏、修正的提示词或流程后要换编号，否则会读到旧流程的缓存
AGENT = "agent2"
PROMPTS = {"v1": "extraction_en_v1", "v2": "extraction_en_v2"}


def agent_version(recall: bool) -> str:
    """带补漏和不带补漏的结果分开存放。"""
    return AGENT if recall else f"{AGENT}-norecall"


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


def load_records(split: str) -> list:
    """读取 pipelines.prepare_data 生成的评测数据。"""
    path = PROCESSED / f"{split}.jsonl"
    if not path.exists():
        sys.exit(f"没有找到 {path}，请先运行 python -m pipelines.prepare_data")
    with path.open(encoding="utf-8") as file:
        return [json.loads(line) for line in file]


def related(a: str, b: str) -> bool:
    """名称相同，或一方完整包含另一方。"""
    a, b = term(a), term(b)
    return contains(a, b) or contains(b, a)


def is_ignored(item: dict, gold: list, ignored: dict) -> bool:
    """未匹配的条目是否其实是检查或化验。与诊断/异常答案也沾边的不算，仍计为多抽。

    结果值多是 enlarged、positive 这类通用词，必须完全同名，否则会误排除真正的多抽。
    """
    if item["category"] != "problem":
        return False
    if any(g["category"] == "problem" and related(item["name"], g["name"]) for g in gold):
        return False
    return (any(related(item["name"], name) for name in ignored["tests"])
            or any(term(item["name"]) == term(name) for name in ignored["values"]))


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
                if term(p["name"]) == term(g["name"]) if exact else related(p["name"], g["name"]):
                    pairs.append((i, j))
                    used_pred.add(i)
                    used_gold.add(j)
    return pairs


@cache
def get_provider(offline: bool) -> DeepSeekProvider:
    """只有缓存没命中才会走到这里。"""
    if offline:
        raise ProviderError("没有缓存，离线模式不调用模型")
    return DeepSeekProvider(load_settings())


def predict(doc: str, note: str, version: str, fresh: bool, offline: bool = False) -> ExtractionResult:
    """运行抽取流程并缓存模型结果；依据核查不缓存，每次重新计算。"""
    path = OUTPUT / "cache" / f"{version}_{doc}.json"
    if path.exists() and not fresh:
        data = json.loads(path.read_text(encoding="utf-8"))
        return ExtractionResult(check([Item(**i) for i in data["items"]], note), *data["usage"])

    result = run(get_provider(offline), note, load_prompt(PROMPTS[version]))
    data = {"items": [checked.item.model_dump() for checked in result.items],
            "usage": [result.prompt_tokens, result.completion_tokens]}
    save(path, data)
    return result


def predict_agent(doc: str, note: str, version: str, fresh: bool, offline: bool = False,
                  recall: bool = False) -> ExtractionResult:
    """在单次抽取的缓存上继续修正（和补漏），两种流程的差别就只来自后续步骤。"""
    path = OUTPUT / "cache" / f"{version}-{agent_version(recall)}_{doc}.json"
    if path.exists() and not fresh:
        data = json.loads(path.read_text(encoding="utf-8"))

        def restore(rows: list) -> list:
            checked = [check([Item(**row["item"])], note, row["origin"])[0] for row in rows]
            return [replace(c, original_name=row["original_name"])
                    for c, row in zip(checked, rows, strict=True)]

        return ExtractionResult(restore(data["items"]), *data["usage"], dropped=restore(data["dropped"]))

    base = predict(doc, note, version, fresh, offline)
    prompts = load_prompts(PROMPTS[version], "recall_en_v2", "revise_en_v2")
    result = refine(get_provider(offline), note, base, prompts, recall)

    def dump(rows: list[CheckedItem]) -> list:
        return [{"item": c.item.model_dump(), "origin": c.origin, "original_name": c.original_name}
                for c in rows]

    if not result.notices:  # 中途失败的结果不缓存，下次重跑
        save(path, {"items": dump(result.items), "dropped": dump(result.dropped),
                    "usage": [result.prompt_tokens, result.completion_tokens, result.calls]})
    return result


def save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=list(SPLIT_SIZES), default="dev")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--prompt", choices=list(PROMPTS), default="v2")
    parser.add_argument("--fresh", action="store_true", help="忽略缓存，重新调用模型")
    parser.add_argument("--agent", action="store_true", help="启用修正和转人工")
    parser.add_argument("--recall", action="store_true", help="在 --agent 的基础上再启用补漏（默认关闭）")
    parser.add_argument("--offline", action="store_true", help="只用缓存，保证不产生费用")
    args = parser.parse_args()
    if args.recall and not args.agent:
        parser.error("--recall 需要和 --agent 一起使用")
    run_one = partial(predict_agent, recall=args.recall) if args.agent else predict

    documents = load_records(args.split)[: args.limit]
    OUTPUT.mkdir(exist_ok=True)

    total, records = Counter(), []
    for document in documents:
        doc, note, gold = document["id"], document["text"], dedupe(document["gold"])
        print(f"处理 {doc} ...", flush=True)
        try:
            result = run_one(doc, note, args.prompt, args.fresh, args.offline)
        except Exception as error:
            print(f"{doc} 失败：{error}")
            total["failed"] += 1
            continue

        predicted = dedupe([
            {**checked.item.model_dump(), "category": PREDICTED[checked.item.category],
             **({"origin": checked.origin, "failed": checked.failed} if args.agent else {})}
            for checked in result.items if checked.item.category in PREDICTED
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
        total["items"] += len(result.items)
        total["not_found"] += sum(checked.verdict == "not_found" for checked in result.items)
        total["prompt_tokens"] += result.prompt_tokens
        total["completion_tokens"] += result.completion_tokens

        total["calls"] += result.calls
        total["dropped"] += len(result.dropped)
        total["incomplete"] += bool(result.notices)

        matched_pred = {i for i, _ in pairs}
        matched_gold = {j for _, j in pairs}
        extra = [p for i, p in enumerate(predicted) if i not in matched_pred]
        ignored = [p for p in extra if is_ignored(p, gold, document["ignored"])]
        total["problem.ignored"] += len(ignored)
        if args.agent:
            # 检查/化验不算对也不算错，不参与下面的比例
            for i, p in enumerate(predicted):
                if p in ignored:
                    continue
                group = "recall" if p["origin"] == "recall" else "failed" if p["failed"] else "passed"
                total[f"{group}.pred"] += 1
                total[f"{group}.hit"] += i in matched_pred
        records.append({
            "doc": doc,
            "missed": [g for j, g in enumerate(gold) if j not in matched_gold],
            "extra": [p for p in extra if p not in ignored],
            "ignored": ignored,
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
    total["problem.pred_adjusted"] = total["problem.pred"] - total["problem.ignored"]
    print(f"problem 排除检查/化验 {total['problem.ignored']} 条后: "
          f"准确率 {ratio('problem.hit', 'problem.pred_adjusted')}")
    print(f"状态正确率（仅匹配上的条目） {ratio('status.hit', 'status.pairs')}")
    print(f"否认识别（仅匹配上的条目）: 准确率 {ratio('neg.hit', 'neg.pred')}，"
          f"召回率 {ratio('neg.hit', 'neg.gold')}")
    print(f"无依据比例 {ratio('not_found', 'items')}")
    if args.agent:
        print(f"自动通过的条目：准确率 {ratio('passed.hit', 'passed.pred')}")
        print(f"核查不合格、转人工：准确率 {ratio('failed.hit', 'failed.pred')}")
        if args.recall:
            print(f"补漏新增、转人工：准确率 {ratio('recall.hit', 'recall.pred')}")
        print(f"删除 {total['dropped']} 条，流程未完成 {total['incomplete']} 篇，"
              f"调用模型 {total['calls']} 次")
    print(f"token 用量：输入 {total['prompt_tokens']}，输出 {total['completion_tokens']}")

    suffix = f"-{agent_version(args.recall)}" if args.agent else ""
    report = OUTPUT / f"{args.split}_{args.prompt}{suffix}_errors.json"
    report.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"错误明细：{report}")


if __name__ == "__main__":
    main()
