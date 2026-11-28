import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import embeddings


class EmbeddingCacheTests(unittest.TestCase):
    def setUp(self):
        with embeddings._embedding_cache_lock:
            embeddings._embedding_cache.clear()

    def tearDown(self):
        with embeddings._embedding_cache_lock:
            embeddings._embedding_cache.clear()

    def test_reuses_cached_vectors_but_separates_task_types(self):
        response = SimpleNamespace(
            embeddings=[SimpleNamespace(values=[1.0, 0.0])]
        )
        with patch.object(
            embeddings._client.models, "embed_content", return_value=response
        ) as embed, patch.object(embeddings.model_rate_limiter, "acquire"):
            first = embeddings.embed_query("same text")
            second = embeddings.embed_query("same text")
            document = embeddings.embed_documents(["same text"])

        self.assertEqual(first, second)
        self.assertEqual(document, [[1.0, 0.0]])
        self.assertEqual(embed.call_count, 2)
        self.assertEqual(embed.call_args_list[0].kwargs["contents"], ["same text"])
        self.assertEqual(embed.call_args_list[1].kwargs["contents"], ["same text"])

    def test_deduplicates_repeated_texts_in_a_batch(self):
        response = SimpleNamespace(
            embeddings=[SimpleNamespace(values=[0.5, 0.5])]
        )
        with patch.object(
            embeddings._client.models, "embed_content", return_value=response
        ) as embed, patch.object(embeddings.model_rate_limiter, "acquire"):
            vectors = embeddings.embed_documents(["repeated", "repeated"])

        self.assertEqual(vectors, [[0.5, 0.5], [0.5, 0.5]])
        embed.assert_called_once()
        self.assertEqual(embed.call_args.kwargs["contents"], ["repeated"])


if __name__ == "__main__":
    unittest.main()
