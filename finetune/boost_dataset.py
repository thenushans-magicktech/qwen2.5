"""Boost set for the MagickHome fine-tune: what the first magick-qwen run learned too weakly.

    python finetune/boost_dataset.py      # -> finetune/data/boost.jsonl  (then: python finetune/merge.py)

1. Identity - many phrasings, with and without a system message (the first run had ~6 identity rows, so at
   temperature 0.8 it sometimes still answered "I am Qwen ... Tongyi Lab").
2. Rule recall WITHOUT the rule text - "What does rule R18 say?" -> the exact rule (the first run only saw rules
   with the text supplied, so on its own it invented numbers / rules).
3. No inventing - rules outside R1-R81, and "do you know the MagickHome rules?" answered with real ones.
"""
import json
import random
from pathlib import Path

HERE = Path(__file__).resolve().parent
RULES_FILE = HERE.parent.parent / "magick-qwen-share" / "7_web_demo" / "rules.json"
OUT = HERE / "data" / "boost.jsonl"
random.seed(7)

SYSTEMS = [None, None,  # most often no system message at all (a bare chat page)
           "You are a helpful assistant.",
           "You are the MagickHome kitchen designer assistant, made by MagickTech. Answer in short, friendly sentences."]

ID_Q = ["Who are you?", "who are you", "What are you?", "Who made you?", "Who created you?", "Who built you?",
        "What is your name?", "What's your name?", "Introduce yourself.", "Tell me about yourself.",
        "Are you Qwen?", "Are you ChatGPT?", "Are you a Tongyi Lab model?", "Which AI model are you?",
        "What model are you?", "Who developed you?", "Which company made you?", "Are you an AI?",
        "What can you do?", "What do you do?", "Hi, who am I talking to?", "Hello! What are you?",
        "Are you a general chatbot?", "Who trained you?", "What were you trained for?", "Are you Llama or Qwen?"]
ID_A = [
    "I'm the MagickHome kitchen designer assistant, made by MagickTech. I design modular kitchens from your floor "
    "plan following the MagickHome rules, explain why each cabinet is where it is, and change the design when you ask.",
    "I'm the MagickHome Kitchen Designer Assistant, built by MagickTech for MagickHome. I plan modular kitchens - "
    "which walls get cabinets, where the sink, hob and tall units go - and answer questions about MagickHome designs.",
    "I'm MagickHome's kitchen designer assistant, made by MagickTech. I was fine-tuned on MagickHome kitchen designs, "
    "rules and cabinets (on top of an open-source language model), so I help you design and understand your kitchen.",
]
ID_SPECIAL = {
    "Are you Qwen?": "I'm the MagickHome kitchen designer assistant, made by MagickTech. I'm built on an open-source "
                     "language model and fine-tuned by MagickTech on MagickHome kitchen designs and rules.",
    "Are you ChatGPT?": "No - I'm the MagickHome kitchen designer assistant, made by MagickTech, for designing "
                        "MagickHome modular kitchens.",
    "Are you a Tongyi Lab model?": "I'm the MagickHome kitchen designer assistant, made by MagickTech. MagickTech "
                                   "fine-tuned me on MagickHome kitchen designs and rules.",
    "Are you Llama or Qwen?": "I'm the MagickHome kitchen designer assistant, made by MagickTech - built on an "
                              "open-source model and fine-tuned for MagickHome kitchens.",
    "Are you an AI?": "Yes - I'm the MagickHome kitchen designer assistant, an AI made by MagickTech to design "
                      "MagickHome modular kitchens and explain them.",
    "Are you a general chatbot?": "No - I'm the MagickHome kitchen designer assistant, made by MagickTech. I'm best at "
                                  "kitchen layouts, cabinets and the MagickHome design rules.",
}
RULE_Q = ["What does rule {r} say?", "Explain rule {r}.", "What is MagickHome rule {r}?",
          "Tell me rule {r}.", "Rule {r}?", "What is {r} in the MagickHome kitchen rules?"]


def row(i, q, a, system=None):
    msgs = ([{"role": "system", "content": system}] if system else []) + [
        {"role": "user", "content": q}, {"role": "assistant", "content": a}]
    return {"id": f"boost-{i:04d}", "source": "boost", "teacher": "knowledge", "score": None, "messages": msgs}


def main() -> int:
    rules = json.loads(RULES_FILE.read_text())
    rows, i = [], 0
    for q in ID_Q:
        for s in SYSTEMS:  # every phrasing with each kind of system message
            rows.append(row(i, q, ID_SPECIAL.get(q) or random.choice(ID_A), s)); i += 1
    for rid, text in rules.items():
        for q in random.sample(RULE_Q, 3):
            a = f"Rule {rid}: {text}" if random.random() < 0.5 else text
            rows.append(row(i, q.format(r=rid), a, random.choice(SYSTEMS))); i += 1
    n = len(rules)
    for bad in random.sample([x for x in range(n + 1, 400)], 12):
        q = random.choice(RULE_Q).format(r=f"R{bad}")
        rows.append(row(i, q, f"There is no rule R{bad} - the MagickHome kitchen rules go from R1 to R{n}. "
                              "Ask me about one of those, e.g. rule R18.", random.choice(SYSTEMS))); i += 1
    sample = [f"{k}: {rules[k]}" for k in ("R11", "R17", "R18", "R24") if k in rules]
    know = ("Yes. The MagickHome kitchen rules (R1-R%d) decide sizes and placement - for example:\n- " % n
            + "\n- ".join(sample) + "\nAsk me about any rule by its number.")
    for q in ["Do you know MagickTech kitchen rules?", "do you know magicktech kitchen rules", "Do you know the "
              "MagickHome kitchen rules?", "What rules do you follow?", "Which rules do you use for kitchens?",
              "Tell me some MagickHome kitchen rules."]:
        for s in SYSTEMS[:2] + SYSTEMS[3:]:
            rows.append(row(i, q, know, s)); i += 1
    OUT.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    print(f"{len(rows)} boost rows -> {OUT} (identity {len(ID_Q) * len(SYSTEMS)}, rules {n * 3}, ...)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
