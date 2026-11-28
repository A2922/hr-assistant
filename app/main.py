import hashlib
import secrets
import logging
import re
import time
import unicodedata
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import db
from app.agent import (
    MAX_CONTEXT_MESSAGES,
    is_context_dependent_question,
    is_ticket_list_request,
    run_agent,
)
from app import leave_workflow
from app.auth import (
    create_token,
    get_current_user,
    hash_password,
    hash_reset_code,
    require_admin,
    verify_password,
)
from app.emailer import (
    EmailConfigurationError,
    EmailDeliveryError,
    password_email_is_configured,
    send_password_reset_code,
)
from app.loader import POLICY_DIR
from app.rag import add_document, policy_index_version
from app.rate_limits import ModelDailyLimitExceeded, ModelNotEnabledError

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
SAFE_NAME = re.compile(r"^[A-Za-z0-9._ -]{1,100}$")
POLICY_ANSWER_CACHE_VERSION = "1"


def _policy_question_hash(question: str) -> str:
    normalized = unicodedata.normalize("NFKC", " ".join(question.split())).casefold()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    db.sync_documents()
    yield


app = FastAPI(title="HR Policy Assistant", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


# ---------- Pydantic models ----------

class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=50)
    password: str = Field(min_length=1, max_length=200)


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    username: str
    role: str


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    conversation_id: int | None = Field(default=None, gt=0)


class SourceCitation(BaseModel):
    source: str
    chunk_id: str
    excerpt: str


class TicketDraft(BaseModel):
    subject: str = Field(min_length=3, max_length=160)
    details: str = Field(default="", max_length=4000)


class AskResponse(BaseModel):
    answer: str
    sources: list[str]
    tools_used: list[str]
    citations: list[SourceCitation] = Field(default_factory=list)
    workflow: dict | None = None
    conversation_id: int | None = None
    ticket_draft: TicketDraft | None = None


class DocumentInfo(BaseModel):
    filename: str
    access: str
    uploaded_by: str
    chunks: int


class UploadResponse(BaseModel):
    filename: str
    access: str
    chunks: int


class TicketInfo(BaseModel):
    id: int
    user_id: int
    username: str
    subject: str
    details: str
    category: str
    priority: str
    status: str
    created_at: str
    updated_at: str | None = None
    last_message: str | None = None
    last_message_by: str | None = None
    last_message_at: str | None = None


class NewTicket(BaseModel):
    subject: str = Field(min_length=3, max_length=160)
    details: str = Field(default="", max_length=4000)
    category: Literal["Leave", "Payroll", "Benefits", "Workplace policy", "Other"] = "Other"
    priority: Literal["low", "normal", "high", "urgent"] = "normal"


class TicketPriorityUpdate(BaseModel):
    priority: Literal["low", "normal", "high", "urgent"]


class UserInfo(BaseModel):
    id: int
    username: str
    role: str
    email: str | None = None
    is_active: bool = True
    manager_id: int | None = None
    manager_username: str | None = None
    department_id: int | None = None
    department_name: str | None = None


class DepartmentInfo(BaseModel):
    id: int
    name: str


class NewDepartment(BaseModel):
    name: str = Field(min_length=2, max_length=80)


class NewUser(BaseModel):
    username: str = Field(pattern=r"^[A-Za-z0-9_.-]{3,30}$")
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=254)
    password: str = Field(min_length=8, max_length=100)
    role: Literal["employee", "manager", "admin"]


class UserEmailUpdate(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=254)


class UserActiveUpdate(BaseModel):
    is_active: bool


class UserManagerUpdate(BaseModel):
    manager_id: int | None


class UserDepartmentUpdate(BaseModel):
    department_id: int | None


class LeaveDecisionRequest(BaseModel):
    decision: Literal["approve", "reject"]
    comments: str = Field(default="", max_length=1000)
    certificate_verified: bool = False


class LeaveApplicationRequest(BaseModel):
    leave_type: Literal["CASUAL", "SICK", "EARNED"]
    start_date: date
    end_date: date
    is_emergency: bool = False


class PasswordForgotRequest(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=254)


class PasswordResetRequest(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=254)
    code: str = Field(pattern=r"^\d{8}$")
    new_password: str = Field(min_length=8, max_length=100)


class TicketParticipantsRequest(BaseModel):
    usernames: list[str] = Field(min_length=1, max_length=20)


class TicketMessageRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=100)
    new_password: str = Field(min_length=8, max_length=100)


class TicketStatusUpdate(BaseModel):
    status: Literal["in_progress", "resolved"]


PASSWORD_RESET_TTL_SECONDS = 15 * 60


def _issue_password_reset_code(user: dict) -> bool:
    code = f"{secrets.randbelow(100_000_000):08d}"
    now = time.time()
    code_hash = hash_reset_code(user["id"], code)
    if not db.store_password_reset_code(
        user["id"], code_hash, now, PASSWORD_RESET_TTL_SECONDS
    ):
        return False
    try:
        send_password_reset_code(user["email"], code)
    except (EmailConfigurationError, EmailDeliveryError):
        db.delete_password_reset_code(user["id"])
        raise
    return True


# ---------- Pages (the data behind them is protected by the API, not by the page) ----------

@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/login")


@app.get("/login", include_in_schema=False)
def login_page():
    return FileResponse(STATIC / "login.html")


@app.get("/employee", include_in_schema=False)
@app.get("/manager", include_in_schema=False)
def chat_page():
    return FileResponse(STATIC / "chat.html")


@app.get("/hr", include_in_schema=False)
def hr_page():
    return FileResponse(STATIC / "hr.html")


# ---------- API ----------

@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/login", response_model=LoginResponse)
def login(req: LoginRequest):
    user = db.get_user_by_username(req.username)
    if (
        user is None
        or not user["is_active"]
        or not verify_password(req.password, user["password_hash"])
    ):
        raise HTTPException(status_code=401, detail="Wrong username or password")
    return LoginResponse(
        access_token=create_token(user), username=user["username"], role=user["role"]
    )


@app.post("/password/forgot")
def forgot_password(req: PasswordForgotRequest):
    if not password_email_is_configured():
        raise HTTPException(
            status_code=503,
            detail="Password reset email is not configured. Contact HR.",
        )
    user = db.get_active_user_by_email(req.email)
    if user is not None and user["email"]:
        try:
            _issue_password_reset_code(user)
        except (EmailConfigurationError, EmailDeliveryError):
            logger.exception("Could not send password reset email")
            raise HTTPException(
                status_code=503,
                detail="Password reset email could not be sent. Please try again later.",
            )
    return {
        "message": "If an active account uses that email, a reset code will be sent."
    }


@app.post("/password/reset")
def reset_password(req: PasswordResetRequest):
    user = db.get_active_user_by_email(req.email)
    if user is None or not db.consume_password_reset_code(
        user["id"],
        hash_reset_code(user["id"], req.code),
        hash_password(req.new_password),
        time.time(),
    ):
        raise HTTPException(status_code=400, detail="Invalid or expired reset code.")
    return {"message": "Password changed. You can now sign in."}


@app.post("/password/change")
def change_password(
    req: PasswordChangeRequest, user: dict = Depends(get_current_user)
):
    record = db.get_user_by_id(user["id"])
    if record is None or not verify_password(
        req.current_password, record["password_hash"]
    ):
        raise HTTPException(status_code=400, detail="Current password is incorrect.")
    db.update_password(user["id"], hash_password(req.new_password))
    return {"message": "Password changed."}


@app.post("/ask", response_model=AskResponse)
def ask(req: AskRequest, user: dict = Depends(get_current_user)):
    if req.conversation_id is None:
        conversation = db.get_or_create_active_chat(user["id"])
    else:
        conversation = db.get_chat_conversation(user["id"], req.conversation_id)
        if conversation is None:
            raise HTTPException(status_code=404, detail="Chat was not found.")
        if conversation["status"] != "OPEN":
            raise HTTPException(status_code=409, detail="This chat is closed. Reopen it to continue.")
    conversation_id = conversation["id"]
    history = db.list_chat_messages(
        user["id"],
        limit=MAX_CONTEXT_MESSAGES,
        conversation_id=conversation_id,
    )
    db.add_chat_message(
        user["id"], "user", req.question, conversation_id=conversation_id
    )
    try:
        cached = None
        cache_allowed = (
            not is_context_dependent_question(req.question)
            and not is_ticket_list_request(req.question)
            and db.get_active_leave_workflow(user["id"]) is None
        )
        policy_version = None
        if cache_allowed:
            policy_version = POLICY_ANSWER_CACHE_VERSION + ":" + policy_index_version()
            cached = db.get_cached_policy_answer(
                user["id"],
                user["role"],
                _policy_question_hash(req.question),
                policy_version,
            )
        if cached is not None:
            response = AskResponse(**cached, tools_used=["search_policy"])
        else:
            result = run_agent(
                req.question,
                user,
                history=history,
            )
            response = AskResponse(**result)
            if (
                policy_version is not None
                and response.tools_used
                and set(response.tools_used) == {"search_policy"}
            ):
                db.cache_policy_answer(
                    user["id"],
                    user["role"],
                    _policy_question_hash(req.question),
                    policy_version,
                    response.answer,
                    response.sources,
                    [citation.model_dump() for citation in response.citations],
                )
        response.conversation_id = conversation_id
    except ModelDailyLimitExceeded as e:
        raise HTTPException(
            status_code=429,
            detail=str(e),
            headers={"Retry-After": str(e.retry_after)},
        )
    except ModelNotEnabledError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        logger.exception("POST /ask failed")
        raise HTTPException(status_code=502, detail="The AI service is busy. Please try again.")
    db.add_chat_message(
        user["id"],
        "assistant",
        response.answer,
        response.sources,
        response.tools_used,
        [citation.model_dump() for citation in response.citations],
        conversation_id=conversation_id,
    )
    return response


@app.get("/chats")
def chat_conversations(user: dict = Depends(get_current_user)):
    return db.list_chat_conversations(user["id"])


@app.post("/chats")
def new_chat(user: dict = Depends(get_current_user)):
    return db.create_chat_conversation(user["id"])


@app.post("/chats/{conversation_id}/close")
def close_chat(conversation_id: int, user: dict = Depends(get_current_user)):
    if not db.update_chat_status(user["id"], conversation_id, "CLOSED"):
        raise HTTPException(status_code=404, detail="Chat was not found.")
    return db.get_chat_conversation(user["id"], conversation_id)


@app.post("/chats/{conversation_id}/reopen")
def reopen_chat(conversation_id: int, user: dict = Depends(get_current_user)):
    if not db.update_chat_status(user["id"], conversation_id, "OPEN"):
        raise HTTPException(status_code=404, detail="Chat was not found.")
    return db.get_chat_conversation(user["id"], conversation_id)


@app.get("/chat-history")
def chat_history(
    conversation_id: int | None = Query(default=None, gt=0),
    user: dict = Depends(get_current_user),
):
    if conversation_id is not None and not db.get_chat_conversation(
        user["id"], conversation_id
    ):
        raise HTTPException(status_code=404, detail="Chat was not found.")
    return db.list_chat_messages(user["id"], conversation_id=conversation_id)


@app.get("/leave-workflow")
def active_leave_workflow(user: dict = Depends(get_current_user)):
    return leave_workflow.get_workflow_for_user(user) or {"workflow_status": "idle"}


@app.post("/leave-application")
def create_leave_application(
    body: LeaveApplicationRequest,
    user: dict = Depends(get_current_user),
):
    if user["role"] not in {"employee", "manager"}:
        raise HTTPException(
            status_code=403,
            detail="Only employees and managers can apply for leave.",
        )
    return leave_workflow.create_leave_draft(
        user,
        {
            "leave_type": body.leave_type,
            "start_date": body.start_date.isoformat(),
            "end_date": body.end_date.isoformat(),
        },
        is_emergency=body.is_emergency,
    )


@app.post("/leave-application/confirm")
def confirm_leave_application(user: dict = Depends(get_current_user)):
    if user["role"] not in {"employee", "manager"}:
        raise HTTPException(
            status_code=403,
            detail="Only employees and managers can submit leave requests.",
        )
    try:
        result = leave_workflow.submit_confirmed_leave(user, "Yes, submit")
    except (PermissionError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if result is None:
        raise HTTPException(
            status_code=409,
            detail="There is no leave request ready for confirmation.",
        )
    return result


@app.post("/leave-application/cancel")
def cancel_leave_application(user: dict = Depends(get_current_user)):
    if user["role"] not in {"employee", "manager"}:
        raise HTTPException(
            status_code=403,
            detail="Only employees and managers can cancel a leave draft.",
        )
    return leave_workflow.cancel_leave_workflow(user)


@app.get("/leave-balance")
def my_leave_balance(user: dict = Depends(get_current_user)):
    if db.get_leave_balance(user["id"]) is None:
        raise HTTPException(status_code=404, detail="No leave record found for this account.")
    if leave_workflow.ensure_current_balance(user["id"]) is None:
        return {"review_required": True, "balances": None}
    return {
        "review_required": False,
        "balances": {
            leave_type: db.available_leave_balance(user["id"], leave_type)
            for leave_type in ("CASUAL", "SICK", "EARNED")
        },
    }


@app.get("/leave-requests/mine")
def my_leave_requests(user: dict = Depends(get_current_user)):
    return [leave_workflow.public_leave_request(item) for item in db.list_employee_leave_requests(user["id"])]


@app.get("/leave-requests/pending")
def pending_leave_requests(user: dict = Depends(get_current_user)):
    if user["role"] == "admin":
        requests = db.list_admin_leave_requests()
    elif user["role"] == "manager":
        requests = db.list_manager_leave_requests(user["id"])
    else:
        raise HTTPException(
            status_code=403,
            detail="Only managers and HR can review leave requests.",
        )
    return [
        leave_workflow.public_leave_request(item)
        for item in requests
    ]


@app.get("/leave-requests/all")
def all_leave_requests(user: dict = Depends(get_current_user)):
    if user["role"] not in {"manager", "admin"}:
        raise HTTPException(status_code=403, detail="Only managers and HR can view leave records.")
    manager_id = user["id"] if user["role"] == "manager" else None
    return [
        leave_workflow.public_leave_request(item)
        for item in db.list_all_leave_requests(manager_id)
    ]


@app.get("/leave-requests/{request_id}/history")
def leave_request_history(
    request_id: int,
    user: dict = Depends(get_current_user),
):
    request = db.get_leave_request(request_id)
    if request is None:
        raise HTTPException(status_code=404, detail="Leave request not found.")
    if user["role"] == "employee" and request["employee_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Leave request not found.")
    if user["role"] == "manager" and request["manager_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Leave request not found.")
    if user["role"] not in {"employee", "manager", "admin"}:
        raise HTTPException(status_code=403, detail="Not authorized.")
    return db.list_leave_request_audit(request_id)


@app.post("/leave-requests/{request_id}/decision")
def decide_leave_request(
    request_id: int,
    body: LeaveDecisionRequest,
    user: dict = Depends(get_current_user),
):
    if user["role"] not in {"manager", "admin"}:
        raise HTTPException(
            status_code=403,
            detail="Only managers and HR can review leave requests.",
        )
    decision = "APPROVED" if body.decision == "approve" else "REJECTED"
    try:
        result = db.decide_leave_request(
            request_id,
            user["id"],
            decision,
            body.comments.strip(),
            body.certificate_verified,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if result is None:
        raise HTTPException(status_code=404, detail="Leave request not found.")
    return leave_workflow.public_leave_request(result)


@app.get("/leave-policy/review")
def leave_policy_review(user: dict = Depends(require_admin)):
    return leave_workflow.policy_review()


@app.get("/documents", response_model=list[DocumentInfo])
def documents(user: dict = Depends(get_current_user)):
    return db.list_documents(user["role"])


@app.post("/upload", response_model=UploadResponse)
def upload(
    file: UploadFile = File(...),
    access: str = Form("employee"),
    user: dict = Depends(require_admin),
):
    if access not in ("employee", "manager", "everyone"):
        raise HTTPException(
            status_code=400,
            detail="access must be 'employee', 'manager', or 'everyone'",
        )

    name = Path(file.filename or "").name
    if not name.lower().endswith(".pdf") or not SAFE_NAME.match(name):
        raise HTTPException(status_code=400, detail="Upload a .pdf file with a simple file name")

    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File is larger than 10 MB")
    if not data.startswith(b"%PDF"):
        raise HTTPException(status_code=400, detail="That file is not a real PDF")

    lowered_name = name.lower()
    if access == "employee" and lowered_name.startswith(("manager__", "everyone__")):
        raise HTTPException(
            status_code=400,
            detail="Employee documents cannot start with a reserved access prefix",
        )
    if access == "manager" and lowered_name.startswith("everyone__"):
        raise HTTPException(
            status_code=400,
            detail="Manager documents cannot start with 'everyone__'",
        )
    if access == "everyone" and lowered_name.startswith("manager__"):
        raise HTTPException(
            status_code=400,
            detail="Everyone documents cannot start with 'manager__'",
        )
    if access == "manager" and not lowered_name.startswith("manager__"):
        name = "manager__" + name
    if access == "everyone" and not lowered_name.startswith("everyone__"):
        name = "everyone__" + name

    dest = POLICY_DIR / name
    dest.write_bytes(data)
    try:
        chunks = add_document(dest, access)
    except ValueError as e:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail=str(e))
    except ModelDailyLimitExceeded as e:
        dest.unlink(missing_ok=True)
        raise HTTPException(
            status_code=429,
            detail=str(e),
            headers={"Retry-After": str(e.retry_after)},
        )
    except Exception:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=502, detail="Could not index the file. Please try again.")

    db.add_document_row(name, access, user["username"], chunks)
    return UploadResponse(filename=name, access=access, chunks=chunks)


@app.get("/tickets/mine", response_model=list[TicketInfo])
def my_tickets(user: dict = Depends(get_current_user)):
    return db.list_tickets(user["id"], "employee")


@app.get("/tickets", response_model=list[TicketInfo])
def all_tickets(user: dict = Depends(get_current_user)):
    return db.list_tickets(user["id"], user["role"])


@app.post("/tickets", status_code=201)
def create_ticket(body: NewTicket, user: dict = Depends(get_current_user)):
    subject = body.subject.strip()
    if len(subject) < 3:
        raise HTTPException(status_code=422, detail="Ticket summary must be at least 3 characters.")
    ticket_id = db.create_ticket(
        user["id"], subject, body.details.strip(),
        body.category, body.priority,
    )
    return {"id": ticket_id}


@app.get("/tickets/{ticket_id}")
def ticket_detail(ticket_id: int, user: dict = Depends(get_current_user)):
    ticket = db.get_ticket(ticket_id)
    if ticket is None or not db.can_access_ticket(ticket_id, user["id"], user["role"]):
        raise HTTPException(status_code=404, detail="Ticket not found")
    participants = db.ticket_participants(ticket_id)
    assigned = any(person["id"] == user["id"] for person in participants)
    can_start = ticket["status"] == "open" and (
        user["role"] == "admin"
        or (
            user["role"] == "manager"
            and (assigned or ticket["user_id"] == user["id"])
        )
    )
    return {
        **ticket,
        "participants": participants,
        "messages": db.list_ticket_messages(ticket_id),
        "can_manage_participants": ticket["user_id"] == user["id"],
        "can_comment": True,
        "can_start": can_start,
        "can_resolve": (
            ticket["user_id"] == user["id"] and ticket["status"] == "in_progress"
        ),
    }


@app.post("/tickets/{ticket_id}/participants")
def add_ticket_participants(
    ticket_id: int,
    body: TicketParticipantsRequest,
    user: dict = Depends(get_current_user),
):
    try:
        participants = db.add_ticket_participants(
            ticket_id, user["id"], body.usernames
        )
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if participants is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return {"participants": participants}


@app.post("/tickets/{ticket_id}/messages", status_code=201)
def add_ticket_message(
    ticket_id: int,
    body: TicketMessageRequest,
    user: dict = Depends(get_current_user),
):
    if not db.can_access_ticket(ticket_id, user["id"], user["role"]):
        raise HTTPException(status_code=404, detail="Ticket not found")
    message = body.message.strip()
    if not message:
        raise HTTPException(status_code=422, detail="Message cannot be blank.")
    message_id = db.add_ticket_message(ticket_id, user["id"], message)
    return {"id": message_id}


@app.patch("/tickets/{ticket_id}")
def set_ticket_status(
    ticket_id: int,
    body: TicketStatusUpdate,
    user: dict = Depends(get_current_user),
):
    try:
        updated = db.update_ticket_status(
            ticket_id, body.status, user["id"], user["role"]
        )
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    if not updated:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return {"id": ticket_id, "status": body.status}


@app.patch("/tickets/{ticket_id}/priority")
def set_ticket_priority(
    ticket_id: int,
    body: TicketPriorityUpdate,
    user: dict = Depends(require_admin),
):
    if not db.update_ticket_priority(ticket_id, body.priority):
        raise HTTPException(status_code=404, detail="Ticket not found")
    return {"id": ticket_id, "priority": body.priority}


@app.get("/users", response_model=list[UserInfo])
def users(user: dict = Depends(require_admin)):
    return db.list_users()


@app.get("/departments", response_model=list[DepartmentInfo])
def departments(user: dict = Depends(require_admin)):
    return db.list_departments()


@app.post("/departments", response_model=DepartmentInfo, status_code=201)
def add_department(body: NewDepartment, user: dict = Depends(require_admin)):
    try:
        department_id = db.create_department(body.name)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return DepartmentInfo(id=department_id, name=body.name.strip())


@app.post("/users", response_model=UserInfo, status_code=201)
def add_user(body: NewUser, user: dict = Depends(require_admin)):
    try:
        new_id = db.create_user(body.username, body.email, body.password, body.role)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return UserInfo(
        id=new_id,
        username=body.username,
        email=body.email,
        role=body.role,
    )


@app.patch("/users/{user_id}/email")
def update_user_email(
    user_id: int, body: UserEmailUpdate, user: dict = Depends(require_admin)
):
    try:
        if not db.set_user_email(user_id, body.email):
            raise HTTPException(status_code=404, detail="User not found")
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"id": user_id, "email": body.email.strip()}


@app.patch("/users/{user_id}/manager")
def assign_reporting_manager(
    user_id: int,
    body: UserManagerUpdate,
    user: dict = Depends(require_admin),
):
    try:
        if not db.set_reporting_manager(user_id, body.manager_id, user["id"]):
            raise HTTPException(status_code=404, detail="User not found.")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {"employee_id": user_id, "manager_id": body.manager_id}


@app.patch("/users/{user_id}/department")
def assign_user_department(
    user_id: int,
    body: UserDepartmentUpdate,
    user: dict = Depends(require_admin),
):
    try:
        if not db.set_user_department(user_id, body.department_id, user["id"]):
            raise HTTPException(status_code=404, detail="User not found.")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {"employee_id": user_id, "department_id": body.department_id}


@app.delete("/users/{user_id}")
def deactivate_user(user_id: int, user: dict = Depends(require_admin)):
    try:
        if not db.set_user_active(user_id, False, user["id"]):
            raise HTTPException(status_code=404, detail="User not found")
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"id": user_id, "is_active": False}


@app.patch("/users/{user_id}/active")
def set_user_active(
    user_id: int,
    body: UserActiveUpdate,
    user: dict = Depends(require_admin),
):
    try:
        if not db.set_user_active(user_id, body.is_active, user["id"]):
            raise HTTPException(status_code=404, detail="User not found")
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"id": user_id, "is_active": body.is_active}


@app.post("/users/{user_id}/password-reset")
def hr_send_password_reset(user_id: int, user: dict = Depends(require_admin)):
    target = db.get_user_by_id(user_id)
    if target is None or not target["is_active"]:
        raise HTTPException(status_code=404, detail="Active user not found")
    if not target["email"]:
        raise HTTPException(
            status_code=409,
            detail="Add an email address to this account before sending a reset code.",
        )
    if not password_email_is_configured():
        raise HTTPException(status_code=503, detail="Password reset email is not configured.")
    try:
        sent = _issue_password_reset_code(target)
    except (EmailConfigurationError, EmailDeliveryError):
        logger.exception("Could not send HR-requested password reset email")
        raise HTTPException(status_code=503, detail="Password reset email could not be sent.")
    if not sent:
        raise HTTPException(
            status_code=429,
            detail="A reset code was sent recently. Wait one minute before requesting another.",
            headers={"Retry-After": "60"},
        )
    return {"message": "Password reset code sent to the user's email."}
