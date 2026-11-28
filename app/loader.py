import os
from pathlib import Path

from pypdf import PdfReader

POLICY_DIR = Path(os.getenv(
    "HR_POLICY_DIR",
    Path(__file__).resolve().parent.parent / "data" / "policies",
))


def read_pdf_text(path):
    reader = PdfReader(str(path))
    return "\n".join((page.extract_text() or "") for page in reader.pages).strip()


def load_documents(folder=POLICY_DIR):
    """Read .txt and .pdf files. Returns a list of dicts: source, access, text.
    TXT: access comes from the first line (ACCESS: manager).
    PDFs use manager__/everyone__ filename prefixes; unprefixed files are employee-accessible."""
    docs = []
    paths = sorted(list(Path(folder).glob("*.txt")) + list(Path(folder).glob("*.pdf")))
    for path in paths:
        if path.suffix.lower() == ".pdf":
            text = read_pdf_text(path)
            lowered_name = path.name.lower()
            if lowered_name.startswith("manager__"):
                access = "manager"
            elif lowered_name.startswith("everyone__"):
                access = "everyone"
            else:
                access = "employee"
            if not text:
                print(f"[skipped] {path.name}: no extractable text (scanned PDF?)")
                continue
            docs.append({"source": path.name, "access": access, "text": text})
        else:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
            access = "employee"
            if lines and lines[0].startswith("ACCESS:"):
                access = lines[0].replace("ACCESS:", "").strip().lower()
                lines = lines[1:]
            docs.append({"source": path.name, "access": access, "text": "\n".join(lines).strip()})
    return docs


def chunk_text(text, size=500, overlap=100):
    """Split text into pieces of `size` characters; each piece repeats the
    last `overlap` characters of the previous one so no sentence is cut off blind."""
    chunks = []
    start = 0
    while start < len(text):
        chunks.append(text[start:start + size].strip())
        start += size - overlap
    return [c for c in chunks if c]


def load_chunks():
    """Load all documents and return chunks with metadata."""
    result = []
    for doc in load_documents():
        for i, chunk in enumerate(chunk_text(doc["text"])):
            result.append({
                "id": f"{doc['source']}::{i}",
                "text": chunk,
                "source": doc["source"],
                "access": doc["access"],
            })
    return result


if __name__ == "__main__":
    chunks = load_chunks()
    print("total chunks:", len(chunks))
    for c in chunks:
        print(c["id"], "| access:", c["access"], "| chars:", len(c["text"]))
    print("\nSAMPLE CHUNK:\n", chunks[0]["text"])
