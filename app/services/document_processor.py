"""Document text extraction for PDF, DOCX, and plain-text/code files."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Optional

from app.core.exceptions import SahiiError

TEXT_EXTENSIONS = {
    ".txt",
    ".md",
    ".markdown",
    ".csv",
    ".json",
    ".yaml",
    ".yml",
    ".py",
    ".js",
    ".ts",
    ".html",
    ".css",
    ".xml",
    ".log",
    ".tex",
}


class DocumentProcessingError(SahiiError):
    """Raised when a document cannot be parsed or is unsupported."""


def extract_text_from_bytes(
    data: bytes,
    filename: Optional[str] = None,
    mime_type: Optional[str] = None,
    max_chars: int = 8000,
) -> str:
    """Extract readable text from PDF, DOCX, or plain-text bytes."""
    ext = Path(filename).suffix.lower() if filename else ""
    mime = (mime_type or "").lower()

    if ext == ".pdf" or "pdf" in mime:
        text = _extract_pdf(data)
    elif ext == ".docx" or "wordprocessingml" in mime:
        text = _extract_docx(data)
    elif ext in TEXT_EXTENSIONS or mime.startswith("text/") or mime == "application/json":
        text = data.decode("utf-8", errors="replace").strip()
    else:
        raise DocumentProcessingError(
            f"Unsupported document format (filename={filename!r}, mime={mime_type!r}). "
            "Supported formats: PDF, DOCX, TXT, MD, CSV, JSON."
        )

    if len(text) > max_chars:
        return text[:max_chars] + "\n...[truncated]"
    return text


def extract_text_from_file(path: Path, max_chars: int = 8000) -> str:
    """Read a local file and extract its text content."""
    if not path.is_file():
        raise DocumentProcessingError(f"File not found: {path.name}")
    return extract_text_from_bytes(
        data=path.read_bytes(),
        filename=path.name,
        max_chars=max_chars,
    )


def _extract_pdf(data: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise DocumentProcessingError(
            "pypdf is required to read PDF files. Run: pip install pypdf"
        ) from exc

    try:
        reader = PdfReader(io.BytesIO(data))
        pages = []
        for idx, page in enumerate(reader.pages, start=1):
            page_text = (page.extract_text() or "").strip()
            if page_text:
                pages.append(f"--- Page {idx} ---\n{page_text}")
        return "\n\n".join(pages).strip()
    except Exception as exc:
        raise DocumentProcessingError(f"Failed to read PDF: {exc}") from exc


def _extract_docx(data: bytes) -> str:
    try:
        import docx
    except ImportError as exc:
        raise DocumentProcessingError(
            "python-docx is required to read DOCX files. Run: pip install python-docx"
        ) from exc

    try:
        document = docx.Document(io.BytesIO(data))
        lines = [p.text.strip() for p in document.paragraphs if p.text.strip()]
        return "\n".join(lines).strip()
    except Exception as exc:
        raise DocumentProcessingError(f"Failed to read DOCX: {exc}") from exc
