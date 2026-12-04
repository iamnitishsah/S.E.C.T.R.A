"""Measure retrieval quality on an evaluation set.

    uv run python -m sectra.evaluation.retrieval_eval --variant dense          # run one variant, save its results
    uv run python -m sectra.evaluation.retrieval_eval --variant rerank --set paraphrased
    uv run python -m sectra.evaluation.retrieval_eval --compare dense rerank
    uv run python -m sectra.evaluation.retrieval_eval --compare dense rerank --set paraphrased

Each variant is run in two settings:
  open    no filters: search every chunk (the question itself names company and year)
  scoped  ticker + fiscal year passed as filters (what the agent will do in Phase 6)

A question counts as found at k if ANY of its gold chunks is in the top k.
  Recall@5, Recall@10   share of questions found in the top 5 / 10
  MRR@10                mean of 1/rank of the first gold chunk (0 if not in the top 10)
Results are saved per question, so variants can be compared question by question.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
from collections import Counter
from pathlib import Path

from sectra.evaluation.qa_set import load_jsonl

ROOT = Path(__file__).resolve().parents[3]
K = 10


def dataset_path(root: Path, set_name: str) -> Path:
    name = "retrieval_qa.jsonl" if set_name == "original" else f"retrieval_qa_{set_name}.jsonl"
    return root / "eval/datasets" / name


def result_path(root: Path, variant: str, set_name: str) -> Path:
    suffix = "" if set_name == "original" else f"_{set_name}"
    return root / "eval/results" / f"retrieval_{variant}{suffix}.json"


def make_retriever(variant: str):
    from sectra.retrieval.factory import get_retriever
    return get_retriever(variant)


def first_gold_rank(hits: list[dict], gold: list[str]) -> int | None:
    for rank, h in enumerate(hits, start=1):
        if h["chunk_id"] in gold:
            return rank
    return None


def miss_type(hits: list[dict], q: dict) -> str:
    """Why was the gold chunk not in the top 5?"""
    top = hits[:5]
    if any(h["accession_no"] == q["accession_no"] for h in top):
        return "right filing, wrong passage"
    if any(h["ticker"] == q["ticker"] for h in top):
        return "right company, wrong year"
    return "wrong company"


def run_setting(questions: list[dict], retriever, setting: str, progress: bool = False) -> list[dict]:
    rows = []
    for n, q in enumerate(questions, start=1):
        filters = {"ticker": q.get("ticker"), "fiscal_year": q.get("fiscal_year")} if setting == "scoped" else {}
        hits = retriever.search_filings(q["question"], k=K, **filters)
        row = {"id": q["id"], "type": q["type"], "top1_score": round(hits[0]["score"], 4) if hits else None,
               "retrieved": [h["chunk_id"] for h in hits]}
        if q["type"] != "unanswerable":
            rank = first_gold_rank(hits, q["gold_chunk_ids"])
            row["rank"] = rank
            if rank is None or rank > 5:
                row["miss"] = miss_type(hits, q)
            pool = getattr(retriever, "last_pool", None)          # only the rerank variant has a candidate pool
            if pool is not None:
                row["in_pool"] = any(g in pool for g in q["gold_chunk_ids"])
        rows.append(row)
        if progress:
            print(f"\r  {setting}: {n}/{len(questions)}", end="", flush=True)
    if progress:
        print()
    return rows


def summarize(rows: list[dict]) -> dict:
    answerable = [r for r in rows if r["type"] != "unanswerable"]
    ranks = [r["rank"] for r in answerable]
    n = len(ranks)
    if not n:
        return {"n": 0}
    out = {
        "n": n,
        "recall@1": round(sum(r == 1 for r in ranks if r) / n, 3),
        "recall@5": round(sum(r <= 5 for r in ranks if r) / n, 3),
        "recall@10": round(sum(r <= 10 for r in ranks if r) / n, 3),
        "mrr@10": round(sum(1 / r for r in ranks if r) / n, 3),
    }
    if any("in_pool" in r for r in answerable):
        out["pool_recall"] = round(sum(r.get("in_pool", False) for r in answerable) / n, 3)
    return out


def score_stats(scores: list[float]) -> str:
    scores = sorted(s for s in scores if s is not None)
    if not scores:
        return "none retrieved"
    return f"min {scores[0]:.3f}  median {statistics.median(scores):.3f}  max {scores[-1]:.3f}  (n={len(scores)})"


def report(variant: str, questions: list[dict], results: dict[str, list[dict]]) -> dict:
    by_id = {q["id"]: q for q in questions}
    summary = {s: summarize(rows) for s, rows in results.items()}
    print(f"\nvariant: {variant}")
    print(f"{'setting':8} {'n':>4} {'R@1':>7} {'R@5':>7} {'R@10':>7} {'MRR@10':>7}")
    for s, m in summary.items():
        line = f"{s:8} {m['n']:>4} {m['recall@1']:>7.1%} {m['recall@5']:>7.1%} {m['recall@10']:>7.1%} {m['mrr@10']:>7.3f}"
        if "pool_recall" in m:
            line += f"   (gold chunk among the candidates: {m['pool_recall']:.1%})"
        print(line)

    open_rows = [r for r in results["open"] if r["type"] != "unanswerable"]

    def group(label, key):
        print(f"\nopen setting by {label}:")
        buckets: dict[str, list[dict]] = {}
        for r in open_rows:
            buckets.setdefault(key(by_id[r["id"]]), []).append(r)
        for name in sorted(buckets):
            m = summarize(buckets[name])
            print(f"  {name:22} n={m['n']:>3}  R@5 {m['recall@5']:>6.1%}  MRR {m['mrr@10']:.3f}")

    group("Item", lambda q: q["item_code"] if q["item_code"] in ("1A", "7") else "other")
    group("question/passage word overlap",
          lambda q: "n/a" if q.get("word_overlap") is None else
          "low (<=0.5)" if q["word_overlap"] <= 0.5 else "high (>=0.8)" if q["word_overlap"] >= 0.8 else "medium")

    misses = Counter(r["miss"] for r in open_rows if "miss" in r)
    print(f"\nopen setting, not in top 5 ({sum(misses.values())} questions): {dict(misses)}")

    print("\ntop-1 score, open setting (for the refusal threshold in step 4.5):")
    print("  answerable:  ", score_stats([r["top1_score"] for r in open_rows]))
    print("  unanswerable:", score_stats([r["top1_score"] for r in results["open"] if r["type"] == "unanswerable"]))
    return summary


def sign_test(wins: int, losses: int) -> float:
    """Two-sided exact sign test: how likely is a split this uneven if both variants were equally good?"""
    n, k = wins + losses, min(wins, losses)
    if n == 0:
        return 1.0
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n)


def found_at(rows: list[dict], k: int = 5) -> set[str]:
    return {r["id"] for r in rows if r.get("rank") and r["rank"] <= k}


def compare(root: Path, variants: list[str], set_name: str = "original") -> None:
    """Summary table for saved variants, then each one against the first, question by question."""
    data = {v: json.loads(result_path(root, v, set_name).read_text()) for v in variants}
    print(f"question set: {set_name}")
    for setting in ("open", "scoped"):
        print(f"\n{setting} setting")
        print(f"  {'variant':10} {'R@1':>7} {'R@5':>7} {'R@10':>7} {'MRR@10':>7}")
        for v in variants:
            m = data[v]["summary"][setting]
            print(f"  {v:10} {m['recall@1']:>7.1%} {m['recall@5']:>7.1%} {m['recall@10']:>7.1%} {m['mrr@10']:>7.3f}")
        base = found_at(data[variants[0]]["results"][setting])
        for v in variants[1:]:
            other = found_at(data[v]["results"][setting])
            wins, losses = len(other - base), len(base - other)
            print(f"  {v} vs {variants[0]} at top 5: gained {wins} questions, lost {losses} "
                  f"(sign test p = {sign_test(wins, losses):.3f})")


def main() -> None:  # pragma: no cover - needs Qdrant
    from dotenv import load_dotenv

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--variant", default="dense")
    p.add_argument("--set", dest="set_name", default="original", help="original or paraphrased")
    p.add_argument("--compare", nargs="+", metavar="VARIANT", help="compare saved results; the first is the baseline")
    args = p.parse_args()
    load_dotenv(ROOT / ".env")
    if args.compare:
        compare(ROOT, args.compare, args.set_name)
        return

    questions = load_jsonl(dataset_path(ROOT, args.set_name))
    retriever = make_retriever(args.variant)
    results = {s: run_setting(questions, retriever, s, progress=True) for s in ("open", "scoped")}
    print(f"question set: {args.set_name}")
    summary = report(args.variant, questions, results)
    rejected = getattr(getattr(retriever, "reranker", None), "rejected", 0)
    if rejected:
        print(f"\n{rejected} candidate passages were refused by the reranker's content-safety filter (scored 0)")

    out = result_path(ROOT, args.variant, args.set_name)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"variant": args.variant, "set": args.set_name, "k": K,
                               "summary": summary, "results": results}, indent=1))
    print(f"\nsaved {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()