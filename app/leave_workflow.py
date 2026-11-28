import logging
import re
from datetime import date, timedelta

from app import db
from app.leave_policy import inspect_leave_policies


_TYPE_ALIASES = {
    "CASUAL": "CASUAL",
    "CASUAL LEAVE": "CASUAL",
    "SICK": "SICK",
    "SICK LEAVE": "SICK",
    "EARNED": "EARNED",
    "EARNED LEAVE": "EARNED",
}
_TYPE_NAMES = {
    "CASUAL": "Casual Leave",
    "SICK": "Sick Leave",
    "EARNED": "Earned Leave",
}
logger = logging.getLogger(__name__)


def _read_policy():
    try:
        return inspect_leave_policies()
    except (OSError, UnicodeError):
        logger.exception("Could not read the leave policy documents")
        return None


def normalize_leave_type(value):
    if not isinstance(value, str):
        return None
    return _TYPE_ALIASES.get(value.strip().upper())


def _parse_iso_date(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        return None


def _emergency_from_text(text, previous=False):
    normalized = text.casefold()
    if re.search(
        r"\bnot an emergency\b|\bisn't an emergency\b|\bis not an emergency\b|"
        r"\bno longer an emergency\b|\bno emergency\b",
        normalized,
    ):
        return False
    if re.search(r"\bemergency\b", normalized):
        return True
    return previous


def _count_weekdays(start: date, end: date) -> int:
    count = 0
    current = start
    while current <= end:
        if current.weekday() < 5:
            count += 1
        current += timedelta(days=1)
    return count


def _request_public_id(request_id) -> str:
    return f"LV-{int(request_id):04d}"


def _date_label(value):
    return date.fromisoformat(value).strftime("%B %d, %Y").replace(" 0", " ")


def ensure_current_balance(user_id, policy=None):
    policy = policy or _read_policy()
    if policy is None:
        return None
    if policy["review_required"]:
        return None
    rules = policy["rules"]
    entitlements = [rules.get(code) for code in ("CASUAL", "SICK", "EARNED")]
    if any(value is None for value in entitlements):
        return None
    return db.get_leave_balance(user_id)


def get_workflow_for_user(user):
    workflow = db.get_active_leave_workflow(user["id"])
    if workflow is None:
        return None
    return {
        "intent": workflow["intent"],
        "slots": workflow["slots"],
        "workflow_status": workflow["workflow_status"],
        "request_id": (
            _request_public_id(workflow["leave_request_id"])
            if workflow["leave_request_id"] is not None
            else None
        ),
        "last_prompt": workflow["last_prompt"],
    }


def _save_workflow(user, slots, status, message, request_status, days=None, cert=False):
    session_id, request_id = db.save_leave_workflow(
        user_id=user["id"],
        slots=slots,
        workflow_status=status,
        last_prompt=message,
        leave_type=slots.get("leave_type"),
        start_date=slots.get("start_date"),
        end_date=slots.get("end_date"),
        leave_days=days,
        is_emergency=bool(slots.get("is_emergency")),
        certificate_required=cert,
        request_status=request_status,
    )
    return {
        "reply": message,
        "workflow_status": status,
        "request_id": _request_public_id(request_id),
        "slots": slots,
    }


def _missing_fields(slots):
    missing = []
    if not slots.get("start_date") or not slots.get("end_date"):
        missing.append("dates")
    if not slots.get("leave_type"):
        missing.append("leave_type")
    return missing


def _prompt_for_missing(slots):
    missing = _missing_fields(slots)
    if "dates" in missing:
        return "What are your start and end dates? Please give the dates in YYYY-MM-DD format."
    if "leave_type" in missing:
        return "Which type of leave would you like: Casual Leave, Sick Leave, or Earned Leave?"
    return ""


def create_leave_draft(user, args, current_message="", is_emergency=None):
    """Merge model-extracted slots with persisted state; server owns identity and validation."""
    existing = db.get_active_leave_workflow(user["id"])
    slots = dict(existing["slots"]) if existing else {}

    invalid_leave_type = False
    if "leave_type" in args and args["leave_type"] is not None:
        leave_type = normalize_leave_type(args["leave_type"])
        if leave_type is None:
            invalid_leave_type = True
        else:
            slots["leave_type"] = leave_type

    invalid_date = False
    for field in ("start_date", "end_date"):
        if field in args and args[field] is not None:
            parsed = _parse_iso_date(args[field])
            if parsed is None:
                invalid_date = True
            else:
                slots[field] = parsed
    if is_emergency is None:
        slots["is_emergency"] = _emergency_from_text(
            current_message, bool(slots.get("is_emergency"))
        )
    else:
        slots["is_emergency"] = bool(is_emergency)

    if invalid_leave_type:
        message = "Please choose Casual Leave, Sick Leave, or Earned Leave."
        return _save_workflow(user, slots, "collecting_details", message, "DRAFT")
    if invalid_date:
        message = "I couldn't understand one of those dates. Please provide both dates as YYYY-MM-DD."
        return _save_workflow(user, slots, "collecting_details", message, "DRAFT")

    missing_prompt = _prompt_for_missing(slots)
    if missing_prompt:
        return _save_workflow(user, slots, "collecting_details", missing_prompt, "DRAFT")
    _save_workflow(
        user, slots, "validating", "Checking the request against the current policy.",
        "DRAFT"
    )
    return validate_leave_request(user)


def validate_leave_request(user, today=None):
    workflow = db.get_active_leave_workflow(user["id"])
    if workflow is None:
        return {"reply": "Start by telling me your leave type and dates.", "workflow_status": "idle"}
    slots = dict(workflow["slots"])
    missing_prompt = _prompt_for_missing(slots)
    if missing_prompt:
        return _save_workflow(user, slots, "collecting_details", missing_prompt, "DRAFT")

    policy = _read_policy()
    if policy is None:
        message = "I couldn't read the leave policy documents. No request was submitted; please retry or contact HR."
        return _save_workflow(user, slots, "policy_unavailable", message, "DRAFT")
    if policy["review_required"]:
        message = (
            "I can't validate this request because the leave policy documents conflict "
            "or contain invalid metadata. HR review is required."
        )
        return _save_workflow(user, slots, "policy_review", message, "DRAFT")
    if ensure_current_balance(user["id"], policy) is None:
        message = "The current policy is missing a leave entitlement or conflicts with another document. HR review is required."
        return _save_workflow(user, slots, "policy_review", message, "DRAFT")

    leave_type = slots["leave_type"]
    start = date.fromisoformat(slots["start_date"])
    end = date.fromisoformat(slots["end_date"])
    today = today or date.today()
    if end < start:
        message = "The end date must be on or after the start date. Please correct the dates."
        return _save_workflow(user, slots, "collecting_details", message, "DRAFT")
    if start < today:
        message = "Leave can't be requested for a past date. Please correct the dates."
        return _save_workflow(user, slots, "collecting_details", message, "DRAFT")
    days = _count_weekdays(start, end)
    if days == 0:
        message = "That date range contains no weekdays. Please provide dates that include at least one weekday."
        return _save_workflow(user, slots, "collecting_details", message, "DRAFT")

    required_notice = policy["rules"].get("advance_notice_days")
    if required_notice is None:
        message = "The current leave policy does not state an advance-notice rule clearly. HR review is required."
        return _save_workflow(user, slots, "policy_review", message, "DRAFT")
    required_notice = int(required_notice)
    if (
        (start - today).days < required_notice
        and not slots.get("is_emergency")
    ):
        message = (
            f"Policy requires at least {required_notice} calendar days' notice, except for emergencies. "
            "If this is an emergency, tell me; otherwise please change the dates."
        )
        return _save_workflow(user, slots, "collecting_details", message, "DRAFT")

    approval_rule = policy["rules"].get("approval", "").casefold()
    if "manager" not in approval_rule:
        message = "The current policy does not clearly identify an approver. HR review is required."
        return _save_workflow(user, slots, "policy_review", message, "DRAFT")
    employee = db.get_user_by_id(user["id"])
    manager = db.get_user_by_id(employee["manager_id"]) if employee and employee.get("manager_id") else None
    if (
        employee is None or employee["role"] not in {"employee", "manager"} or manager is None
        or manager["role"] != "manager" or not manager["is_active"]
    ):
        message = "HR must assign an active reporting manager to your account before you can submit leave."
        return _save_workflow(user, slots, "manager_required", message, "DRAFT")

    balance = db.available_leave_balance(user["id"], leave_type)
    if balance is None:
        message = "I couldn't find a leave balance for this account. Please contact HR."
        return _save_workflow(user, slots, "needs_hr", message, "DRAFT")
    if days > balance:
        message = (
            f"This request is for {days} weekdays, but you have only {balance} "
            f"{_TYPE_NAMES[leave_type]} days available. Please change the dates or contact HR."
        )
        return _save_workflow(user, slots, "collecting_details", message, "DRAFT")
    if db.has_leave_overlap(user["id"], workflow["leave_request_id"], slots["start_date"], slots["end_date"]):
        message = "Those dates overlap another pending or approved leave request. Please correct them."
        return _save_workflow(user, slots, "collecting_details", message, "DRAFT")

    certificate_limit = policy["rules"].get("sick_certificate_after_days")
    certificate_required = (
        leave_type == "SICK"
        and certificate_limit is not None
        and (end - start).days + 1 > int(certificate_limit)
    )
    remaining = balance - days
    message = (
        "Your request meets the current policy checks. Please review and confirm:\n"
        f"- Leave type: {_TYPE_NAMES[leave_type]}\n"
        f"- Start date: {_date_label(slots['start_date'])}\n"
        f"- End date: {_date_label(slots['end_date'])}\n"
        f"- Total: {days} weekdays\n"
        f"- Balance after approval: {remaining} days\n"
    )
    if certificate_required:
        message += (
            "- A medical certificate is required by policy for this sick-leave duration; "
            "your manager must verify it before approval.\n"
        )
    message += 'Reply "Yes, submit" to send it to your reporting manager, or "Cancel".'
    result = _save_workflow(
        user,
        slots,
        "awaiting_confirmation",
        message,
        "AWAITING_CONFIRMATION",
        days=days,
        cert=certificate_required,
    )
    allowed_access = {"employee", "manager"} if user["role"] in {"manager", "admin"} else {"employee"}
    result["sources"] = sorted({
        source["source"]
        for source in policy["sources"]
        if source["current"]
        and source["access"] in allowed_access
        and source["rules"].get("advance_notice_days") is not None
    })
    return result


def is_explicit_confirmation(message):
    return bool(re.fullmatch(
        r"\s*(?:yes|yes,?\s*(?:submit|please)|confirm|confirm submission|"
        r"submit|submit it|go ahead|proceed|do it)[.! ]*\s*",
        message,
        flags=re.IGNORECASE,
    ))


def is_cancellation(message):
    return bool(re.fullmatch(
        r"\s*(?:cancel|cancel request|never mind|nevermind|stop|no|no thanks|"
        r"don't submit|do not submit)[.! ]*\s*",
        message,
        flags=re.IGNORECASE,
    ))


def cancel_leave_workflow(user):
    workflow = db.get_active_leave_workflow(user["id"])
    if workflow is None:
        return {"reply": "There is no active leave request to cancel.", "workflow_status": "idle"}
    db.close_leave_workflow(workflow["session_id"], user["id"], "CANCELLED")
    return {"reply": "Your unsubmitted leave request has been cancelled.", "workflow_status": "cancelled"}


def submit_confirmed_leave(user, message):
    workflow = db.get_active_leave_workflow(user["id"])
    if workflow is None or workflow["workflow_status"] != "awaiting_confirmation":
        return None
    if not is_explicit_confirmation(message):
        return None
    request = db.submit_leave_request(
        workflow["leave_request_id"], user["id"], explicit_confirmation=True
    )
    return {
        "reply": (
            f"Your leave request {_request_public_id(request['id'])} has been submitted "
            "and is pending approval from your reporting manager."
        ),
        "workflow_status": "submitted",
        "request_id": _request_public_id(request["id"]),
    }


def get_leave_status(user, request_id=None):
    workflow = db.get_active_leave_workflow(user["id"])
    if not request_id and workflow:
        request_id = workflow["leave_request_id"]
    if isinstance(request_id, str):
        match = re.fullmatch(r"(?:LV-)?(\d+)", request_id.strip(), re.IGNORECASE)
        if not match:
            return {"reply": "Please provide a leave request ID such as LV-1001."}
        request_id = int(match.group(1))
    if request_id is None:
        requests = db.list_employee_leave_requests(user["id"])
        if not requests:
            return {"reply": "You don't have any submitted leave requests yet."}
        request_id = requests[0]["id"]
    request = db.get_employee_leave_request(int(request_id), user["id"])
    if request is None:
        return {"reply": "I couldn't find that leave request for your account."}
    reply = (
        f"Request {_request_public_id(request['id'])}: {request['status'].replace('_', ' ').lower()} "
        f"({_TYPE_NAMES.get(request['leave_type'], request['leave_type'])}, "
        f"{request['start_date']} to {request['end_date']})."
    )
    if request["status"] == "REJECTED" and request.get("decision_comments"):
        reply += " Manager's note: " + request["decision_comments"]
    return {
        "reply": reply,
        "request_id": _request_public_id(request["id"]),
        "status": request["status"],
    }


def policy_review():
    return inspect_leave_policies()


def public_leave_request(request):
    result = dict(request)
    if "id" in result:
        result["request_id"] = _request_public_id(result["id"])
    if "leave_type" in result and result["leave_type"]:
        result["leave_type_name"] = _TYPE_NAMES.get(
            result["leave_type"], result["leave_type"]
        )
    return result
