// Shared helpers for all pages. Everything is rendered with textContent, never innerHTML.
const $ = (id) => document.getElementById(id);

const Auth = {
  get() { try { return JSON.parse(sessionStorage.getItem("hr")); } catch (e) { return null; } },
  set(token, me) { try { sessionStorage.setItem("hr", JSON.stringify({ token, me })); } catch (e) {} },
  clear() { try { sessionStorage.removeItem("hr"); } catch (e) {} },
};

function homeFor(role) {
  if (role === "admin") return "/hr";
  if (role === "manager") return "/manager";
  return "/employee";
}

// Returns the session if the user may see this page, otherwise redirects and returns null.
function requireRole(allowed) {
  const s = Auth.get();
  if (!s || !s.token || !s.me) { location.replace("/login"); return null; }
  if (!allowed.includes(s.me.role)) { location.replace(homeFor(s.me.role)); return null; }
  return s;
}

function logout() {
  Auth.clear();
  location.replace("/login");
}

async function api(path, options = {}) {
  const s = Auth.get();
  options.headers = Object.assign({}, options.headers, s && s.token ? { Authorization: "Bearer " + s.token } : {});
  const res = await fetch(path, options);
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && path !== "/login") {
    Auth.clear(); location.replace("/login");
    throw new Error("Session expired. Please sign in again.");
  }
  if (!res.ok) {
    let msg = data.detail || "Request failed";
    if (Array.isArray(msg)) msg = msg.map((m) => m.msg).join("; ");
    throw new Error(msg);
  }
  return data;
}

function el(tag, text, cls) {
  const n = document.createElement(tag);
  if (text !== undefined && text !== null) n.textContent = text;
  if (cls) n.className = cls;
  return n;
}

function cap(s) { return s.charAt(0).toUpperCase() + s.slice(1); }
function statusLabel(s) { return s === "in_progress" ? "In progress" : cap(s); }
function priorityLabel(priority) { return cap(priority); }
function fmtTime(s) {
  const d = new Date(String(s).replace(" ", "T") + "Z");
  return isNaN(d) ? s : d.toLocaleString();
}

// Fills the sidebar user card and wires the sign out button.
function initShell(session) {
  $("meName").textContent = session.me.username;
  $("avatar").textContent = session.me.username.slice(0, 2).toUpperCase();
  $("meRole").textContent = cap(session.me.role);
  $("meRole").className = "badge " + session.me.role;
  $("logout").onclick = logout;
  if ($("createTicketButton")) $("createTicketButton").onclick = openTicketCreateDialog;
  if (!$("changePasswordBtn")) {
    const changePassword = el("button", "Change password", "btn-outline");
    changePassword.id = "changePasswordBtn";
    changePassword.type = "button";
    changePassword.onclick = openPasswordChangeDialog;
    $("logout").parentNode.insertBefore(changePassword, $("logout"));
  }
}

function openTicketCreateDialog() {
  let dialog = $("ticketCreateDialog");
  if (!dialog) {
    dialog = document.createElement("dialog");
    dialog.id = "ticketCreateDialog";
    dialog.className = "ticket-dialog";
    document.body.appendChild(dialog);
  }
  dialog.replaceChildren();

  const heading = el("div", null, "ticket-dialog-heading");
  heading.appendChild(el("h2", "Create a support ticket"));
  const close = el("button", "Close", "btn-outline");
  close.type = "button";
  close.onclick = () => dialog.close();
  heading.appendChild(close);
  dialog.appendChild(heading);

  const form = document.createElement("form");
  form.className = "ticket-create-form";
  const subject = document.createElement("input");
  subject.placeholder = "Short summary";
  subject.setAttribute("aria-label", "Ticket summary");
  subject.minLength = 3;
  subject.maxLength = 160;
  subject.required = true;
  const details = document.createElement("textarea");
  details.placeholder = "Describe what you need help with";
  details.setAttribute("aria-label", "Ticket details");
  details.maxLength = 4000;
  const category = document.createElement("select");
  category.setAttribute("aria-label", "Ticket category");
  ["Leave", "Payroll", "Benefits", "Workplace policy", "Other"].forEach((value) => {
    category.appendChild(el("option", value)).value = value;
  });
  const priority = document.createElement("select");
  priority.setAttribute("aria-label", "Ticket priority");
  ["low", "normal", "high", "urgent"].forEach((value) => {
    priority.appendChild(el("option", priorityLabel(value))).value = value;
  });
  priority.value = "normal";
  const error = el("p", "", "error");
  error.setAttribute("role", "alert");
  const submit = el("button", "Submit ticket", "btn");
  submit.type = "submit";
  form.append(
    el("label", "Summary"), subject,
    el("label", "Details"), details,
    el("label", "Category"), category,
    el("label", "Priority"), priority,
    error, submit
  );
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    submit.disabled = true;
    error.textContent = "";
    try {
      const result = await api("/tickets", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          subject: subject.value.trim(),
          details: details.value.trim(),
          category: category.value,
          priority: priority.value,
        }),
      });
      dialog.close();
      if (typeof refreshTickets === "function") await refreshTickets();
      if (typeof loadTickets === "function") await loadTickets();
      openTicketDialog(result.id);
    } catch (requestError) {
      error.textContent = requestError.message;
      submit.disabled = false;
    }
  });
  dialog.appendChild(form);
  if (!dialog.open) dialog.showModal();
  subject.focus();
}

async function openTicketDialog(ticketId) {
  let dialog = $("ticketDialog");
  if (!dialog) {
    dialog = document.createElement("dialog");
    dialog.id = "ticketDialog";
    dialog.className = "ticket-dialog";
    document.body.appendChild(dialog);
  }
  if (!dialog.open) dialog.showModal();
  dialog.replaceChildren(el("p", "Loading ticket..."));

  try {
    const ticket = await api("/tickets/" + ticketId);
    dialog.replaceChildren();

    const heading = el("div", null, "ticket-dialog-heading");
    heading.appendChild(el("h2", "#" + ticket.id + " " + ticket.subject));
    const close = el("button", "Close", "btn-outline");
    close.type = "button";
    close.onclick = () => dialog.close();
    heading.appendChild(close);
    dialog.appendChild(heading);

    dialog.appendChild(el("p", ticket.details || "No details provided.", "ticket-details"));
    dialog.appendChild(el("p", "Created by " + ticket.username + " · " + statusLabel(ticket.status), "hint"));
    const metadata = el("div", null, "ticket-metadata");
    metadata.appendChild(el("span", ticket.category, "ticket-category"));
    metadata.appendChild(el("span", priorityLabel(ticket.priority), "ticket-priority priority-" + ticket.priority));
    metadata.appendChild(el("span", "Last updated " + fmtTime(ticket.updated_at || ticket.created_at), "hint"));
    if (Auth.get().me.role === "admin") {
      const prioritySelect = document.createElement("select");
      prioritySelect.setAttribute("aria-label", "Adjust ticket priority");
      ["low", "normal", "high", "urgent"].forEach((value) => {
        const option = el("option", priorityLabel(value));
        option.value = value;
        option.selected = value === ticket.priority;
        prioritySelect.appendChild(option);
      });
      prioritySelect.onchange = () => updateTicketPriority(ticketId, prioritySelect.value);
      metadata.appendChild(prioritySelect);
    }
    dialog.appendChild(metadata);

    const people = document.createElement("section");
    people.appendChild(el("h3", "Assigned people"));
    people.appendChild(el(
      "p",
      ticket.participants.length
        ? ticket.participants.map((person) => person.username).join(", ")
        : "No additional people assigned."
    ));
    if (ticket.can_manage_participants) {
      const assign = document.createElement("form");
      assign.className = "ticket-inline-form";
      const names = document.createElement("input");
      names.placeholder = "Usernames, separated by commas";
      names.setAttribute("aria-label", "Usernames to assign");
      names.required = true;
      const button = el("button", "Add people", "btn");
      button.type = "submit";
      assign.append(names, button);
      assign.addEventListener("submit", async (event) => {
        event.preventDefault();
        button.disabled = true;
        try {
          await api("/tickets/" + ticketId + "/participants", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              usernames: names.value.split(",").map((name) => name.trim()).filter(Boolean),
            }),
          });
          await openTicketDialog(ticketId);
        } catch (error) {
          alert(error.message);
          button.disabled = false;
        }
      });
      people.appendChild(assign);
    }
    dialog.appendChild(people);

    const thread = document.createElement("section");
    thread.appendChild(el("h3", "Messages"));
    const messages = el("div", null, "ticket-messages");
    if (ticket.messages.length) {
      ticket.messages.forEach((message) => {
        const ownMessage = message.username === Auth.get().me.username;
        const item = el("article", null, "ticket-message" + (ownMessage ? " own" : ""));
        item.appendChild(el("strong", message.username + " · " + fmtTime(message.created_at)));
        item.appendChild(el("p", message.message));
        messages.appendChild(item);
      });
    } else {
      messages.appendChild(el("p", "No messages yet.", "hint"));
    }
    thread.appendChild(messages);

    const reply = document.createElement("form");
    reply.className = "ticket-reply";
    const message = document.createElement("textarea");
    message.placeholder = "Write a message";
    message.setAttribute("aria-label", "Ticket message");
    message.maxLength = 2000;
    message.required = true;
    const send = el("button", "Send message", "btn");
    send.type = "submit";
    reply.append(message, send);
    reply.addEventListener("submit", async (event) => {
      event.preventDefault();
      send.disabled = true;
      try {
        await api("/tickets/" + ticketId + "/messages", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ message: message.value }),
        });
        await openTicketDialog(ticketId);
      } catch (error) {
        alert(error.message);
        send.disabled = false;
      }
    });
    thread.appendChild(reply);
    dialog.appendChild(thread);

    const actions = el("div", null, "ticket-dialog-actions");
    if (ticket.can_start) {
      const start = el("button", "Take into progress", "btn");
      start.type = "button";
      start.onclick = () => updateTicketStatus(ticketId, "in_progress");
      actions.appendChild(start);
    }
    if (ticket.can_resolve) {
      const resolve = el("button", "Resolve ticket", "btn");
      resolve.type = "button";
      resolve.onclick = () => updateTicketStatus(ticketId, "resolved");
      actions.appendChild(resolve);
    }
    dialog.appendChild(actions);
  } catch (error) {
    dialog.replaceChildren(el("p", error.message, "error"));
  }
}

async function openLeaveDetails(request) {
  let dialog = $("leaveDetailsDialog");
  if (!dialog) {
    dialog = document.createElement("dialog");
    dialog.id = "leaveDetailsDialog";
    dialog.className = "ticket-dialog leave-details-dialog";
    document.body.appendChild(dialog);
  }
  if (!dialog.open) dialog.showModal();
  dialog.replaceChildren(el("p", "Loading request details..."));

  try {
    const history = await api("/leave-requests/" + request.id + "/history");
    dialog.replaceChildren();

    const heading = el("div", null, "ticket-dialog-heading");
    heading.appendChild(el("h2", request.request_id + " · Leave request"));
    const close = el("button", "Close", "btn-outline");
    close.type = "button";
    close.onclick = () => dialog.close();
    heading.appendChild(close);
    dialog.appendChild(heading);

    const status = request.status === "PENDING_APPROVAL"
      ? "Pending approval"
      : request.status.toLowerCase().replace(/_/g, " ").replace(/^\w/, (letter) => letter.toUpperCase());
    const statusClass = request.status === "PENDING_APPROVAL" ? "pending" : request.status.toLowerCase();
    const summary = el("div", null, "leave-detail-summary");
    summary.appendChild(el("span", status, "leave-table-status " + statusClass));
    summary.appendChild(el("span", (request.leave_type_name || request.leave_type) + " · " + request.leave_days + " days", "hint"));
    dialog.appendChild(summary);

    const details = el("div", null, "leave-detail-grid");
    const detail = (label, value) => {
      const item = el("div", null, "leave-detail-item");
      item.appendChild(el("span", label, "hint"));
      item.appendChild(el("strong", value || "Not available"));
      return item;
    };
    if (request.employee_username) details.appendChild(detail("Employee", request.employee_username));
    details.appendChild(detail("Dates", request.start_date + " to " + request.end_date));
    details.appendChild(detail("Reporting manager", request.manager_username || "Unassigned"));
    details.appendChild(detail("Submitted", request.created_at || "Not available"));
    details.appendChild(detail("Emergency request", request.is_emergency ? "Yes" : "No"));
    details.appendChild(detail(
      "Medical certificate",
      request.certificate_required
        ? (request.certificate_verified ? "Required · verified" : "Required · not verified")
        : "Not required"
    ));
    if (request.approver_username) details.appendChild(detail("Decision by", request.approver_username));
    if (request.decision_comments) details.appendChild(detail("Decision note", request.decision_comments));
    dialog.appendChild(details);

    const timeline = document.createElement("section");
    timeline.appendChild(el("h3", "Request history"));
    if (history.length) {
      const events = el("div", null, "leave-timeline");
      history.forEach((event) => {
        const row = el("div", null, "leave-timeline-event");
          const action = event.action.replace(/_/g, " ");
          row.appendChild(el(
            "strong",
            action + (event.actor_username ? " · " + event.actor_username : "")
          ));
        row.appendChild(el("span", fmtTime(event.created_at), "hint"));
        if (event.details && event.details.comments) {
          row.appendChild(el("p", event.details.comments));
        }
        events.appendChild(row);
      });
      timeline.appendChild(events);
    } else {
      timeline.appendChild(el("p", "No history is available yet.", "hint"));
    }
    dialog.appendChild(timeline);
  } catch (error) {
    dialog.replaceChildren(
      el("p", error.message, "error"),
      el("button", "Close", "btn-outline")
    );
    dialog.querySelector("button").onclick = () => dialog.close();
  }
}

async function updateTicketStatus(ticketId, status) {
  try {
    await api("/tickets/" + ticketId, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status }),
    });
    await openTicketDialog(ticketId);
    if (typeof loadTickets === "function") loadTickets();
    if (typeof refreshTickets === "function") refreshTickets();
  } catch (error) {
    alert(error.message);
  }
}

async function updateTicketPriority(ticketId, priority) {
  try {
    await api("/tickets/" + ticketId + "/priority", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ priority }),
    });
    await openTicketDialog(ticketId);
    if (typeof loadTickets === "function") await loadTickets();
    if (typeof refreshTickets === "function") await refreshTickets();
  } catch (error) {
    alert(error.message);
    await openTicketDialog(ticketId);
  }
}

function openPasswordChangeDialog() {
  let dialog = $("passwordDialog");
  if (!dialog) {
    dialog = document.createElement("dialog");
    dialog.id = "passwordDialog";
    dialog.className = "ticket-dialog";
    const heading = el("div", null, "ticket-dialog-heading");
    heading.appendChild(el("h2", "Change password"));
    const close = el("button", "Close", "btn-outline");
    close.type = "button";
    close.onclick = () => dialog.close();
    heading.appendChild(close);

    const form = document.createElement("form");
    form.className = "password-change-form";
    const current = document.createElement("input");
    current.type = "password";
    current.placeholder = "Current password";
    current.autocomplete = "current-password";
    current.required = true;
    const next = document.createElement("input");
    next.type = "password";
    next.placeholder = "New password (at least 8 characters)";
    next.autocomplete = "new-password";
    next.minLength = 8;
    next.required = true;
    const error = el("div", null, "error");
    const save = el("button", "Update password", "btn");
    save.type = "submit";
    form.append(current, next, error, save);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      error.textContent = "";
      error.className = "error";
      save.disabled = true;
      try {
        const result = await api("/password/change", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            current_password: current.value,
            new_password: next.value,
          }),
        });
        error.className = "ok";
        error.textContent = result.message + " Please sign in again.";
        current.value = "";
        next.value = "";
        setTimeout(() => {
          Auth.clear();
          location.replace("/login");
        }, 1500);
      } catch (reason) {
        error.textContent = reason.message;
      }
      save.disabled = false;
    });
    dialog.append(heading, form);
    document.body.appendChild(dialog);
  }
  if (!dialog.open) dialog.showModal();
}
