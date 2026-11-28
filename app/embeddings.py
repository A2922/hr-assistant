import os
import math
import threading
from collections import OrderedDict

from google.genai import types

from app.llm import _client, retry_on_rate_limit
from app.rate_limits import estimate_tokens, model_rate_limiter, normalize_model_name

EMBED_MODEL = normalize_model_name(
    os.getenv("GEMINI_EMBED_MODEL", "gemini-embedding-001")
)
_EMBEDDING_CACHE_SIZE = 2048
_embedding_cache = OrderedDict()
_embedding_cache_lock = threading.Lock()


@retry_on_rate_limit()
def _embed(texts, task_type):
    model_rate_limiter.acquire(EMBED_MODEL, estimate_tokens(texts))
    result = _client.models.embed_content(
        model=EMBED_MODEL,
        contents=texts,
        config=types.EmbedContentConfig(task_type=task_type),
    )
    vectors = [e.values for e in result.embeddings]
    with _embedding_cache_lock:
        for text, vector in zip(texts, vectors):
            key = (EMBED_MODEL, task_type, text)
            _embedding_cache[key] = vector
            _embedding_cache.move_to_end(key)
        while len(_embedding_cache) > _EMBEDDING_CACHE_SIZE:
            _embedding_cache.popitem(last=False)
    return vectors


def _embed_cached(texts, task_type):
    vectors = [None] * len(texts)
    missing = OrderedDict()
    for index, text in enumerate(texts):
        key = (EMBED_MODEL, task_type, text)
        with _embedding_cache_lock:
            vector = _embedding_cache.get(key)
            if vector is not None:
                _embedding_cache.move_to_end(key)
        if vector is None:
            missing.setdefault(text, []).append(index)
        else:
            vectors[index] = vector

    new_texts = list(missing)
    new_vectors = []
    for start in range(0, len(new_texts), 50):
        new_vectors.extend(_embed(new_texts[start:start + 50], task_type))

    for text, vector in zip(new_texts, new_vectors):
        for index in missing[text]:
            vectors[index] = vector
    return vectors


def embed_documents(texts):
    """Embed a list of chunk texts (in batches of 50)."""
    return _embed_cached(texts, "RETRIEVAL_DOCUMENT")


def embed_query(text):
    """Embed one user question."""
    return _embed_cached([text], "RETRIEVAL_QUERY")[0]


def cosine(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


if __name__ == "__main__":
    from app.loader import load_chunks

    chunks = load_chunks()
    vectors = embed_documents([c["text"] for c in chunks])
    print("chunks embedded:", len(vectors))
    print("vector length:", len(vectors[0]))

    question = "How many casual leaves do I get?"
    q = embed_query(question)
    scored = sorted(
        ((cosine(q, v), c["id"]) for v, c in zip(vectors, chunks)), reverse=True
    )
    print("\nQuestion:", question)
    for score, cid in scored[:3]:
        print(f"{score:.3f}  {cid}")
