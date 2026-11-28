# Enterprise HR Policy Assistant

Employees log in, ask HR questions in a chat, and get answers grounded in company policy documents with the source cited. What each user can read depends on their role. Admins upload new policy PDFs from the UI.

**Stack:** Python, FastAPI, Gemini (chat + embeddings), SQLite, JWT login, vanilla HTML/JS UI.

## Gemini quotas and caching

The app applies process-local rolling RPM, TPM, and RPD limits for the Gemini 3.8
Flash and `gemini-embedding-001` models, using the free-tier values shown in the
Gemini API console. Limits for additional supported models are listed in
`app/rate_limits.py`; console display names such as `Gemini 3.8 Flash` are
normalized to API model IDs. Update the limits if the API console shows
different quotas. Models showing zero RPM, TPM, or RPD (such as Gemini 4 Neon
in the supplied screenshot) are rejected before an API call.
TPM admission uses a conservative local token estimate, while Gemini remains
the authoritative quota enforcer. Google API rate-limit errors still use the
existing exponential-backoff retry.

Embedding vectors are cached in memory (up to 2,048 model/task/text entries),
including query embeddings; the existing persisted document index remains
unchanged. Prompt caching is not explicitly configured. Gemini handles implicit
caching automatically for supported models, but the app's current prompts are
below Gemini 3.8 Flash's 4,096-token minimum for a cache hit.

## Architecture

```
Browser UI (static/index.html)
   | login / chat / upload
FastAPI (app/main.py)  -- JWT: role is read from the signed token, never from the request
   |-- POST /login      check password (argon2), return token
   |-- POST /ask        agent: Gemini decides which allowed tool to call
   |-- GET /leave-requests/... employee status and manager decisions
   |-- POST /upload     admin only: PDF + access label, indexed immediately
   |-- GET  /documents  documents the caller's role may see
   |
Agent (app/agent.py)  tools: search_policy | get_leave_balance | leave workflow | prepare_ticket
   |                                |
RAG (app/rag.py)              SQLite (data/hr.db)
chunk > embed > role-filtered   users, departments, balances, leave requests, tickets
cosine search (data/index.json)
```

The policy index is refreshed on the next retrieval when policy files are added,
changed, or removed; unchanged document vectors are reused. Existing list-format
indexes are upgraded automatically. Policy answers include expandable source
excerpts in chat, and those citations are saved with the conversation history.
Each LLM request receives at most the 12 most recent messages from its own chat,
bounded to 1,200 estimated context tokens; older history remains stored but is
not sent. Context-dependent follow-ups bypass answer caching. Repeated
standalone policy-only questions are cached per user in SQLite (up to 100 recent
answers) and reused only while the policy files are unchanged. Personalized
leave, balance, and ticket data is never answer-cached; ticket list and status
follow-ups are read directly from authorized SQLite records.

Uploaders can share a document with employees and managers, restrict it to managers (HR can still access it), or make it available to everyone (employees, managers, and HR). Existing role-based filtering remains in place.

## Setup (Windows PowerShell)

```powershell
python -m venv venv
venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
copy .env.example .env      # then set GEMINI_API_KEY and a strong JWT_SECRET
```

## Run

```powershell
python -m app.llm            # 1. model check: prints a greeting
python -m app.rag            # 2. builds data/index.json, shows role-filtered retrieval
python -m try_rag            # 3. grounded answers + "I don't know" check
python -m app.agent          # 4. agent with tools
uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000 for the UI and http://127.0.0.1:8000/docs for the API docs.

## Vercel demo deployment

Import this GitHub repository into Vercel. Add `GEMINI_API_KEY` and a unique,
strong `JWT_SECRET` in the Vercel project's Environment Variables, then deploy.
Do not commit `.env` or put API keys in GitHub. Set `SMTP_HOST`, `SMTP_FROM`,
and any required SMTP credentials there only if password-reset email is needed.

This Vercel setup is for demos only. The app uses SQLite and Vercel's writable
`/tmp` space, which is isolated to each function instance and cleared when an
instance stops. User accounts, tickets, leave requests, uploads, and chat history
are therefore temporary and may disappear or differ between instances. It seeds
the documented demo accounts, so never use real employee data or expose this
deployment as a production HR service. Production use requires migrating to a
managed persistent database and replacing the demo account initialization.

Pages (login sends each role to its own page):

| Page | Who | What |
|---|---|---|
| `/login` | everyone | sign in |
| `/employee` | employee | chat, own tickets |
| `/manager` | manager (and admin) | chat, assigned leave approvals |
| `/hr` | admin | tickets, documents, users, departments, manager assignment, policy review |

The page files are public, but all data comes from the API, which checks the token and role on every call.

## Accounts and tickets

HR can deactivate or reactivate users; deactivation blocks sign-in but preserves
their tickets and messages. New users need a unique email address. Existing
accounts need an email added by HR before they can use password recovery.

Password reset codes are sent through SMTP. Configure `SMTP_HOST`, `SMTP_FROM`,
and `SMTP_PORT` in `.env`; set `SMTP_USERNAME` and `SMTP_PASSWORD` when the
server requires authentication. `SMTP_STARTTLS` defaults to `true`; for an SSL
SMTP endpoint set `SMTP_USE_SSL=true` and `SMTP_STARTTLS=false`. Reset codes
expire after 15 minutes and allow five attempts.

Ticket creators can assign additional active users and resolve tickets after
they are in progress. HR can see all tickets; managers see tickets they created
or were assigned. HR and assigned managers can start open tickets, and the
creator, assignees, and HR can read and add ticket messages. The SQLite schema
is upgraded additively on startup, preserving existing accounts and tickets.
In chat, the assistant prepares a ticket draft for review; the ticket is created
only after the user edits or approves its subject/details and clicks "Raise
ticket."

## Conversational leave workflow

Employees can apply for Casual, Sick, or Earned Leave using calendar fields in
the chat or from the Leave page. The application form preserves the same
workflow as chat: backend services calculate weekdays, check policy and
available balance, enforce a review and explicit confirmation, and submit
idempotently. Employees can also correct or cancel an unsubmitted request in
either entry point. Assigned reporting managers and HR can see pending
requests; the assigned manager or HR may approve or reject. HR assigns the
reporting manager from the Users tab; new or legacy accounts without one
cannot submit a request. Once either
approver decides, the request leaves the pending queue and the employee sees
the updated status in My Leave Requests. Approval deducts balance in a
transaction; rejection does not. Sick leave longer than two consecutive
calendar days is flagged, and the approver must confirm certificate review
before approval.

The workflow state and request history persist in `data/hr.db`, so an active
leave request can resume after a page refresh. Chat histories are also stored
as separate per-user conversations; starting a new chat creates a separate
thread, and closing one archives it without deleting its messages. Legacy chat
messages are migrated into a retained conversation on startup. Database
initialization adds departments, leave tables,
and nullable user manager/department fields without dropping existing data. Back up
`data/hr.db` before deploying an update; rollback is to restore that backup
with the previous application version.

Leave duration counts Monday-Friday; no holiday calendar is configured.
Advance notice is counted in calendar days, with the policy's emergency
exception. Balances are deducted after approval, but annual rollover is not
automated because the current policy doesn't specify whether Sick Leave carries
forward. Required sick-leave certificates are not uploaded or stored; the
assigned manager records that they reviewed the certificate. Leave validation reads only explicit rules
from policy text. It doesn't infer effective dates: add dates using
`Effective Date: YYYY-MM-DD` or `Effective from YYYY-MM-DD`. Conflicting
explicit rules or invalid effective-date metadata block automated validation
and appear in the admin-only `/leave-policy/review` endpoint and HR dashboard. The rule extractor is
deliberately conservative; HR should review policy formats it doesn't
recognize.

New API routes are documented in FastAPI's `/docs`: `GET /leave-workflow`,
`GET /leave-requests/mine`, `GET /leave-requests/pending`,
`GET /leave-requests/{id}/history`, `POST /leave-requests/{id}/decision`,
`PATCH /users/{id}/manager`, `GET /leave-policy/review`, and the admin-only
`GET/POST /departments` and `PATCH /users/{id}/department`.

The login page does not show passwords. Demo accounts created on first run (change them before sharing the project):

| User | Password | Role |
|---|---|---|
| alice | alice123 | employee |
| bob | bob123 | manager |
| hr_admin | admin123 | admin |

## Evaluate

```powershell
python -m tests.evaluate
```

Runs 15 questions from `tests/golden.json` (answerable, unanswerable, and role-leak checks) and prints correct / incorrect / hallucinated counts.

## Power Automate

1. Run the API: `uvicorn app.main:app --port 8000`.
2. Expose it for a demo with a tunnel, for example `cloudflared tunnel --url http://localhost:8000` or `ngrok http 8000`. Copy the public https URL.
3. In Power Automate add an **HTTP** action: Method `POST`, URI `<public-url>/login`, header `Content-Type: application/json`, body `{"username": "alice", "password": "alice123"}`.
4. Add a **Parse JSON** action on the response and read `access_token`.
5. Add a second **HTTP** action: `POST <public-url>/ask`, headers `Content-Type: application/json` and `Authorization: Bearer <access_token>`, body `{"question": "How many casual leaves do I get?"}`.
6. Use `answer` and `sources` from the response in the next step (a Teams message or an email).

## Security notes

- Passwords are hashed with argon2. Never commit `.env`.
- The role comes from the signed token. `get_leave_balance` always uses the logged-in user's own id.
- Uploads: admin only, PDF only, 10 MB cap, file names sanitized.
- Demo only: tokens are kept in `sessionStorage`; put the app behind HTTPS before real use.
