import hashlib
import json
import os
from pathlib import Path

from app.llm import ask_llm
from app.loader import POLICY_DIR, chunk_text, load_documents, read_pdf_text
from app.embeddings import embed_documents, embed_query, cosine

INDEX_PATH = Path(os.getenv(
    "HR_DATA_DIR",
    Path(__file__).resolve().parent.parent / "data",
)) / "index.json"

# Which document labels each role may read
ALLOWED = {
    "employee": {"employee", "everyone"},
    "manager": {"employee", "manager", "everyone"},
    "admin": {"employee", "manager", "everyone"},
}

SYSTEM_PROMPT = (
    "You are an HR policy assistant. Answer ONLY using the context provided. "
    "Cite each policy-based statement with its source file in square brackets, "
    "like [leave_policy.txt]. Do not cite a file that is not in the supplied context. "
    "If the context does not contain the answer, reply exactly: "
    "I don't know based on the available policies."
)

MIN_SCORE = 0.5

_cache = None
_cached_signature = None


def _source_signature():
    paths = sorted(list(POLICY_DIR.glob("*.txt")) + list(POLICY_DIR.glob("*.pdf")))
    return [
        {
            "name": path.name,
            "size": path.stat().st_size,
            "mtime_ns": path.stat().st_mtime_ns,
        }
        for path in paths
    ]


def policy_index_version():
    retrieval_version = {
        "sources": _source_signature(),
        "access": {role: sorted(access) for role, access in ALLOWED.items()},
        "minimum_score": MIN_SCORE,
    }
    encoded = json.dumps(retrieval_version, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _save(chunks, source_signature=None):
    global _cache, _cached_signature
    signature = source_signature if source_signature is not None else _source_signature()
    INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
    INDEX_PATH.write_text(
        json.dumps({"version": 2, "sources": signature, "chunks": chunks}),
        encoding="utf-8",
    )
    _cache = chunks
    _cached_signature = signature


def _chunks_from_documents(documents):
    chunks = []
    for document in documents:
        for index, text in enumerate(chunk_text(document["text"])):
            chunks.append({
                "id": f"{document['source']}::{index}",
                "text": text,
                "source": document["source"],
                "access": document["access"],
            })
    return chunks


def _synchronize_index():
    global _cache, _cached_signature
    documents = load_documents(POLICY_DIR)
    signature = _source_signature()
    existing_by_id = {chunk.get("id"): chunk for chunk in (_cache or [])}
    synchronized = []
    for document in documents:
        expected = _chunks_from_documents([document])
        retained = [
            existing_by_id.get(chunk["id"])
            for chunk in expected
        ]
        unchanged = all(
            old is not None
            and old.get("text") == current["text"]
            and old.get("access") == current["access"]
            and "vector" in old
            for current, old in zip(expected, retained)
        )
        if unchanged:
            synchronized.extend(retained)
            continue
        vectors = embed_documents([chunk["text"] for chunk in expected])
        for chunk, vector in zip(expected, vectors):
            chunk["vector"] = vector
        synchronized.extend(expected)

    _save(synchronized, signature)
    return synchronized


def build_index():
    """Embed all chunks once and save them (with metadata) to data/index.json."""
    global _cache
    _cache = []
    return len(_synchronize_index())


def load_index():
    global _cache, _cached_signature
    if _cache is None:
        if not INDEX_PATH.exists():
            _cache = []
        else:
            saved = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, list):
                _cache = saved
                _cached_signature = None
            elif isinstance(saved, dict) and saved.get("version") == 2:
                _cache = saved["chunks"]
                _cached_signature = saved.get("sources")
            else:
                raise ValueError("The policy search index has an unsupported format.")
    if _cached_signature != _source_signature():
        _synchronize_index()
    return _cache


def add_document(path, access):
    """Chunk, embed and append ONE file to the index (used by the upload endpoint).
    Re-uploading a file with the same name replaces its old chunks."""
    path = Path(path)
    if path.suffix.lower() == ".pdf":
        text = read_pdf_text(path)
    else:
        text = path.read_text(encoding="utf-8-sig").strip()
    if not text:
        raise ValueError("No extractable text found (scanned PDF?)")
    pieces = chunk_text(text)
    index = load_index()
    current = [chunk for chunk in index if chunk["source"] == path.name]
    if (
        len(current) == len(pieces)
        and all(
            chunk["text"] == piece and chunk["access"] == access
            for chunk, piece in zip(current, pieces)
        )
    ):
        return len(pieces)

    vectors = embed_documents(pieces)
    index = [chunk for chunk in index if chunk["source"] != path.name]
    for i, (piece, vec) in enumerate(zip(pieces, vectors)):
        index.append({
            "id": f"{path.name}::{i}",
            "text": piece,
            "source": path.name,
            "access": access,
            "vector": vec,
        })
    _save(index)
    return len(pieces)


def retrieve(question, role="employee", top_k=3):
    """Return the top_k most similar chunks the given role is allowed to see."""
    allowed = ALLOWED.get(role, {"employee"})
    q_vec = embed_query(question)
    scored = []
    for chunk in load_index():
        if chunk["access"] not in allowed:  # the metadata filter
            continue
        scored.append((cosine(q_vec, chunk["vector"]), chunk))
    scored.sort(key=lambda pair: pair[0], reverse=True)

    results = []
    for score, chunk in scored[:top_k]:
        item = {key: value for key, value in chunk.items() if key != "vector"}
        item["score"] = round(score, 3)
        results.append(item)
    return results


def answer_question(question, role="employee"):
    results = [r for r in retrieve(question, role) if r["score"] >= MIN_SCORE]
    if not results:
        return {
            "answer": "I don't know based on the available policies.",
            "sources": [],
            "citations": [],
        }
    context = "\n\n".join(f"[{r['source']}]\n{r['text']}" for r in results)
    prompt = f"Context:\n{context}\n\nQuestion: {question}"
    answer = ask_llm(prompt, system=SYSTEM_PROMPT)
    return {
        "answer": answer,
        "sources": sorted({r["source"] for r in results}),
        "citations": [
            {"source": result["source"], "chunk_id": result["id"], "excerpt": result["text"]}
            for result in results
        ],
    }


if __name__ == "__main__":
    print("indexed chunks:", build_index())
    question = "What salary hike do employees rated Exceeds Expectations get?"
    for role in ("employee", "manager"):
        print(f"\nROLE: {role}")
        for r in retrieve(question, role):
            print(f"  {r['score']}  {r['id']}  (access: {r['access']})")
