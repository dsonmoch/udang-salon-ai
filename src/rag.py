"""RAG knowledge base powered by ChromaDB and Gemini embeddings.

Supports ingesting `.pdf` and `.md` (Markdown) salon documents (service menus,
pricing, timings, address, FAQs, policies) and semantic retrieval for the
customer support agent.
"""

import os
import re
import threading
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv

load_dotenv()

COLLECTION_NAME = "salon_knowledge"
DEFAULT_CHROMA_DIR = "data/chroma_db"
DEFAULT_EMBEDDING_MODEL = "gemini-embedding-001"

_lock = threading.Lock()
_chroma_client: Optional[Any] = None
_collection: Optional[Any] = None
_embeddings: Optional[Any] = None


def get_embedding_model_name() -> str:
    return (os.getenv("GEMINI_EMBEDDING_MODEL") or DEFAULT_EMBEDDING_MODEL).strip()


def _get_chroma_dir() -> str:
    return (os.getenv("CHROMA_DB_PATH") or DEFAULT_CHROMA_DIR).strip()


def _get_collection():
    global _chroma_client, _collection
    with _lock:
        if _collection is None:
            import chromadb

            chroma_dir = _get_chroma_dir()
            Path(chroma_dir).mkdir(parents=True, exist_ok=True)
            _chroma_client = chromadb.PersistentClient(path=chroma_dir)
            _collection = _chroma_client.get_or_create_collection(
                name=COLLECTION_NAME,
                metadata={"hnsw:space": "cosine"},
            )
        return _collection


def _get_embeddings():
    global _embeddings
    with _lock:
        if _embeddings is None:
            from langchain_google_genai import GoogleGenerativeAIEmbeddings

            gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
            if not gemini_key:
                raise ValueError(
                    "GEMINI_API_KEY is required for Gemini embeddings. Set it in .env."
                )
            _embeddings = GoogleGenerativeAIEmbeddings(
                model=get_embedding_model_name(),
                google_api_key=gemini_key,
            )
        return _embeddings


def extract_text_from_file(file_path: Path) -> str:
    """Extract clean plain text from a `.pdf` or `.md` / `.markdown` file."""
    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(file_path))
        pages: list[str] = []
        for idx, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            if text:
                pages.append(f"[Page {idx}]\n{text}")
        return "\n\n".join(pages)

    if suffix in (".md", ".markdown"):
        return file_path.read_text(encoding="utf-8", errors="replace").strip()

    raise ValueError(f"Unsupported file type '{suffix}'. Only .pdf and .md files are allowed.")


def chunk_text(
    text: str,
    chunk_size: int = 800,
    overlap: int = 120,
) -> list[str]:
    """Split text into overlapping chunks preferring paragraph/line boundaries."""
    cleaned = re.sub(r"\r\n?", "\n", text).strip()
    if not cleaned:
        return []
    if len(cleaned) <= chunk_size:
        return [cleaned]

    chunks: list[str] = []
    start = 0
    total = len(cleaned)
    while start < total:
        end = min(total, start + chunk_size)
        if end < total:
            # Prefer breaking at a paragraph, newline, or sentence boundary.
            window = cleaned[start:end]
            cut = -1
            for sep in ("\n\n", "\n", ". ", " "):
                pos = window.rfind(sep)
                if pos > chunk_size * 0.45:
                    cut = start + pos + len(sep)
                    break
            if cut > start:
                end = cut

        piece = cleaned[start:end].strip()
        if piece:
            chunks.append(piece)

        if end >= total:
            break
        start = max(start + 1, end - overlap)
    return chunks


def ingest_document(
    file_path: Path,
    doc_id: int,
    filename: str,
    chunk_size: int = 800,
    overlap: int = 120,
) -> int:
    """Extract, chunk, embed with Gemini, and store a document in ChromaDB.

    Returns the number of indexed chunks.
    """
    raw_text = extract_text_from_file(file_path)
    chunks = chunk_text(raw_text, chunk_size=chunk_size, overlap=overlap)
    if not chunks:
        raise ValueError("No readable text could be extracted from this file.")

    embedder = _get_embeddings()
    vectors = embedder.embed_documents(chunks)

    collection = _get_collection()
    # Ensure idempotency if re-ingesting the same doc_id.
    collection.delete(where={"doc_id": int(doc_id)})

    ids = [f"doc-{doc_id}-chunk-{i}" for i in range(len(chunks))]
    metadatas = [
        {"doc_id": int(doc_id), "filename": filename, "chunk_index": i}
        for i in range(len(chunks))
    ]
    collection.add(
        ids=ids,
        documents=chunks,
        embeddings=vectors,
        metadatas=metadatas,
    )
    return len(chunks)


def delete_document_chunks(doc_id: int) -> None:
    """Remove all indexed chunks for a document from ChromaDB."""
    collection = _get_collection()
    collection.delete(where={"doc_id": int(doc_id)})


def get_collection_count() -> int:
    """Return total number of vector chunks stored in ChromaDB."""
    collection = _get_collection()
    return int(collection.count())


def search_knowledge(query: str, top_k: int = 4) -> list[dict[str, Any]]:
    """Perform semantic similarity search against the salon ChromaDB collection."""
    clean_query = (query or "").strip()
    if not clean_query:
        return []

    collection = _get_collection()
    total_chunks = int(collection.count())
    if total_chunks == 0:
        return []

    embedder = _get_embeddings()
    query_vec = embedder.embed_query(clean_query)
    n_results = min(max(1, int(top_k)), total_chunks)

    results = collection.query(
        query_embeddings=[query_vec],
        n_results=n_results,
        include=["documents", "metadatas", "distances"],
    )

    docs = (results.get("documents") or [[]])[0]
    metas = (results.get("metadatas") or [[]])[0]
    dists = (results.get("distances") or [[]])[0]

    matches: list[dict[str, Any]] = []
    for doc_text, meta, dist in zip(docs, metas, dists):
        similarity = round(max(0.0, min(1.0, 1.0 - float(dist))), 4)
        matches.append(
            {
                "text": doc_text,
                "source": (meta or {}).get("filename", "unknown"),
                "doc_id": (meta or {}).get("doc_id"),
                "score": similarity,
            }
        )
    return matches
