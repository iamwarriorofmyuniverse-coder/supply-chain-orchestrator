"""Path-safe Markdown SOP indexing and SQLite FTS5 BM25 search service."""

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from shared.exceptions import PathTraversalError, RecordNotFoundError
from shared.schemas.policy import PolicySearchInput, PolicySearchResult, PolicySectionHit

_HEADING_PATTERN = re.compile(r"^#{1,3}\s+(.+)$")
_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9]+")


@dataclass(frozen=True)
class PolicyChunk:
    """Single Markdown SOP section prepared for FTS5 indexing."""

    doc_id: str
    file_name: str
    category: str
    section_title: str
    content: str


def _infer_doc_metadata(file_name: str, text: str) -> tuple[str, str]:
    doc_match = re.search(r"\*\*Document ID:\*\*\s*`([^`]+)`", text)
    cat_match = re.search(r"\*\*Category:\*\*\s*`([^`]+)`", text)
    doc_id = doc_match.group(1) if doc_match else Path(file_name).stem.upper()
    if cat_match:
        category = cat_match.group(1).upper()
    elif "air" in file_name.lower():
        category = "AIR_FREIGHT"
    elif "penalty" in file_name.lower() or "sla" in file_name.lower():
        category = "PENALTY"
    else:
        category = "PROCUREMENT"
    return doc_id, category


def _split_markdown_sections(file_path: Path) -> list[PolicyChunk]:
    raw_text = file_path.read_text(encoding="utf-8")
    doc_id, category = _infer_doc_metadata(file_path.name, raw_text)
    chunks: list[PolicyChunk] = []
    current_title = "Overview"
    buffer: list[str] = []

    for line in raw_text.splitlines():
        match = _HEADING_PATTERN.match(line.strip())
        if match:
            body = "\n".join(buffer).strip()
            if body:
                chunks.append(PolicyChunk(doc_id, file_path.name, category, current_title, body))
            current_title = match.group(1).strip()
            buffer = []
        else:
            buffer.append(line)

    trailing = "\n".join(buffer).strip()
    if trailing:
        chunks.append(PolicyChunk(doc_id, file_path.name, category, current_title, trailing))
    return chunks


def resolve_safe_sop_files(sop_base_dir: Path, max_file_bytes: int) -> list[Path]:
    """Enumerate Markdown SOP files while preventing symlink/path traversal outside sop_base_dir."""
    base_resolved = sop_base_dir.resolve()
    if not base_resolved.is_dir():
        raise RecordNotFoundError(
            f"SOP directory '{base_resolved}' does not exist.",
            details={"sop_base_dir": str(base_resolved)},
        )

    safe_files: list[Path] = []
    for candidate in sorted(base_resolved.glob("*.md")):
        resolved = candidate.resolve()
        if not resolved.is_relative_to(base_resolved):
            raise PathTraversalError(
                f"Blocked SOP file escaping base directory: {candidate.name}",
                details={"file": str(candidate)},
            )
        if resolved.stat().st_size <= max_file_bytes:
            safe_files.append(resolved)
    return safe_files


def sanitize_fts_query(raw_query: str) -> str:
    """Convert arbitrary user input into safe, quoted FTS5 OR terms (blocks FTS/SQL syntax injection)."""
    tokens = _TOKEN_PATTERN.findall(raw_query)
    if not tokens:
        return ""
    unique_tokens = list(dict.fromkeys(tok.lower() for tok in tokens[:16]))
    return " OR ".join(f'"{tok}"' for tok in unique_tokens)


def _execute_fts_query(
    chunks: list[PolicyChunk], fts_query: str, params: PolicySearchInput
) -> list[sqlite3.Row]:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(
            """
            CREATE VIRTUAL TABLE sop_chunks_fts USING fts5(
                doc_id UNINDEXED,
                file_name UNINDEXED,
                category UNINDEXED,
                section_title,
                content,
                tokenize='porter unicode61'
            );
            """
        )
        conn.executemany(
            """
            INSERT INTO sop_chunks_fts (doc_id, file_name, category, section_title, content)
            VALUES (?, ?, ?, ?, ?);
            """,
            [(c.doc_id, c.file_name, c.category, c.section_title, c.content) for c in chunks],
        )
        if params.category == "ALL":
            sql = (
                "SELECT doc_id, file_name, category, section_title, content, "
                "bm25(sop_chunks_fts) AS rank "
                "FROM sop_chunks_fts WHERE sop_chunks_fts MATCH ? "
                "ORDER BY rank ASC LIMIT ?;"
            )
            return conn.execute(sql, (fts_query, params.top_k)).fetchall()

        sql = (
            "SELECT doc_id, file_name, category, section_title, content, "
            "bm25(sop_chunks_fts) AS rank "
            "FROM sop_chunks_fts WHERE sop_chunks_fts MATCH ? AND category = ? "
            "ORDER BY rank ASC LIMIT ?;"
        )
        return conn.execute(sql, (fts_query, params.category, params.top_k)).fetchall()
    finally:
        conn.close()


def search_sop_policies(
    sop_base_dir: Path,
    params: PolicySearchInput,
    *,
    max_file_bytes: int = 5_242_880,
) -> PolicySearchResult:
    """Index Markdown SOPs into an ephemeral SQLite FTS5 table and execute parameterized BM25 search."""
    sop_files = resolve_safe_sop_files(sop_base_dir, max_file_bytes)
    fts_query = sanitize_fts_query(params.query)
    if not sop_files or not fts_query:
        return PolicySearchResult(query=params.query, total_hits=0, hits=[])

    chunks: list[PolicyChunk] = []
    for md_file in sop_files:
        chunks.extend(_split_markdown_sections(md_file))

    rows = _execute_fts_query(chunks, fts_query, params)
    hits: list[PolicySectionHit] = []
    for row in rows:
        raw_content = str(row["content"])
        excerpt = raw_content[:360].strip() + ("..." if len(raw_content) > 360 else "")
        hits.append(
            PolicySectionHit(
                doc_id=str(row["doc_id"]),
                file_name=str(row["file_name"]),
                category=str(row["category"]),
                section_title=str(row["section_title"]),
                score=round(abs(float(row["rank"])), 4),
                excerpt=excerpt,
            )
        )
    return PolicySearchResult(query=params.query, total_hits=len(hits), hits=hits)
