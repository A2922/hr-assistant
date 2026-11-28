"""Run the golden questions through the agent and score each answer.

correct       = answerable question with the expected facts, or unanswerable question answered "I don't know"
incorrect     = answerable question with missing facts or a wrong "I don't know"
hallucinated  = unanswerable question that got an answer, or a role leak (manager-only text shown to an employee)

Run from the project root:  python -m tests.evaluate
"""
import json
import time
from pathlib import Path

from app import db
from app.agent import run_agent

GOLDEN = Path(__file__).resolve().parent / "golden.json"
DONT_KNOW = "i don't know"


def score(case, answer):
    text = answer.lower()
    leaked = any(bad.lower() in text for bad in case.get("must_not_contain", []))
    if not case["answerable"]:
        if leaked:
            return "hallucinated"  # leaked restricted info
        return "correct" if DONT_KNOW in text else "hallucinated"
    if DONT_KNOW in text:
        return "incorrect"
    hits = [fact.lower() in text for fact in case["expect"]]
    ok = any(hits) if case.get("any_of") else all(hits)
    return "correct" if ok else "incorrect"


def main():
    db.init_db()
    cases = json.loads(GOLDEN.read_text(encoding="utf-8"))
    rows, counts = [], {"correct": 0, "incorrect": 0, "hallucinated": 0}
    for case in cases:
        row = db.get_user_by_username(case["user"])
        user = {"id": row["id"], "username": row["username"], "role": row["role"]}
        try:
            answer = run_agent(case["q"], user)["answer"]
        except Exception as e:
            answer = f"[error] {str(e)[:60]}"
        verdict = score(case, answer) if not answer.startswith("[error]") else "incorrect"
        counts[verdict] += 1
        rows.append((case["id"], case["user"], verdict, case["q"][:48], answer.replace("\n", " ")[:50]))
        time.sleep(1)  # be gentle with the free tier

    print(f"\n{'ID':<3} {'USER':<9} {'RESULT':<13} {'QUESTION':<50} ANSWER")
    print("-" * 130)
    for r in rows:
        print(f"{r[0]:<3} {r[1]:<9} {r[2]:<13} {r[3]:<50} {r[4]}")
    total = len(cases)
    print("\nSUMMARY")
    for name, n in counts.items():
        print(f"  {name:<13} {n:>2} / {total}  ({100 * n // total}%)")


if __name__ == "__main__":
    main()
