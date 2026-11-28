import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from app import db
from app.auth import hash_password, hash_reset_code, verify_password


class AccountTicketWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_path = db.DB_PATH
        db.DB_PATH = Path(self.temp_dir.name) / "hr.db"
        db.init_db()

    def tearDown(self):
        db.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def test_document_access_migration_preserves_rows_and_filters_everyone(self):
        with db.connect() as conn:
            conn.execute("DROP TABLE documents")
            conn.execute(
                "CREATE TABLE documents ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "filename TEXT UNIQUE NOT NULL, "
                "access TEXT NOT NULL CHECK (access IN ('employee', 'manager')), "
                "uploaded_by TEXT NOT NULL, chunks INTEGER NOT NULL, "
                "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
            conn.execute(
                "INSERT INTO documents (filename, access, uploaded_by, chunks) "
                "VALUES ('existing.pdf', 'employee', 'hr_admin', 2)"
            )

        db.init_db()
        db.add_document_row("manager.pdf", "manager", "hr_admin", 1)
        db.add_document_row("public.pdf", "everyone", "hr_admin", 3)

        employee_files = {item["filename"] for item in db.list_documents("employee")}
        manager_files = {item["filename"] for item in db.list_documents("manager")}
        hr_files = {item["filename"] for item in db.list_documents("admin")}

        self.assertEqual(employee_files, {"existing.pdf", "public.pdf"})
        self.assertEqual(
            manager_files,
            {"existing.pdf", "manager.pdf", "public.pdf"},
        )
        self.assertEqual(hr_files, manager_files)

    def test_upload_everyone_option_persists_access_in_filename(self):
        from app import main

        upload_dir = Path(self.temp_dir.name) / "uploads"
        upload_dir.mkdir()
        hr_user = db.get_user_by_username("hr_admin")
        upload = main.UploadFile(
            filename="shared.pdf",
            file=BytesIO(b"%PDF-1.7"),
        )

        with (
            patch.object(main, "POLICY_DIR", upload_dir),
            patch.object(main, "add_document", return_value=2) as add_document,
            patch.object(db, "add_document_row") as add_document_row,
        ):
            result = main.upload(upload, access="everyone", user=hr_user)

        self.assertEqual(result.filename, "everyone__shared.pdf")
        self.assertEqual(result.access, "everyone")
        self.assertEqual(add_document.call_args.args[1], "everyone")
        self.assertEqual(add_document_row.call_args.args[:2], ("everyone__shared.pdf", "everyone"))

    def test_existing_database_is_migrated_without_losing_tickets(self):
        db.DB_PATH = Path(self.temp_dir.name) / "legacy.db"
        with db.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL
                );
                CREATE TABLE tickets (
                    id INTEGER PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    subject TEXT NOT NULL,
                    details TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'open',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE chat_messages (
                    id INTEGER PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    sender TEXT NOT NULL,
                    message TEXT NOT NULL,
                    sources_json TEXT NOT NULL DEFAULT '[]',
                    tools_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                INSERT INTO users VALUES (1, 'legacy', 'hash', 'employee');
                INSERT INTO tickets VALUES (1, 1, 'Old ticket', 'Keep this', 'open', CURRENT_TIMESTAMP);
                INSERT INTO chat_messages (user_id, sender, message)
                VALUES (1, 'assistant', 'Old saved reply');
                """
            )

        db.init_db()

        user = db.get_user_by_username("legacy")
        self.assertEqual(user["email"], None)
        self.assertEqual(user["is_active"], 1)
        self.assertEqual(user["auth_version"], 0)
        self.assertIsNone(user["manager_id"])
        self.assertIsNone(user["department_id"])
        ticket = db.get_ticket(1)
        self.assertEqual(ticket["subject"], "Old ticket")
        self.assertEqual(ticket["details"], "Keep this")
        self.assertEqual(ticket["category"], "Other")
        self.assertEqual(ticket["priority"], "normal")
        self.assertEqual(ticket["updated_at"], ticket["created_at"])
        self.assertEqual(db.list_chat_messages(1)[0]["message"], "Old saved reply")
        self.assertEqual(db.list_chat_messages(1)[0]["citations"], [])
        migrated_chats = db.list_chat_conversations(user["id"])
        self.assertEqual(len(migrated_chats), 1)
        self.assertEqual(migrated_chats[0]["title"], "Previous chat")
        self.assertEqual(
            db.list_chat_messages(
                user["id"], conversation_id=migrated_chats[0]["id"]
            )[0]["message"],
            "Old saved reply",
        )

    def test_ticket_metadata_latest_activity_and_hr_priority_updates(self):
        from app import main

        creator = db.get_user_by_username("alice")
        manager_id = db.create_user(
            "ticket_manager", "ticket-manager@example.com", "password123", "manager"
        )
        created = main.create_ticket(
            main.NewTicket(
                subject="Payroll question",
                details="Missing payment",
                category="Payroll",
                priority="urgent",
            ),
            creator,
        )
        ticket_id = created["id"]
        with db.connect() as conn:
            conn.execute(
                "UPDATE tickets SET updated_at = '2000-01-01 00:00:00' WHERE id = ?",
                (ticket_id,),
            )

        db.add_ticket_message(ticket_id, manager_id, "I am checking this.")

        ticket = db.get_ticket(ticket_id)
        listed = db.list_tickets(creator["id"], "employee")[0]
        ticket_info = main.TicketInfo(**listed)
        self.assertEqual(ticket_info.category, "Payroll")
        self.assertEqual(ticket_info.priority, "urgent")
        self.assertEqual(ticket["category"], "Payroll")
        self.assertEqual(ticket["priority"], "urgent")
        self.assertEqual(ticket["last_message"], "I am checking this.")
        self.assertEqual(ticket["last_message_by"], "ticket_manager")
        self.assertEqual(ticket["last_message_at"], ticket["updated_at"])
        self.assertEqual(listed["last_message"], ticket["last_message"])
        self.assertTrue(db.update_ticket_priority(ticket_id, "high"))
        self.assertEqual(db.get_ticket(ticket_id)["priority"], "high")
        self.assertFalse(db.update_ticket_priority(99999, "high"))

        with self.assertRaisesRegex(ValueError, "valid ticket priority"):
            db.create_ticket(creator["id"], "Invalid priority", priority="critical")

    def test_ticket_api_creation_and_admin_only_priority_adjustment(self):
        from fastapi.testclient import TestClient

        from app import main
        from app.auth import create_token

        employee = db.get_user_by_username("alice")
        admin = db.get_user_by_username("hr_admin")
        client = TestClient(main.app)
        employee_headers = {"Authorization": "Bearer " + create_token(employee)}
        admin_headers = {"Authorization": "Bearer " + create_token(admin)}

        created = client.post(
            "/tickets",
            headers=employee_headers,
            json={
                "subject": "Payroll question",
                "details": "Missing payment",
                "category": "Payroll",
                "priority": "high",
            },
        )
        self.assertEqual(created.status_code, 201)
        ticket_id = created.json()["id"]
        invalid = client.post(
            "/tickets",
            headers=employee_headers,
            json={"subject": "   "},
        )
        self.assertEqual(invalid.status_code, 422)

        denied = client.patch(
            f"/tickets/{ticket_id}/priority",
            headers=employee_headers,
            json={"priority": "urgent"},
        )
        self.assertEqual(denied.status_code, 403)
        updated = client.patch(
            f"/tickets/{ticket_id}/priority",
            headers=admin_headers,
            json={"priority": "urgent"},
        )
        self.assertEqual(updated.status_code, 200)

        listed = client.get("/tickets/mine", headers=employee_headers)
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.json()[0]["category"], "Payroll")
        self.assertEqual(listed.json()[0]["priority"], "urgent")

    def test_deactivation_preserves_account_and_ticket(self):
        owner = db.get_user_by_username("alice")
        ticket_id = db.create_ticket(owner["id"], "Leave question")
        previous_version = db.get_user_auth_state(owner["id"])["auth_version"]

        self.assertTrue(db.set_user_active(owner["id"], False, actor_id=999))

        self.assertFalse(db.is_user_active(owner["id"]))
        self.assertGreater(
            db.get_user_auth_state(owner["id"])["auth_version"], previous_version
        )
        self.assertEqual(db.get_ticket(ticket_id)["subject"], "Leave question")

    def test_user_emails_are_unique_case_insensitively(self):
        db.set_user_email(db.get_user_by_username("alice")["id"], "alice@example.com")
        with self.assertRaisesRegex(ValueError, "already exists"):
            db.create_user(
                "another_user", "ALICE@example.com", "password123", "employee"
            )

    def test_ticket_visibility_assignments_messages_and_status_permissions(self):
        creator = db.get_user_by_username("alice")
        hr = db.get_user_by_username("hr_admin")
        manager_id = db.create_user(
            "assigned_manager", "manager@example.com", "password123", "manager"
        )
        outsider_id = db.create_user(
            "other_user", "other@example.com", "password123", "employee"
        )
        ticket_id = db.create_ticket(creator["id"], "Payroll issue", "Details")

        db.add_ticket_participants(ticket_id, creator["id"], ["assigned_manager"])
        self.assertEqual(len(db.list_tickets(manager_id, "manager")), 1)
        self.assertEqual(db.list_tickets(outsider_id, "employee"), [])
        self.assertEqual(len(db.list_tickets(hr["id"], "admin")), 1)

        with self.assertRaises(PermissionError):
            db.update_ticket_status(ticket_id, "resolved", hr["id"], "admin")
        with db.connect() as conn:
            conn.execute(
                "UPDATE tickets SET updated_at = '2000-01-01 00:00:00' WHERE id = ?",
                (ticket_id,),
            )
        self.assertTrue(
            db.update_ticket_status(ticket_id, "in_progress", manager_id, "manager")
        )
        self.assertNotEqual(db.get_ticket(ticket_id)["updated_at"], "2000-01-01 00:00:00")
        with self.assertRaises(PermissionError):
            db.update_ticket_status(ticket_id, "resolved", manager_id, "manager")
        self.assertTrue(
            db.update_ticket_status(ticket_id, "resolved", creator["id"], "employee")
        )

        db.add_ticket_message(ticket_id, manager_id, "I am reviewing this.")
        self.assertEqual(db.list_ticket_messages(ticket_id)[0]["message"], "I am reviewing this.")

    def test_reset_code_expires_is_one_time_and_changes_password(self):
        user = db.get_user_by_username("alice")
        code = "12345678"
        now = 1_000_000
        self.assertTrue(
            db.store_password_reset_code(
                user["id"], hash_reset_code(user["id"], code), now, 900
            )
        )

        self.assertTrue(
            db.consume_password_reset_code(
                user["id"],
                hash_reset_code(user["id"], code),
                hash_password("new-password123"),
                now + 1,
            )
        )
        self.assertTrue(
            verify_password(
                "new-password123", db.get_user_by_id(user["id"])["password_hash"]
            )
        )
        self.assertFalse(
            db.consume_password_reset_code(
                user["id"],
                hash_reset_code(user["id"], code),
                hash_password("another-password123"),
                now + 2,
            )
        )

    def test_only_ticket_creator_can_assign_active_users(self):
        creator = db.get_user_by_username("alice")
        manager = db.get_user_by_username("bob")
        ticket_id = db.create_ticket(creator["id"], "HR question")

        with self.assertRaises(PermissionError):
            db.add_ticket_participants(ticket_id, manager["id"], ["hr_admin"])

    def test_agent_prepares_ticket_for_review_without_creating_it(self):
        from types import SimpleNamespace

        from app import agent

        alice = db.get_user_by_username("alice")
        before = db.list_tickets(alice["id"], "employee")
        response = SimpleNamespace(function_calls=[
            SimpleNamespace(
                name="prepare_ticket",
                args={
                    "subject": "Leave balance correction",
                    "details": "Please review my current leave balance.",
                },
            )
        ])

        with patch.object(agent, "generate", return_value=response) as generate:
            result = agent.run_agent("Please raise a ticket with HR.", alice)

        self.assertEqual(
            result["ticket_draft"],
            {
                "subject": "Leave balance correction",
                "details": "Please review my current leave balance.",
            },
        )
        self.assertIn("No ticket has been created yet.", result["answer"])
        self.assertEqual(result["tools_used"], ["prepare_ticket"])
        self.assertEqual(db.list_tickets(alice["id"], "employee"), before)
        generate.assert_called_once()

    def test_agent_blocks_ticket_drafts_unless_current_message_explicitly_requests_one(self):
        from types import SimpleNamespace

        from google.genai import types

        from app import agent

        alice = db.get_user_by_username("alice")
        before = db.list_tickets(alice["id"], "employee")
        attempted_ticket_call = SimpleNamespace(
            function_calls=[
                SimpleNamespace(
                    name="prepare_ticket",
                    args={"subject": "AI/ML question", "details": "Does Naman know AI/ML?"},
                )
            ],
            candidates=[
                SimpleNamespace(
                    content=types.Content(
                        role="model",
                        parts=[types.Part(text="Preparing a ticket.")],
                    )
                )
            ],
        )
        final_answer = SimpleNamespace(
            function_calls=[],
            text="I cannot determine what a specific person knows.",
        )

        with patch.object(
            agent,
            "generate",
            side_effect=[attempted_ticket_call, final_answer],
        ) as generate:
            result = agent.run_agent("Does Naman know AI?", alice)

        self.assertNotIn("ticket_draft", result)
        self.assertEqual(result["answer"], final_answer.text)
        self.assertEqual(db.list_tickets(alice["id"], "employee"), before)
        first_config = generate.call_args_list[0].args[1]
        declared_tools = {
            declaration.name
            for tool in first_config.tools
            for declaration in tool.function_declarations
        }
        self.assertNotIn("prepare_ticket", declared_tools)
        self.assertTrue(agent.is_explicit_ticket_request("Create a ticket and raise it to HR."))
        self.assertFalse(agent.is_explicit_ticket_request("Should I create a ticket?"))

    def test_ticket_lookup_lists_owned_and_assigned_without_creating_tickets(self):
        from app import agent

        creator = db.get_user_by_username("alice")
        manager = db.get_user_by_username("bob")
        hr = db.get_user_by_username("hr_admin")
        assigned_id = db.create_ticket(creator["id"], "Assigned payroll issue")
        db.add_ticket_participants(assigned_id, creator["id"], [manager["username"]])
        owned_id = db.create_ticket(manager["id"], "My benefits question")
        db.create_ticket(hr["id"], "Private HR ticket")

        with patch.object(agent, "generate") as generate:
            for question in ("how many ticket assign to me", "What is my tickets?"):
                with self.subTest(question=question):
                    result = agent.run_agent(question, manager)
                    self.assertIn("You have 2 tickets:", result["answer"])
                    self.assertIn(f"#{assigned_id} - Assigned payroll issue", result["answer"])
                    self.assertIn(f"#{owned_id} - My benefits question", result["answer"])
                    self.assertNotIn("Private HR ticket", result["answer"])
                    self.assertEqual(result["tools_used"], ["list_my_tickets"])

        generate.assert_not_called()
        self.assertFalse(agent.is_ticket_list_request("Please create a new HR support ticket."))

    def test_ticket_status_followup_filters_the_previous_ticket_list(self):
        from app import agent

        creator = db.get_user_by_username("alice")
        manager = db.get_user_by_username("bob")
        closed_id = db.create_ticket(creator["id"], "Resolved payroll issue")
        db.add_ticket_participants(closed_id, creator["id"], [manager["username"]])
        open_id = db.create_ticket(manager["id"], "Open benefits question")
        with db.connect() as conn:
            conn.execute("UPDATE tickets SET status = 'resolved' WHERE id = ?", (closed_id,))

        history = [
            {"sender": "user", "message": "What are my tickets?", "tools_used": []},
            {
                "sender": "assistant",
                "message": "You have two tickets.",
                "tools_used": ["list_my_tickets"],
            },
        ]
        with patch.object(agent, "generate") as generate:
            result = agent.run_agent("Which are closed?", manager, history=history)

        self.assertIn(f"#{closed_id} - Resolved payroll issue", result["answer"])
        self.assertNotIn(f"#{open_id} - Open benefits question", result["answer"])
        self.assertEqual(result["tools_used"], ["list_my_tickets"])
        generate.assert_not_called()

    def test_agent_sends_a_token_bounded_recent_context_window(self):
        from types import SimpleNamespace

        from app import agent
        from app.rate_limits import estimate_tokens

        alice = db.get_user_by_username("alice")
        history = [
            {
                "sender": "user" if index % 2 == 0 else "assistant",
                "message": f"turn-{index} " + ("x" * 900),
                "tools_used": [],
            }
            for index in range(24)
        ]
        response = SimpleNamespace(function_calls=[], text="The context was used.")
        with patch.object(agent, "generate", return_value=response) as generate:
            agent.run_agent("Does it apply here?", alice, history=history)

        contents = generate.call_args.args[0]
        context = contents[:-1]
        self.assertLessEqual(len(context), agent.MAX_CONTEXT_MESSAGES)
        self.assertLessEqual(
            sum(estimate_tokens(part.text) for item in context for part in item.parts),
            agent.MAX_CONTEXT_TOKENS,
        )
        self.assertEqual(contents[-1].role, "user")
        self.assertEqual(contents[-1].parts[0].text, "Does it apply here?")
        self.assertTrue(any("turn-23" in item.parts[0].text for item in context))

    def test_chat_messages_persist_for_the_user(self):
        alice = db.get_user_by_username("alice")
        db.add_chat_message(alice["id"], "user", "How many casual leaves do I have?")
        db.add_chat_message(
            alice["id"],
            "assistant",
            "You have 7 casual leave days.",
            sources=["leave_policy.txt"],
            tools_used=["get_leave_balance"],
            citations=[{
                "source": "leave_policy.txt",
                "chunk_id": "leave_policy.txt::0",
                "excerpt": "Employees receive 7 casual leave days.",
            }],
        )

        messages = db.list_chat_messages(alice["id"])

        self.assertEqual([message["sender"] for message in messages], ["user", "assistant"])
        self.assertEqual(messages[1]["sources"], ["leave_policy.txt"])
        self.assertEqual(messages[1]["tools_used"], ["get_leave_balance"])
        self.assertEqual(messages[1]["citations"][0]["chunk_id"], "leave_policy.txt::0")

    def test_chat_threads_are_isolated_owned_and_archived_without_deleting_history(self):
        from fastapi.testclient import TestClient

        from app import main
        from app.auth import create_token

        alice = db.get_user_by_username("alice")
        bob = db.get_user_by_username("bob")
        alice_chat = db.create_chat_conversation(alice["id"])
        next_alice_chat = db.create_chat_conversation(alice["id"])
        bob_chat = db.create_chat_conversation(bob["id"])
        db.add_chat_message(
            alice["id"], "user", "First conversation question",
            conversation_id=alice_chat["id"],
        )
        db.add_chat_message(
            alice["id"], "assistant", "First conversation answer",
            conversation_id=alice_chat["id"],
        )
        self.assertEqual(
            db.get_chat_conversation(alice["id"], alice_chat["id"])["title"],
            "First conversation question",
        )
        db.add_chat_message(
            bob["id"], "user", "Private question",
            conversation_id=bob_chat["id"],
        )

        client = TestClient(main.app)
        alice_headers = {"Authorization": "Bearer " + create_token(alice)}
        history = client.get(
            f"/chat-history?conversation_id={alice_chat['id']}",
            headers=alice_headers,
        )
        self.assertEqual(
            [message["message"] for message in history.json()],
            ["First conversation question", "First conversation answer"],
        )
        new_chat = client.post("/chats", headers=alice_headers)
        self.assertEqual(new_chat.status_code, 200)
        self.assertEqual(new_chat.json()["status"], "OPEN")
        self.assertEqual(new_chat.json()["title"], "New chat")
        forbidden_history = client.get(
            f"/chat-history?conversation_id={bob_chat['id']}",
            headers=alice_headers,
        )
        self.assertEqual(forbidden_history.status_code, 404)

        closed = client.post(
            f"/chats/{alice_chat['id']}/close",
            headers=alice_headers,
        )
        self.assertEqual(closed.status_code, 200)
        self.assertEqual(closed.json()["status"], "CLOSED")
        rejected_ask = client.post(
            "/ask",
            headers=alice_headers,
            json={
                "question": "Can I continue?",
                "conversation_id": alice_chat["id"],
            },
        )
        self.assertEqual(rejected_ask.status_code, 409)

        reopened = client.post(
            f"/chats/{alice_chat['id']}/reopen",
            headers=alice_headers,
        )
        self.assertEqual(reopened.status_code, 200)
        self.assertEqual(reopened.json()["status"], "OPEN")
        self.assertEqual(
            db.list_chat_messages(
                alice["id"], conversation_id=alice_chat["id"]
            )[0]["message"],
            "First conversation question",
        )
        self.assertNotEqual(alice_chat["id"], next_alice_chat["id"])

    def test_ask_endpoint_returns_and_persists_policy_citations(self):
        from app import main

        alice = db.get_user_by_username("alice")
        citation = {
            "source": "leave_policy.txt",
            "chunk_id": "leave_policy.txt::0",
            "excerpt": "Employees receive 7 casual leave days.",
        }
        chat = db.create_chat_conversation(alice["id"])
        with patch.object(
            main,
            "run_agent",
            return_value={
                "answer": "You receive 7 casual leave days [leave_policy.txt].",
                "sources": ["leave_policy.txt"],
                "tools_used": ["search_policy"],
                "citations": [citation],
            },
        ):
            response = main.ask(
                main.AskRequest(
                    question="How much leave?",
                    conversation_id=chat["id"],
                ),
                alice,
            )

        self.assertEqual(response.citations[0].source, "leave_policy.txt")
        self.assertIsNotNone(response.conversation_id)
        self.assertEqual(
            db.list_chat_messages(
                alice["id"], conversation_id=response.conversation_id
            )[-1]["citations"],
            [citation],
        )

    def test_ask_returns_ticket_draft_for_confirmation(self):
        from app import main

        alice = db.get_user_by_username("alice")
        expected_draft = {
            "subject": "Leave balance correction",
            "details": "Please review my current leave balance.",
        }
        with (
            patch.object(main, "policy_index_version", return_value="v1"),
            patch.object(
                main,
                "run_agent",
                return_value={
                    "answer": "Review the proposed ticket before sending it.",
                    "sources": [],
                    "tools_used": ["prepare_ticket"],
                    "citations": [],
                    "ticket_draft": expected_draft,
                },
            ),
        ):
            response = main.ask(
                main.AskRequest(question="Please raise a ticket with HR."),
                alice,
            )

        self.assertEqual(response.ticket_draft.subject, expected_draft["subject"])
        self.assertEqual(response.ticket_draft.details, expected_draft["details"])

    def test_ask_passes_only_recent_context_from_its_own_chat_and_skips_context_cache(self):
        from app import main

        alice = db.get_user_by_username("alice")
        chat = db.create_chat_conversation(alice["id"])
        other_chat = db.create_chat_conversation(alice["id"])
        db.add_chat_message(
            alice["id"], "user", "What are my tickets?", conversation_id=chat["id"]
        )
        db.add_chat_message(
            alice["id"],
            "assistant",
            "You have two tickets.",
            tools_used=["list_my_tickets"],
            conversation_id=chat["id"],
        )
        db.add_chat_message(
            alice["id"], "user", "Private context from another chat.",
            conversation_id=other_chat["id"],
        )
        db.cache_policy_answer(
            alice["id"],
            alice["role"],
            main._policy_question_hash("What about that?"),
            main.POLICY_ANSWER_CACHE_VERSION + ":v1",
            "Stale answer without chat context.",
            [],
            [],
        )
        expected = {
            "answer": "Fresh answer using this chat's context.",
            "sources": [],
            "tools_used": ["get_leave_status"],
            "citations": [],
        }
        with (
            patch.object(main, "policy_index_version", return_value="v1") as policy_version,
            patch.object(main, "run_agent", return_value=expected) as run_agent,
        ):
            response = main.ask(
                main.AskRequest(
                    question="What about that?",
                    conversation_id=chat["id"],
                ),
                alice,
            )

        self.assertEqual(response.answer, expected["answer"])
        self.assertEqual(
            [message["message"] for message in run_agent.call_args.kwargs["history"]],
            ["What are my tickets?", "You have two tickets."],
        )
        policy_version.assert_not_called()
        run_agent.assert_called_once()

    def test_ticket_lookup_ignores_stale_policy_answer_cache(self):
        from app import agent, main

        alice = db.get_user_by_username("alice")
        db.create_ticket(alice["id"], "Payroll access issue")
        db.cache_policy_answer(
            alice["id"],
            alice["role"],
            main._policy_question_hash("What are my tickets?"),
            main.POLICY_ANSWER_CACHE_VERSION + ":v1",
            "I don't know based on the available policies.",
            [],
            [],
        )
        with (
            patch.object(main, "policy_index_version", return_value="v1") as policy_version,
            patch.object(agent, "generate") as generate,
        ):
            response = main.ask(
                main.AskRequest(question="What are my tickets?"),
                alice,
            )

        self.assertIn("Payroll access issue", response.answer)
        policy_version.assert_not_called()
        generate.assert_not_called()

    def test_repeated_policy_question_uses_cache_and_policy_changes_invalidate_it(self):
        from app import main

        alice = db.get_user_by_username("alice")
        policy_answer = {
            "answer": "Annual leave is described in the policy [leave_policy.txt].",
            "sources": ["leave_policy.txt"],
            "tools_used": ["search_policy"],
            "citations": [{
                "source": "leave_policy.txt",
                "chunk_id": "leave_policy.txt::0",
                "excerpt": "Annual leave details.",
            }],
        }
        with (
            patch.object(main, "policy_index_version", side_effect=["v1", "v1", "v2"]),
            patch.object(main, "run_agent", side_effect=[policy_answer, policy_answer]) as run_agent,
        ):
            first = main.ask(
                main.AskRequest(question="What is the annual leave policy?"),
                alice,
            )
            repeated = main.ask(
                main.AskRequest(question="  WHAT is the annual leave policy?  "),
                alice,
            )
            after_policy_change = main.ask(
                main.AskRequest(question="What is the annual leave policy?"),
                alice,
            )

        self.assertEqual(run_agent.call_count, 2)
        self.assertEqual(first.answer, repeated.answer)
        self.assertEqual(after_policy_change.answer, first.answer)

        balance_answer = {
            "answer": "You have 7 days.",
            "sources": [],
            "tools_used": ["get_leave_balance"],
            "citations": [],
        }
        with (
            patch.object(main, "policy_index_version", return_value="v2"),
            patch.object(main, "run_agent", return_value=balance_answer) as run_agent,
        ):
            main.ask(main.AskRequest(question="What is my leave balance?"), alice)
            main.ask(main.AskRequest(question="What is my leave balance?"), alice)
        self.assertEqual(run_agent.call_count, 2)

    def test_leave_balance_endpoint_only_returns_available_days_when_policy_is_valid(self):
        from app import main

        alice = db.get_user_by_username("alice")
        with patch.object(
            main.leave_workflow,
            "ensure_current_balance",
            return_value={"casual": 7, "sick": 9, "earned": 14},
        ):
            result = main.my_leave_balance(alice)
        self.assertEqual(
            result,
            {
                "review_required": False,
                "balances": {"CASUAL": 7, "SICK": 9, "EARNED": 14},
            },
        )

        with patch.object(main.leave_workflow, "ensure_current_balance", return_value=None):
            result = main.my_leave_balance(alice)
        self.assertEqual(result, {"review_required": True, "balances": None})

    def test_leave_history_includes_pending_approved_and_rejected_requests(self):
        employee = db.get_user_by_username("alice")
        manager = db.get_user_by_username("bob")
        _, first_request_id = db.save_leave_workflow(
            employee["id"],
            {"leave_type": "CASUAL", "start_date": "2027-01-11",
             "end_date": "2027-01-12", "leave_days": 2},
            "AWAITING_CONFIRMATION",
            "Confirm the leave request",
            "CASUAL",
            "2027-01-11",
            "2027-01-12",
            2,
            False,
            False,
            "AWAITING_CONFIRMATION",
        )
        request_id = db.submit_leave_request(
            first_request_id, employee["id"], True
        )["id"]

        db.decide_leave_request(request_id, manager["id"], "APPROVED")
        _, second_request_id = db.save_leave_workflow(
            employee["id"],
            {"leave_type": "SICK", "start_date": "2027-02-11",
             "end_date": "2027-02-12", "leave_days": 2},
            "AWAITING_CONFIRMATION",
            "Confirm the leave request",
            "SICK",
            "2027-02-11",
            "2027-02-12",
            2,
            False,
            False,
            "AWAITING_CONFIRMATION",
        )
        second_id = db.submit_leave_request(
            second_request_id, employee["id"], True
        )["id"]
        db.decide_leave_request(second_id, manager["id"], "REJECTED", "Schedule conflict")

        history = db.list_all_leave_requests()
        manager_history = db.list_all_leave_requests(manager["id"])

        self.assertEqual(
            {request["status"] for request in history},
            {"APPROVED", "REJECTED"},
        )
        self.assertEqual(
            len(manager_history),
            2,
        )


if __name__ == "__main__":
    unittest.main()
