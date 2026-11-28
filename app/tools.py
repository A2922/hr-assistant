from google.genai import types

from app import db
from app import leave_workflow
from app.rag import MIN_SCORE, retrieve

_TYPE_LABELS = {
    "CASUAL": "Casual Leave",
    "SICK": "Sick Leave",
    "EARNED": "Earned Leave",
}


# ---- Tool implementations. `user` always comes from the login token. ----

def search_policy(question: str, user: dict) -> dict:
    results = [r for r in retrieve(question, user["role"]) if r["score"] >= MIN_SCORE]
    if not results:
        return {"passages": [], "note": "No relevant policy text found."}
    return {
        "passages": [
            {
                "source": r["source"],
                "chunk_id": r["id"],
                "text": r["text"],
            }
            for r in results
        ]
    }


def get_leave_balance(user: dict, leave_type: str | None = None) -> dict:
    if db.get_leave_balance(user["id"]) is None:
        return {"error": "No leave record found for this user."}
    if leave_workflow.ensure_current_balance(user["id"]) is None:
        return {"error": "Current leave policy needs HR review before balance calculations."}
    balance = db.get_leave_balance(user["id"])
    if leave_type:
        normalized = leave_workflow.normalize_leave_type(leave_type)
        if normalized is None:
            return {"error": "Choose Casual Leave, Sick Leave, or Earned Leave."}
        available = db.available_leave_balance(user["id"], normalized)
        return {
            "username": user["username"],
            "leave_type": normalized,
            "available_days": available,
            "reply": f"Your {_TYPE_LABELS[normalized]} balance is {available} days.",
        }
    balances = {
        leave_type: db.available_leave_balance(user["id"], leave_type)
        for leave_type in ("CASUAL", "SICK", "EARNED")
    }
    return {
        "username": user["username"],
        **balances,
        "reply": (
            f"Your available leave balance is {_TYPE_LABELS['CASUAL']}: {balances['CASUAL']} days; "
            f"{_TYPE_LABELS['SICK']}: {balances['SICK']} days; "
            f"{_TYPE_LABELS['EARNED']}: {balances['EARNED']} days."
        ),
    }


def prepare_ticket(subject: str, details: str) -> dict:
    subject = subject.strip()[:160]
    if len(subject) < 3:
        subject = "HR support request"
    return {
        "subject": subject,
        "details": details.strip()[:4000],
    }


def run_tool(
    name: str,
    args: dict | None,
    user: dict,
    current_message: str = "",
) -> dict:
    args = args or {}
    if name == "search_policy":
        return search_policy(str(args.get("question", "")), user)
    if name == "get_leave_balance":
        return get_leave_balance(user, args.get("leave_type"))
    if name == "create_leave_draft":
        return leave_workflow.create_leave_draft(user, args, current_message)
    if name == "validate_leave_request":
        return leave_workflow.validate_leave_request(user)
    if name == "submit_leave_request":
        workflow = db.get_active_leave_workflow(user["id"])
        if workflow is None:
            return {"reply": "There is no active leave request ready to submit."}
        if not leave_workflow.is_explicit_confirmation(current_message):
            return {
                "reply": "I need your explicit confirmation before submitting this request."
            }
        try:
            request = db.submit_leave_request(
                workflow["leave_request_id"], user["id"], explicit_confirmation=True
            )
        except (PermissionError, ValueError) as exc:
            return {"reply": str(exc)}
        return {
            "reply": (
                f"Your leave request LV-{request['id']:04d} has been submitted "
                "and is pending approval from your reporting manager."
            ),
            "workflow_status": "submitted",
        }
    if name == "get_leave_status":
        return leave_workflow.get_leave_status(user, args.get("request_id"))
    if name == "prepare_ticket":
        return prepare_ticket(
            str(args.get("subject", "HR support request")),
            str(args.get("details", "")),
        )
    return {"error": f"Unknown tool: {name}"}


# ---- What Gemini is told about the tools ----

TOOL_DECLARATIONS = [
    types.FunctionDeclaration(
        name="search_policy",
        description="Search HR policy documents the user is allowed to read. Use for any question about company policy.",
        parameters=types.Schema(
            type="OBJECT",
            properties={"question": types.Schema(type="STRING", description="The policy question to search for")},
            required=["question"],
        ),
    ),
    types.FunctionDeclaration(
        name="get_leave_balance",
        description="Get the logged-in user's own remaining leave days (casual, sick, earned). Use for 'my balance' questions.",
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "leave_type": types.Schema(
                    type="STRING",
                    description="Optional type: Casual Leave, Sick Leave, or Earned Leave",
                ),
            },
        ),
    ),
    types.FunctionDeclaration(
        name="create_leave_draft",
        description=(
            "Start or continue the logged-in employee's own leave application. "
            "Use for requests to apply for Casual, Sick, or Earned Leave. "
            "Extract only explicitly stated slots; use ISO YYYY-MM-DD dates. "
            "Do not provide employee IDs or calculate days."
        ),
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "leave_type": types.Schema(type="STRING"),
                "start_date": types.Schema(type="STRING", description="ISO date YYYY-MM-DD"),
                "end_date": types.Schema(type="STRING", description="ISO date YYYY-MM-DD"),
            },
        ),
    ),
    types.FunctionDeclaration(
        name="validate_leave_request",
        description="Run server-side policy, date, and available-balance checks on the active leave draft. Never calculate or approve it yourself.",
    ),
    types.FunctionDeclaration(
        name="submit_leave_request",
        description=(
            "Submit the active leave request only after the user explicitly confirms "
            "in their current message. Server-side checks enforce this requirement."
        ),
        parameters=types.Schema(
            type="OBJECT",
            properties={"request_id": types.Schema(type="STRING")},
            required=["request_id"],
        ),
    ),
    types.FunctionDeclaration(
        name="get_leave_status",
        description="Get the logged-in employee's own leave request status; unauthorized request IDs return no data.",
        parameters=types.Schema(
            type="OBJECT",
            properties={"request_id": types.Schema(type="STRING")},
        ),
    ),
    types.FunctionDeclaration(
        name="prepare_ticket",
        description=(
            "Prepare a draft for a new HR support ticket. This does not create a ticket. "
            "Use only when the current user message explicitly asks to raise/create a ticket; "
            "the user must review the subject and details and confirm in the chat."
        ),
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "subject": types.Schema(type="STRING", description="Short title of the request"),
                "details": types.Schema(type="STRING", description="What the user needs help with"),
            },
            required=["subject"],
        ),
    ),
]
