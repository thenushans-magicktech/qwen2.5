"""Build the final training files from every source.

    python finetune/merge.py            # -> finetune/data/train.jsonl, val.jsonl, stats.json
    python finetune/merge.py --run3     # run 3: real sources only (see real_dataset.py) + rule_mastery.py
    python finetune/merge.py --run3 --designs data/real_designs_v2.jsonl --rule-weight 3   # new designs file

Sources: data/chat.jsonl (MagickHome assistant chat Q&A, chat_dataset.py), data/rules.jsonl (current rules, rules_dataset.py), data/generated.jsonl (teacher on random rooms), data/harvested.jsonl (good UI designs) and
samples/*.json (hand-made designs; checked against the answer format, broken ones are refused),
data/mongo_rooms.jsonl + data/mongo_chat.jsonl (real rooms + rule-table Q&A from the platform DB, mongo_dataset.py).
Samples are repeated (--sample-weight, default 3) because a designer's sample is worth more than a
generated one. About 10% of generated / harvested rows go to val.jsonl to measure the fine-tune.
The train / val files hold only {"messages": [...]} - the format the Colab notebook reads.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

import common  # noqa: F401  (sets sys.path)
from common import DATA, make_row, read_jsonl
from add_sample import SAMPLES, _load_scene, check
from ai_designer import KitchenPreferences


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--sample-weight", type=int, default=3)
    ap.add_argument("--val-share", type=float, default=0.1)
    ap.add_argument("--no-chat", action="store_true", help="leave out the chat Q&A (data/chat.jsonl)")
    ap.add_argument("--run3", action="store_true",
                    help="run 3: REAL sources only (real_dataset.py) - backend rule-engine designs, real knowledge Q&A, "
                         "no-inventing, chat_clean (chat.jsonl without aidesignernew-only guidance), mongo_chat, boost "
                         "(identity + R1-R81 recall). The Python-teacher design rows (rules / mongo_rooms / harvested) are left out. "
                         "The previous train/val are backed up to data/prev_run2/ first.")
    ap.add_argument("--designs", default=str(DATA / "real_designs.jsonl"),
                    help="run 3: design rows file (re-run with a newly regenerated designs file, e.g. after the backend "
                         "adds SERVICE POINTS to the prompt: python3 real_dataset.py --designs NEW_RELABEL.jsonl, or pass it here)")
    ap.add_argument("--rule-weight", type=int, default=3,
                    help="run 3: repeat each TRAIN rule-mastery row this many times (rule_mastery.py) so rule knowledge is a "
                         "large share of the training tokens; val keeps one copy")
    ap.add_argument("--backup-dir", default="prev_run3a",
                    help="run 3: data/<dir>/ gets the current train/val/stats once before they are replaced")
    ap.add_argument("--no-tokens", action="store_true", help="run 3: skip the tokenizer pass (token shares / packing estimate)")
    args = ap.parse_args()
    if args.run3:
        return merge_run3(args)

    rows = (read_jsonl(DATA / "rules.jsonl") + read_jsonl(DATA / "generated.jsonl")
            + read_jsonl(DATA / "harvested.jsonl")
            + read_jsonl(DATA / "mongo_rooms.jsonl")  # real rooms from the platform DB (mongo_dataset.py)
            + read_jsonl(DATA / "boost.jsonl"))  # identity + rule recall + no inventing (boost_dataset.py)
    if not args.no_chat:  # MagickHome assistant chat Q&A (chat_dataset.py) + rule-table Q&A (mongo_dataset.py)
        rows += read_jsonl(DATA / "chat.jsonl") + read_jsonl(DATA / "mongo_chat.jsonl")
    samples, refused = [], []
    for path in sorted(SAMPLES.glob("*.json")):
        s = json.loads(path.read_text(encoding="utf-8"))
        problems = check(s)
        if problems:
            refused.append(f"{path.name}: {problems[0][:300]}")
            continue
        prefs = KitchenPreferences(**s.get("preferences", {}))
        samples.append(make_row(f"sample-{path.stem}", "sample", _load_scene(s["scene"]), prefs, s["answer"],
                                "designer", None, {"note": s.get("note", "")}))

    seen, train, val = set(), [], []
    for r in rows:
        key = hashlib.sha1(json.dumps(r["messages"], sort_keys=True).encode()).hexdigest()
        if key in seen:
            continue
        seen.add(key)
        bucket = int(key[:8], 16) / 0xFFFFFFFF  # stable split: a row never moves between train and val
        (val if bucket < args.val_share else train).append(r)
    train += samples * max(1, args.sample_weight)

    for name, part in (("train", train), ("val", val)):
        with (DATA / f"{name}.jsonl").open("w", encoding="utf-8") as f:
            for r in part:
                f.write(json.dumps({"messages": r["messages"]}, ensure_ascii=False) + "\n")
    chars = [sum(len(m["content"]) for m in r["messages"]) for r in train + val] or [0]
    stats = {
        "train_rows": len(train), "val_rows": len(val), "samples": len(samples), "refused_samples": refused,
        "by_source": dict(Counter(r["source"] for r in rows + samples)),
        "by_teacher": dict(Counter(r["teacher"] for r in rows)),
        "approx_tokens_per_row": {"max": max(chars) // 4, "mean": sum(chars) // len(chars) // 4},
    }
    (DATA / "stats.json").write_text(json.dumps(stats, indent=2), encoding="utf-8")
    print(json.dumps(stats, indent=2))
    if refused:
        print("\nSome samples were refused - fix them with: python finetune/add_sample.py check <file>")
    return 0


def merge_run3(args) -> int:
    import re
    import shutil

    backup = DATA / args.backup_dir
    if not backup.exists():  # keep the previous files once (never overwritten by a later --run3)
        backup.mkdir()
        for f in ("train.jsonl", "val.jsonl", "stats.json"):
            if (DATA / f).exists():
                shutil.copy2(DATA / f, backup / f)
    boost = read_jsonl(DATA / "boost.jsonl")
    # platform scoring rules 129-145 exist (kitchenrules, global): drop boost "There is no rule R1xx" rows for them
    boost = [r for r in boost if not any(129 <= int(n) <= 145 for n in re.findall(r"There is no rule R(\d+)", r["messages"][-1]["content"]))]
    if not (DATA / "rule_mastery.jsonl").exists():
        sys.exit("data/rule_mastery.jsonl missing - run: python3 finetune/rule_mastery.py")
    parts = {
        "backend-rules": read_jsonl(Path(args.designs)),
        "rule-mastery": read_jsonl(DATA / "rule_mastery.jsonl"),  # every rule exactly, by id (rule_mastery.py)
        "real-knowledge": read_jsonl(DATA / "real_knowledge.jsonl"),
        "real-noinvent": read_jsonl(DATA / "real_noinvent.jsonl"),
        "chat-clean": read_jsonl(DATA / "chat_clean.jsonl"),
        "mongo-chat": read_jsonl(DATA / "mongo_chat.jsonl"),
        "boost": boost,
    }
    seen, train, val, by = set(), [], [], Counter()
    for name, rows in parts.items():
        for r in rows:
            key = hashlib.sha1(json.dumps(r["messages"], sort_keys=True).encode()).hexdigest()
            if key in seen:
                continue
            seen.add(key)
            bucket = int(key[:8], 16) / 0xFFFFFFFF  # same stable split as run 1 / 2
            r = dict(r, part=name)
            if bucket < args.val_share:
                val.append(r)
                by[(name, "val")] += 1
            else:
                w = max(1, args.rule_weight) if name == "rule-mastery" else 1
                train += [r] * w
                by[(name, "train")] += w
    import random as _random
    _random.Random(3407).shuffle(train)  # spread the repeated rule rows over the epoch
    for name, part in (("train", train), ("val", val)):
        with (DATA / f"{name}.jsonl").open("w", encoding="utf-8") as f:
            for r in part:
                f.write(json.dumps({"messages": r["messages"]}, ensure_ascii=False) + "\n")
    chars = [sum(len(m["content"]) for m in r["messages"]) for r in train + val] or [0]
    stats = {
        "run": 3, "train_rows": len(train), "val_rows": len(val),
        "by_part": {n: {"train": by[(n, "train")], "val": by[(n, "val")]} for n in parts},
        "by_source": dict(Counter(r.get("source", "?") for r in train + val)),
        "approx_tokens_per_row": {"max": max(chars) // 4, "mean": sum(chars) // len(chars) // 4},
        "designs_file": str(args.designs), "rule_weight": args.rule_weight, "backup": str(backup),
        "left_out": "rules.jsonl, mongo_rooms.jsonl, harvested.jsonl (Python-teacher designs), chat.jsonl (replaced by chat_clean.jsonl)",
    }
    if not args.no_tokens:
        stats["tokens"] = token_report(train, list(parts))
    (DATA / "stats.json").write_text(json.dumps(stats, indent=2), encoding="utf-8")
    print(json.dumps(stats, indent=2))
    return 0


SECONDS_PER_PACKED_ROW_EPOCH = 6000 / (856 * 2)  # run 2 on a Kaggle T4: 856 packed rows x 2 epochs = 1 h 40 m


def token_report(train: list[dict], names: list[str], max_seq: int = 4096) -> dict:
    """Token share per part (train, with the repeats) + packed-row estimate for Unsloth/TRL packing at MAX_SEQ.

    Packing estimate = greedy packing of the shuffled train rows in order (it gave 858 for run 2, which really had
    856 packed rows); best-fit-decreasing is shown as a lower bound. T4 time scales with packed rows x epochs."""
    import bisect
    try:
        from transformers import AutoTokenizer
        tk = AutoTokenizer.from_pretrained(str(Path(__file__).resolve().parent / "models" / "magick-qwen-lora"))
        cache: dict[int, tuple[int, int]] = {}  # repeated rule rows: tokenize once
        def count(r):
            k = id(r)
            if k not in cache:
                cache[k] = (len(tk(tk.apply_chat_template(r["messages"], tokenize=False))["input_ids"]),
                            len(tk(r["messages"][-1]["content"])["input_ids"]))
            return cache[k]
        nn = [count(r) for r in train]
        how = "Qwen3.5 tokenizer (models/magick-qwen-lora)"
    except Exception:
        nn = [(int(sum(len(m["content"]) for m in r["messages"]) / 3.6) + 6 * len(r["messages"]),
               int(len(r["messages"][-1]["content"]) / 3.6)) for r in train]
        how = "estimate chars / 3.6"
    n = [a for a, _ in nn]
    ans = Counter()
    for r, (_, b) in zip(train, nn):
        ans[r["part"]] += b
    atot = sum(ans.values()) or 1
    tot = sum(n) or 1
    per = Counter()
    rows = Counter()
    for r, k in zip(train, n):
        per[r["part"]] += k
        rows[r["part"]] += 1
    packed, cur = 0, max_seq + 1
    for k in n:
        k = min(k, max_seq)
        if cur + k > max_seq:
            packed, cur = packed + 1, 0
        cur += k
    rem = []
    for k in sorted((min(k, max_seq) for k in n), reverse=True):
        i = bisect.bisect_left(rem, k)
        bisect.insort(rem, (rem.pop(i) if i < len(rem) else max_seq) - k)
    est = {f"{e}_epochs": f"{packed * e} packed-row-epochs ~ {packed * e * SECONDS_PER_PACKED_ROW_EPOCH / 3600:.1f} h on a T4" for e in (2, 3)}
    return {"how": how, "train_tokens": tot,
            "share": {p: f"{per[p]} tokens ({per[p] / tot:.1%}) in {rows[p]} rows, mean {per[p] // max(1, rows[p])}" for p in names},
            "answer_token_share (what the loss trains on)": {p: f"{ans[p]} ({ans[p] / atot:.1%})" for p in names},
            "over_max_seq": sum(k > max_seq for k in n), "packed_rows_greedy": packed, "packed_rows_bfd_lower_bound": len(rem),
            "t4_time": est}


if __name__ == "__main__":
    sys.exit(main())
