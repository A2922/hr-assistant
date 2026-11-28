import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import agent, loader, rag


class RagIndexTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_index_path = rag.INDEX_PATH
        self.original_policy_dir = rag.POLICY_DIR
        self.original_cache = rag._cache
        self.original_signature = rag._cached_signature
        root = Path(self.temp_dir.name)
        rag.INDEX_PATH = root / "index.json"
        rag.POLICY_DIR = root / "policies"
        rag.POLICY_DIR.mkdir()
        rag._cache = None
        rag._cached_signature = None

    def tearDown(self):
        rag.INDEX_PATH = self.original_index_path
        rag.POLICY_DIR = self.original_policy_dir
        rag._cache = self.original_cache
        rag._cached_signature = self.original_signature
        self.temp_dir.cleanup()

    def write_policy(self, filename, text, access="employee"):
        (rag.POLICY_DIR / filename).write_text(
            "ACCESS: " + access + "\n" + text,
            encoding="utf-8",
        )

    def test_cached_index_syncs_changed_added_and_removed_policy_files(self):
        self.write_policy("employee.txt", "Old employee policy.")
        self.write_policy("manager.txt", "Manager-only policy.", access="manager")
        self.write_policy("obsolete.txt", "This policy will be removed.")
        embed = lambda texts: [[float(len(text)), 1.0] for text in texts]

        with patch.object(rag, "embed_documents", side_effect=embed) as embed_documents:
            initial = rag.load_index()
            manager_vector = next(
                chunk["vector"] for chunk in initial if chunk["source"] == "manager.txt"
            )
            initial_embedding_calls = embed_documents.call_count

            self.write_policy("employee.txt", "Updated employee policy with new details.")
            self.write_policy("new.txt", "Newly added policy.")
            (rag.POLICY_DIR / "obsolete.txt").unlink()
            synchronized = rag.load_index()

            self.assertEqual(
                {chunk["source"] for chunk in synchronized},
                {"employee.txt", "manager.txt", "new.txt"},
            )
            self.assertTrue(any("Updated employee policy" in chunk["text"] for chunk in synchronized))
            self.assertEqual(embed_documents.call_count, initial_embedding_calls + 2)
            calls_after_sync = embed_documents.call_count

            rag.load_index()

            self.assertEqual(embed_documents.call_count, calls_after_sync)
            self.assertIn(
                manager_vector,
                [
                    chunk["vector"]
                    for chunk in synchronized
                    if chunk["source"] == "manager.txt"
                ],
            )

    def test_legacy_index_is_upgraded_without_reembedding_unchanged_chunks(self):
        self.write_policy("leave.txt", "Employees receive annual leave.")
        document = {
            "source": "leave.txt",
            "access": "employee",
            "text": "Employees receive annual leave.",
        }
        chunk = rag._chunks_from_documents([document])[0]
        chunk["vector"] = [0.5, 0.25]
        rag.INDEX_PATH.write_text(
            json.dumps([chunk]),
            encoding="utf-8",
        )

        with patch.object(rag, "embed_documents") as embed_documents:
            loaded = rag.load_index()

        self.assertEqual(loaded, [chunk])
        embed_documents.assert_not_called()
        self.assertEqual(
            json.loads(rag.INDEX_PATH.read_text(encoding="utf-8"))["version"],
            2,
        )

    def test_policy_answer_returns_excerpt_citations(self):
        result = {
            "id": "leave.txt::0",
            "source": "leave.txt",
            "text": "Employees receive annual leave.",
            "score": 0.8,
        }
        with (
            patch.object(rag, "retrieve", return_value=[result]),
            patch.object(rag, "ask_llm", return_value="You receive annual leave [leave.txt]."),
        ):
            answer = rag.answer_question("How much leave?", "employee")

        self.assertEqual(answer["sources"], ["leave.txt"])
        self.assertEqual(
            answer["citations"],
            [{
                "source": "leave.txt",
                "chunk_id": "leave.txt::0",
                "excerpt": "Employees receive annual leave.",
            }],
        )

    def test_everyone_pdf_access_label_survives_document_loading(self):
        (rag.POLICY_DIR / "everyone__guide.pdf").write_bytes(b"%PDF")
        (rag.POLICY_DIR / "manager__guide.pdf").write_bytes(b"%PDF")
        (rag.POLICY_DIR / "guide.pdf").write_bytes(b"%PDF")

        with patch.object(loader, "read_pdf_text", return_value="Document text."):
            documents = loader.load_documents(rag.POLICY_DIR)

        self.assertEqual(
            {document["source"]: document["access"] for document in documents},
            {
                "everyone__guide.pdf": "everyone",
                "manager__guide.pdf": "manager",
                "guide.pdf": "employee",
            },
        )

    def test_everyone_documents_are_retrievable_by_all_roles_only(self):
        chunks = [
            {"id": "public.pdf::0", "source": "public.pdf", "text": "Shared", "access": "everyone", "vector": [1.0, 0.0]},
            {"id": "employee.pdf::0", "source": "employee.pdf", "text": "Employee", "access": "employee", "vector": [1.0, 0.0]},
            {"id": "manager.pdf::0", "source": "manager.pdf", "text": "Manager", "access": "manager", "vector": [1.0, 0.0]},
        ]
        with (
            patch.object(rag, "load_index", return_value=chunks),
            patch.object(rag, "embed_query", return_value=[1.0, 0.0]),
        ):
            employee = {item["source"] for item in rag.retrieve("shared", "employee")}
            manager = {item["source"] for item in rag.retrieve("shared", "manager")}
            admin = {item["source"] for item in rag.retrieve("shared", "admin")}

        self.assertEqual(employee, {"public.pdf", "employee.pdf"})
        self.assertEqual(manager, {"public.pdf", "employee.pdf", "manager.pdf"})
        self.assertEqual(admin, {"public.pdf", "employee.pdf", "manager.pdf"})


class AgentCitationTests(unittest.TestCase):
    def test_agent_returns_supporting_passages_from_policy_search(self):
        passage = {
            "source": "leave.txt",
            "chunk_id": "leave.txt::0",
            "text": "Employees receive annual leave.",
        }
        tool_call = SimpleNamespace(
            name="search_policy",
            args={"question": "How much leave?"},
        )
        tool_response = SimpleNamespace(
            function_calls=[tool_call],
            candidates=[SimpleNamespace(content=None)],
        )
        final_response = SimpleNamespace(function_calls=[], text="Annual leave is available [leave.txt].")

        with (
            patch.object(agent.db, "get_active_leave_workflow", return_value=None),
            patch.object(agent, "generate", side_effect=[tool_response, final_response]),
            patch.object(agent, "run_tool", return_value={"passages": [passage]}),
            patch.object(agent.leave_workflow, "get_workflow_for_user", return_value=None),
        ):
            result = agent.run_agent(
                "How much leave?",
                {"id": 4, "username": "employee", "role": "employee"},
            )

        self.assertEqual(result["sources"], ["leave.txt"])
        self.assertEqual(
            result["citations"],
            [{
                "source": "leave.txt",
                "chunk_id": "leave.txt::0",
                "excerpt": "Employees receive annual leave.",
            }],
        )


if __name__ == "__main__":
    unittest.main()
