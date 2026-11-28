# Handoff prompt (paste into another AI tool or chat)

You are my pair-programming partner. I am building a portfolio project, "Enterprise HR Policy Assistant", for an AI Engineer Intern application. Help me one stage at a time. Give small, complete code pieces, tell me which file each goes in, the command to run, and the expected output. Explain errors in 1-2 lines, then give the fix. Skip long theory.

## Goal
Users log in with different roles, upload HR policy PDFs in a web UI, and ask questions in a chat. Answers come only from documents the user's role may read, cite the source file, and say "I don't know based on the available policies." when the answer is not in the documents.

## Environment
- Windows, PowerShell, Python 3.14, venv, folder `D:\ai learning\hr-assistant`
- Gemini API via the `google-genai` SDK. Key and model in `.env` (GEMINI_API_KEY, GEMINI_MODEL, GEMINI_EMBED_MODEL).
- Working models for my key: chat `gemini-3.8-flash` (`gemini-2.5-flash` is closed to new users), embeddings `gemini-embedding-001`.
- My key starts with `AQ.` and it works.
- I make small syntax mistakes. Keep steps small.

## DONE AND WORKING
- Stage 1: venv, `.env`, `app/llm.py` with `ask_llm(prompt, system=None)` and a retry decorator (429 and 503, exponential backoff). Verified: it printed a greeting.
- `app/loader.py`: reads `.txt` (first line `ACCESS: employee|manager`) and `.pdf` (name starting `manager__` means manager-only), chunks with 500 chars and 100 overlap.
- `app/embeddings.py`: `embed_documents`, `embed_query`, `cosine` using gemini-embedding-001.
- `app/rag.py`: JSON index at `data/index.json`, `retrieve(question, role, top_k)` filters by role BEFORE ranking. Verified: employees never get manager chunks.
- 4 sample policy files in `data/policies/` (leave, remote work, expense, manager compensation).
- UI mockups of 4 screens exist (login, employee chat, manager chat, admin upload). They are static designs only.

## WRITTEN BUT NOT YET TESTED
- `answer_question(question, role)` in `app/rag.py` (grounded prompt, citations, MIN_SCORE=0.5). Test with `python -m try_rag`. Expected: casual leaves gives 12 with a citation, employee salary-hike gives "I don't know", manager salary-hike gives 10 to 15 percent, dress code gives "I don't know".
- PDF loading in `loader.py` (no PDF tested yet).
- Known issue: retrieval scores are close together (about 0.62) even for irrelevant chunks, so MIN_SCORE barely filters. The "I don't know" behaviour mainly comes from the prompt rule. Tune MIN_SCORE from real scores.

## NOT BUILT YET (in order)
1. Stage 3: SQLite `data/hr.db` with tables users (argon2-hashed passwords, role), leave_balances, tickets, documents. Demo users: alice (employee), bob (manager), hr_admin (admin). Tool functions `search_policy`, `get_leave_balance` (uses the logged-in user's id only), `create_ticket`. Agent loop with Gemini function calling in `app/agent.py`.
2. Stage 4: FastAPI `app/main.py`: `POST /login` (JWT, role stored in the token), `POST /ask` (Pydantic models, role from the token, never from the body), `POST /upload` (admin only, PDF plus access label, size cap, adds to the index without a full rebuild), `GET /documents`. JWT secret in `.env`. Must be callable from Microsoft Power Automate (HTTP action).
3. Stage 5: single-page UI in `static/index.html` served by FastAPI: login, chat with source citations, admin-only upload panel, documents list, sign out. Matches the 4 mockups.
4. Stage 6: `tests/golden.json` (10-15 Q/A pairs including unanswerable ones and role-leak tests) and `tests/evaluate.py` (correct / incorrect / hallucinated summary table).
5. Stage 7: README with architecture diagram, Power Automate steps with a tunnel for the demo, push to GitHub.
6. Efficiency: cache the index in memory, numpy for similarity, embed only new files (hash), optional Chroma.

## Security rules
Never print or commit keys. `.env` stays in `.gitignore`. Role comes from the token. Hash passwords. Only admin can upload.

## START NOW
Ask me to run `python -m try_rag` and paste the output. If it matches the expectations above, begin Stage 3.
