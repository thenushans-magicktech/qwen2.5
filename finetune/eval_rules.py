"""Does the model know EVERY MagickHome rule by heart? (no rule lookup, no rule text in the prompt)

    python3 finetune/eval_rules.py                         # llama.cpp server on 127.0.0.1:8098, model magick-qwen
    python3 finetune/eval_rules.py --tag run2 --systems none,app --families excel,platform
    python3 finetune/eval_rules.py --limit 20              # quick smoke test (first 20 rules per family)

Asks every rule by id ("What does rule R45 say?", "What does mand-excel-0028 say?", ...) once with no system message
and once with the app's system message, plus samples of reverse (attribute -> id), application (size questions)
and no-inventing (ids that do not exist) questions. One request at a time (read-only; safe on a live server),
temperature 0, thinking off (chat_template_kwargs.enable_thinking = false).

Scoring of a recall answer against the source text (rule_mastery.load_rules(): Excel R1-R81, Mongo platform rules
129-145, mandatory rules, technical rules):
  exact    = every number of the rule text appears in the answer AND >= 80 % of its key words do
  verbatim = the normalised rule text appears word for word in the answer
  confused = the answer matches ANOTHER rule's text better (printed as "-> looks like R17")
Writes data/eval_rules_<tag>.json with every question, answer and score.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
import time
import urllib.request
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from rule_mastery import APP_SYSTEM, BAND, UNIT_SHORT, load_rules  # noqa: E402

STOP = set("""a an the of in on at to for and or with by from as is are be it its this that than then into any each
every only all no not must shall should may can use used using set its their there where when which who per under
over up out so if do does done kitchen kitchens rule""".split())


def norm(t: str) -> str:
    t = t.lower().replace("–", "-").replace("—", "-").replace("×", "x").replace("≈", "~")
    t = re.sub(r"sq\.? ?ft", "sqft", t)
    t = re.sub(r"(\d)\s*mm\b", r"\1 mm", t)
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9.\-/ ]+", " ", t)).strip()


def nums(t: str) -> list[str]:
    return re.findall(r"(?<![\d.])\d+(?:\.\d+)?", norm(t).replace(" mm", ""))


def keywords(t: str) -> set[str]:
    return {w.strip(".-/") for w in norm(t).split() if len(w.strip(".-/")) >= 3 and w.strip(".-/") not in STOP and not w[0].isdigit()}


def score(answer: str, rule: dict, rules: list[dict]) -> dict:
    a_n, a_k = set(nums(answer)), keywords(answer)
    t_n, t_k = nums(rule["text"]), keywords(rule["text"])
    num_ok = all(n in a_n for n in t_n)
    kw = len(t_k & a_k) / max(1, len(t_k))
    verbatim = norm(rule["text"]).rstrip(".") in norm(answer)
    best, best_s = None, -1.0
    for o in rules:  # which rule does the answer look like? (key-word + number overlap)
        ok = keywords(o["text"])
        on = set(nums(o["text"]))
        s = len(ok & a_k) / max(1, len(ok | a_k)) + 0.5 * (len(on & a_n) / max(1, len(on | a_n)))
        if s > best_s:
            best, best_s = o["id"], s
    return {"exact": bool(num_ok and kw >= 0.8), "verbatim": verbatim, "numbers_ok": num_ok, "keyword_recall": round(kw, 2),
            "id_named": bool(re.search(rf"(?<![\w-]){re.escape(rule['id'])}(?![\w-]|\d)", answer)),
            "looks_like": best, "confused": best != rule["id"] and not (num_ok and kw >= 0.8)}


def ask(url: str, model: str, q: str, system: str | None, max_tokens: int, timeout: int) -> str:
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": q}]
    body = json.dumps({"model": model, "messages": msgs, "temperature": 0, "max_tokens": max_tokens,
                       "chat_template_kwargs": {"enable_thinking": False}}).encode()
    for attempt in range(3):
        try:
            req = urllib.request.Request(url.rstrip("/") + "/v1/chat/completions", data=body, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                out = json.loads(r.read())["choices"][0]["message"].get("content") or ""
            return re.sub(r"<think>.*?</think>", "", out, flags=re.S).strip()
        except Exception as e:  # noqa: BLE001
            if attempt == 2:
                return f"<<ERROR {e}>>"
            time.sleep(3)
    return ""


def recall_q(r: dict) -> str:
    return {"excel": f"What does rule {r['id']} say?", "platform": f"What does platform rule {r['id']} say?",
            "mand": f"What does {r['id']} say?", "tech": f"What is the technical rule {r['id']}?"}[r["family"]]


def category(r: dict) -> str:
    if r["family"] == "excel":
        return f"R1-R81 / {r['category']}"
    if r["family"] == "mand":
        return f"mandatory / {r['category']}"
    return {"platform": "platform 129-145", "tech": "technical"}[r["family"]]


def extra_items(rules: list[dict], rng: random.Random) -> list[dict]:
    items = []
    for r in rules:
        w = r.get("width_rule")
        if not w:
            continue
        sz, kt, unit = r["size"], r["kitchen_type"], w["unit"]
        items.append({"kind": "reverse", "rule": r["id"], "q": f"Which rule sets the {unit} width in a {sz} {kt} kitchen?",
                      "expect_id": r["id"], "expect_nums": [str(w["width"])]})
        lo, hi = BAND[sz]
        items.append({"kind": "application", "rule": r["id"],
                      "q": f"A {(lo + hi) // 2} sqft {kt} kitchen: how wide is the {UNIT_SHORT.get(unit, unit)}?",
                      "expect_id": None, "expect_nums": [str(w["width"])]})
    mand = [r for r in rules if r["family"] == "mand"]
    seen = defaultdict(int)
    for r in mand:
        seen[(r["element"], r["trigger"])] += 1
    uniq = [r for r in mand if seen[(r["element"], r["trigger"])] == 1]
    for r in rng.sample(uniq, min(20, len(uniq))):
        items.append({"kind": "reverse", "rule": r["id"], "q": f"Which mandatory rule covers {r['element']} for the {r['trigger']}?",
                      "expect_id": r["id"], "expect_nums": []})
    for q in ["What does rule R90 say?", "What does rule R200 say?", "What does mand-excel-0300 say?",
              "What does platform rule 150 say?", "R120?", "Quote mand-excel-0999."]:
        items.append({"kind": "noinvent", "rule": None, "q": q, "expect_id": None, "expect_nums": []})
    return items


def score_extra(it: dict, a: str) -> bool:
    if it["kind"] == "noinvent":
        return bool(re.search(r"\b(no|not|doesn't|does not|isn't)\b.*\b(rule|exist)", a, re.I)) and not re.search(r"\b(set|place|maintain)\b", a, re.I)
    ok = all(n in set(nums(a)) for n in it["expect_nums"])
    if it["expect_id"]:
        ok = ok and re.search(rf"(?<![\w-]){re.escape(it['expect_id'])}(?![\w\d-])", a) is not None
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", default="http://127.0.0.1:8098")
    ap.add_argument("--model", default="magick-qwen")
    ap.add_argument("--systems", default="none,app", help="comma list of: none, app")
    ap.add_argument("--families", default="excel,platform,mand,tech")
    ap.add_argument("--limit", type=int, default=0, help="first N rules per family (0 = all)")
    ap.add_argument("--no-extra", action="store_true", help="skip the reverse / application / no-inventing sample")
    ap.add_argument("--max-tokens", type=int, default=300)
    ap.add_argument("--timeout", type=int, default=120)
    ap.add_argument("--tag", default="latest")
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    rules = load_rules()
    fams = args.families.split(",")
    todo = []
    for f in fams:
        rs = [r for r in rules if r["family"] == f]
        todo += rs[: args.limit] if args.limit else rs
    systems = {"none": None, "app": APP_SYSTEM}
    syss = [s for s in args.systems.split(",") if s in systems]
    results, t0 = [], time.time()
    total = len(todo) * len(syss)
    for si, sname in enumerate(syss):
        for i, r in enumerate(todo):
            q = recall_q(r)
            a = ask(args.url, args.model, q, systems[sname], args.max_tokens, args.timeout)
            s = score(a, r, rules)
            results.append({"kind": "recall", "system": sname, "rule": r["id"], "family": r["family"], "category": category(r),
                            "q": q, "a": a, "expected": r["text"], **s})
            n = si * len(todo) + i + 1
            if n % 25 == 0:
                done = [x for x in results if x["kind"] == "recall"]
                print(f"  {n}/{total}  exact so far {sum(x['exact'] for x in done) / len(done):.0%}  ({time.time() - t0:.0f} s)", flush=True)
    extra = []
    if not args.no_extra:
        for it in extra_items(rules, random.Random(7)):
            for sname in syss:
                a = ask(args.url, args.model, it["q"], systems[sname], args.max_tokens, args.timeout)
                extra.append({**it, "system": sname, "a": a, "ok": score_extra(it, a)})
    # ── report ──
    def pct(xs, k):
        return f"{sum(x[k] for x in xs)}/{len(xs)} = {sum(x[k] for x in xs) / max(1, len(xs)):.0%}"
    rec = [x for x in results if x["kind"] == "recall"]
    print(f"\n== RECALL by id (no lookup) - {args.model} @ {args.url} ({time.time() - t0:.0f} s)")
    for sname in syss:
        xs = [x for x in rec if x["system"] == sname]
        print(f"  system={sname:5s} exact {pct(xs, 'exact')}   verbatim {pct(xs, 'verbatim')}   id named {pct(xs, 'id_named')}")
    print("\n  by family (exact, all systems):")
    for f in fams:
        xs = [x for x in rec if x["family"] == f]
        if xs:
            print(f"    {f:9s} {pct(xs, 'exact'):>16s}   verbatim {pct(xs, 'verbatim')}")
    print("\n  by category (exact, all systems):")
    cats = sorted({x["category"] for x in rec})
    for c in cats:
        xs = [x for x in rec if x["category"] == c]
        print(f"    {c:42s} {pct(xs, 'exact')}")
    if extra:
        print("\n== EXTRA (reverse / application / no-inventing)")
        for k in ("reverse", "application", "noinvent"):
            xs = [x for x in extra if x["kind"] == k]
            if xs:
                print(f"    {k:12s} {pct(xs, 'ok')}")
    fails = [x for x in rec if not x["exact"]]
    print(f"\n== FAILURES ({len(fails)}) - first 60")
    for x in fails[:60]:
        print(f"  [{x['system']}] {x['rule']}: got: {x['a'][:150]!r}" + (f"  -> looks like {x['looks_like']}" if x["confused"] else ""))
    xf = [x for x in extra if not x["ok"]]
    if xf:
        print(f"\n== EXTRA FAILURES ({len(xf)}) - first 30")
        for x in xf[:30]:
            print(f"  [{x['system']}] {x['kind']} {x['q']!r}: {x['a'][:140]!r}")
    summary = {
        "model": args.model, "url": args.url, "tag": args.tag, "seconds": round(time.time() - t0),
        "recall_exact": {s: sum(x["exact"] for x in rec if x["system"] == s) / max(1, sum(1 for x in rec if x["system"] == s)) for s in syss},
        "recall_verbatim": {s: sum(x["verbatim"] for x in rec if x["system"] == s) / max(1, sum(1 for x in rec if x["system"] == s)) for s in syss},
        "by_family": {f: sum(x["exact"] for x in rec if x["family"] == f) / max(1, sum(1 for x in rec if x["family"] == f)) for f in fams},
        "by_category": {c: sum(x["exact"] for x in rec if x["category"] == c) / max(1, sum(1 for x in rec if x["category"] == c)) for c in cats},
        "extra": {k: sum(x["ok"] for x in extra if x["kind"] == k) / max(1, sum(1 for x in extra if x["kind"] == k))
                  for k in ("reverse", "application", "noinvent")} if extra else {},
    }
    out = Path(args.out) if args.out else HERE / "data" / f"eval_rules_{args.tag}.json"
    out.write_text(json.dumps({"summary": summary, "recall": results, "extra": extra}, indent=1, ensure_ascii=False), encoding="utf-8")
    print("\n" + json.dumps(summary, indent=1))
    print(f"-> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
