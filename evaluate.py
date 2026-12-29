"""Evaluate on MACCROBAT. Usage: python evaluate.py --limit 1"""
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
from app.providers.chat import ChatProvider
from app.schema import Item
from app.services.uncertainty import mark_suspected
from app.services.verification import contains, normalize
from app.workflows.extraction import CheckedItem, ExtractionResult, check, refine, run
from pipelines.prepare_data import CATEGORIES, PROCESSED, SPLIT_SIZES

OUTPUT = Path("outputs")
MODEL = "deepseek"  # other models get their own folder in outputs, so results never mix
# The dataset and the model split diseases and abnormal findings differently, so score them together
PREDICTED = {"diagnosis": "problem", "abnormal_finding": "problem", "medication": "medication"}
# Change this when the recall or revision prompts or workflow change, or stale caches will be read
AGENT = "agent2"
PROMPTS = {"v1": "extraction_en_v1", "v2": "extraction_en_v2", "v3": "extraction_en_v3",
           "v4": "extraction_en_v4"}


def agent_version(recall: bool) -> str:
    """Keep results with and without recall apart."""
    return AGENT if recall else f"{AGENT}-norecall"


def to_scored(item: Item) -> dict:
    """Convert to the dataset's labels. Suspected is measured separately, so here it counts as present."""
    status = "present" if item.status == "suspected" else item.status
    return {**item.model_dump(), "category": PREDICTED[item.category], "status": status,
            "kind": item.category, "suspected": item.status == "suspected"}


def term(name: str) -> str:
    """Name used for comparison: normalized, with a common plural ending removed from the last word."""
    words = normalize(name).split()
    if words:
        last = words[-1]
        if last.endswith("sses"):
            words[-1] = last[:-2]
        elif len(last) > 3 and last.endswith("s") and not last.endswith(("ss", "is", "us")):
            words[-1] = last[:-1]
    return " ".join(words)


def dedupe(items: list) -> list:
    """Count items with the same category, name and status once."""
    return list({(i["category"], term(i["name"]), i["status"]): i for i in items}.values())


def load_records(split: str) -> list:
    """Read the evaluation data written by pipelines.prepare_data."""
    path = PROCESSED / f"{split}.jsonl"
    if not path.exists():
        sys.exit(f"{path} not found. Run python -m pipelines.prepare_data first.")
    with path.open(encoding="utf-8") as file:
        return [json.loads(line) for line in file]


def related(a: str, b: str) -> bool:
    """Same name, or one fully contains the other."""
    a, b = term(a), term(b)
    return contains(a, b) or contains(b, a)


def is_ignored(item: dict, gold: list, ignored: dict) -> bool:
    """Whether an unmatched item is really a test or lab item.

    If it also relates to a gold problem, it still counts as extra.

    Lab values are often generic words like enlarged or positive, so they must match exactly.
    """
    if item["category"] != "problem":
        return False
    if any(g["category"] == "problem" and related(item["name"], g["name"]) for g in gold):
        return False
    return (any(related(item["name"], name) for name in ignored["tests"])
            or any(term(item["name"]) == term(name) for name in ignored["values"]))


def match(gold: list, predicted: list) -> list:
    """One-to-one matching on category and related names. Prefers exact names, then equal status."""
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
def get_provider(offline: bool) -> ChatProvider:
    """Only reached when the cache misses."""
    if offline:
        raise ProviderError("Not cached, and offline mode does not call the model")
    settings = load_settings()
    return ChatProvider(settings.model(MODEL), settings)


def predict(doc: str, note: str, version: str, fresh: bool, offline: bool = False) -> ExtractionResult:
    """Run extraction and cache the model output. Evidence checks are recomputed every time."""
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
    """Continue from the cached single pass, so any difference comes only from the later steps."""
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

    if not result.notices:  # do not cache unfinished results
        save(path, {"items": dump(result.items), "dropped": dump(result.dropped),
                    "usage": [result.prompt_tokens, result.completion_tokens, result.calls]})
    return result


def save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def main() -> None:
    global MODEL, OUTPUT
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=list(SPLIT_SIZES), default="dev")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--prompt", choices=list(PROMPTS), default="v2")
    parser.add_argument("--fresh", action="store_true", help="ignore the cache and call the model again")
    parser.add_argument("--agent", action="store_true", help="enable revision and human review")
    parser.add_argument("--recall", action="store_true",
                        help="with --agent, also ask for missed items (off by default)")
    parser.add_argument("--offline", action="store_true", help="use the cache only, guaranteed free")
    parser.add_argument("--model", choices=[model.id for model in load_settings().models], default=MODEL)
    args = parser.parse_args()
    if args.model != MODEL:
        MODEL, OUTPUT = args.model, OUTPUT / args.model
    if args.recall and not args.agent:
        parser.error("--recall requires --agent")
    run_one = partial(predict_agent, recall=args.recall) if args.agent else predict

    documents = load_records(args.split)[: args.limit]
    OUTPUT.mkdir(parents=True, exist_ok=True)

    total, records = Counter(), []
    for document in documents:
        doc, note, gold = document["id"], document["text"], dedupe(document["gold"])
        print(f"Processing {doc} ...", flush=True)
        try:
            result = run_one(doc, note, args.prompt, args.fresh, args.offline)
        except Exception as error:
            print(f"{doc} failed: {error}")
            total["failed"] += 1
            continue

        predicted = dedupe([
            {**to_scored(mark_suspected(checked.item)),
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
        unsure = {term(g["name"]) for g in document["gold"] if g.get("uncertain")}
        for i, j in pairs:
            if predicted[i]["kind"] == "diagnosis":
                marked, wanted = predicted[i]["suspected"], term(gold[j]["name"]) in unsure
                total["suspected.gold"] += wanted
                total["suspected.pred"] += marked
                total["suspected.hit"] += marked and wanted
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
            # Tests and lab items are neither right nor wrong, so leave them out below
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

    print(f"Documents {len(records)}, failed {total['failed']}")
    for c in sorted(set(CATEGORIES.values())):
        print(f"{c}: precision {ratio(c + '.hit', c + '.pred')}, recall {ratio(c + '.hit', c + '.gold')}")
    total["problem.pred_adjusted"] = total["problem.pred"] - total["problem.ignored"]
    print(f"problem excluding {total['problem.ignored']} test/lab items: "
          f"precision {ratio('problem.hit', 'problem.pred_adjusted')}")
    print(f"Status accuracy (matched items only) {ratio('status.hit', 'status.pairs')}")
    print(f"Negation (matched items only): precision {ratio('neg.hit', 'neg.pred')}, "
          f"recall {ratio('neg.hit', 'neg.gold')}")
    print(f"Suspected (matched diagnoses only): precision {ratio('suspected.hit', 'suspected.pred')}, "
          f"recall {ratio('suspected.hit', 'suspected.gold')}")
    print(f"Without evidence {ratio('not_found', 'items')}")
    if args.agent:
        print(f"Passed automatically: precision {ratio('passed.hit', 'passed.pred')}")
        print(f"Failed the check, sent to review: precision {ratio('failed.hit', 'failed.pred')}")
        if args.recall:
            print(f"Recalled, sent to review: precision {ratio('recall.hit', 'recall.pred')}")
        print(f"Dropped {total['dropped']}, unfinished documents {total['incomplete']}, "
              f"model calls {total['calls']}")
    print(f"Tokens: input {total['prompt_tokens']}, output {total['completion_tokens']}")

    suffix = f"-{agent_version(args.recall)}" if args.agent else ""
    report = OUTPUT / f"{args.split}_{args.prompt}{suffix}_errors.json"
    report.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Error details: {report}")


if __name__ == "__main__":
    main()
