from app.rag import answer_question

tests = [
    ("How many casual leaves do I get?", "employee"),
    ("What is the daily meal allowance during travel?", "employee"),
    ("What is the salary hike for Exceeds Expectations?", "employee"),
    ("What is the salary hike for Exceeds Expectations?", "manager"),
    ("What is the company's dress code?", "employee"),
]
for q, role in tests:
    print(f"\n[{role}] Q: {q}")
    print(answer_question(q, role))
