from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.ai.models import EMBEDDING_DIM, RagChunk, RagDocument
from framework.runtime.config import Settings, get_settings
from framework.runtime.db import tenant_transaction

logger = structlog.get_logger(__name__)

_TOKEN_RE = re.compile(r"[\w\u0600-\u06FF]+", re.UNICODE)

EmbedFn = Callable[[str], list[float]]
AsyncEmbedFn = Callable[[str], Awaitable[list[float]]]


def normalize_embedding_dim(vec: list[float], dim: int = EMBEDDING_DIM) -> list[float]:
    """Fold/pad any semantic embedding vector to `dim` and L2-normalize for pgvector cosine distance."""
    if not vec:
        out = [0.0] * dim
        out[0] = 1.0
        return out
    if len(vec) == dim:
        folded = [float(v) for v in vec]
    elif len(vec) > dim:
        # Deterministic folded projection preserves semantic similarity across all input dimensions
        folded = [0.0] * dim
        for idx, val in enumerate(vec):
            folded[idx % dim] += float(val)
    else:
        folded = [float(v) for v in vec] + [0.0] * (dim - len(vec))
    norm = math.sqrt(sum(v * v for v in folded)) or 1.0
    return [v / norm for v in folded]


def compute_deterministic_embedding(content: str, dim: int = EMBEDDING_DIM) -> list[float]:
    """
    Fast, Unicode-aware (Arabic + English) hashed feature vector normalized to unit length.
    Provides real pgvector cosine similarity offline/locally and can be swapped via embed_fn.
    """
    vec = [0.0] * dim
    tokens = _TOKEN_RE.findall((content or "").lower())
    if not tokens:
        vec[0] = 1.0
        return vec

    for tok in tokens:
        digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "big") % dim
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign
        # Character 3-grams improve Arabic morphological/prefix recall
        if len(tok) >= 4:
            for i in range(len(tok) - 2):
                gram = tok[i : i + 3]
                gd = hashlib.blake2b(gram.encode("utf-8"), digest_size=4).digest()
                gidx = int.from_bytes(gd, "big") % dim
                vec[gidx] += 0.35

    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def _chunk_text(content: str, chunk_size: int = 500, overlap: int = 80) -> list[str]:
    cleaned = content.strip()
    if not cleaned:
        return []
    if len(cleaned) <= chunk_size:
        return [cleaned]
    chunks: list[str] = []
    start = 0
    step = max(1, chunk_size - overlap)
    while start < len(cleaned):
        part = cleaned[start : start + chunk_size].strip()
        if part:
            chunks.append(part)
        if start + chunk_size >= len(cleaned):
            break
        start += step
    return chunks


def _vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{v:.6f}" for v in vec) + "]"


class HybridRAGService:
    """
    Multi-tenant Hybrid RAG (pgvector Cosine + PostgreSQL Full-Text RRF)
    enforcing FORCE RLS and Pre-Retrieval Role ACL strictly inside SQL BEFORE scoring.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        embed_fn: EmbedFn | None = None,
        async_embed_fn: AsyncEmbedFn | None = None,
        cfg: Settings | None = None,
    ) -> None:
        self._sf = session_factory
        self._embed_fn = embed_fn
        self._async_embed_fn = async_embed_fn
        self._cfg = cfg or get_settings()

    async def _compute_embedding(self, content: str, *, api_key: str = "") -> tuple[list[float], str]:
        if self._async_embed_fn is not None:
            try:
                raw_vec = await self._async_embed_fn(content)
                return normalize_embedding_dim(raw_vec), "semantic_custom"
            except Exception as exc:  # noqa: BLE001
                logger.warning("rag_custom_async_embedding_failed", error=str(exc))
                return compute_deterministic_embedding(content), "deterministic_fallback"

        if self._embed_fn is not None:
            return normalize_embedding_dim(self._embed_fn(content)), "custom_sync"

        effective_key = (api_key or self._cfg.gemini_api_key or "").strip()
        if effective_key:
            try:
                import litellm

                model = self._cfg.litellm_embedding_model
                kwargs: dict[str, Any] = {
                    "model": model,
                    "input": [content],
                    "dimensions": EMBEDDING_DIM,
                    "api_key": effective_key,
                }
                resp = await litellm.aembedding(**kwargs)
                data = resp.data if hasattr(resp, "data") else resp.get("data", [])
                first = data[0] if data else None
                raw = first["embedding"] if isinstance(first, dict) else getattr(first, "embedding", None)
                if raw:
                    return normalize_embedding_dim([float(x) for x in raw]), "semantic_litellm"
            except Exception as exc:  # noqa: BLE001
                logger.warning("rag_litellm_embedding_fallback", error=str(exc))
                return compute_deterministic_embedding(content), "deterministic_fallback"

        return compute_deterministic_embedding(content), "deterministic_local"

    async def ingest_document(
        self,
        *,
        org_id: UUID,
        title: str,
        content: str,
        allowed_roles: list[str] | None = None,
        source_uri: str = "",
        metadata: dict[str, Any] | None = None,
        chunk_size: int = 500,
        api_key: str = "",
    ) -> dict[str, Any]:
        norm_roles = sorted({r.strip() for r in (allowed_roles or []) if r.strip()})
        parts = _chunk_text(content, chunk_size=chunk_size)
        embeddings: list[list[float]] = []
        embedding_mode = "deterministic_local"
        for chunk_text in parts:
            vec, mode = await self._compute_embedding(chunk_text, api_key=api_key)
            embeddings.append(vec)
            embedding_mode = mode

        async with tenant_transaction(org_id, self._sf) as session:
            doc = RagDocument(
                org_id=org_id,
                title=title.strip(),
                source_uri=source_uri.strip(),
                allowed_roles_json=norm_roles,
                metadata_json=metadata or {},
            )
            session.add(doc)
            await session.flush()

            for idx, (chunk_text, vec) in enumerate(zip(parts, embeddings, strict=True)):
                session.add(
                    RagChunk(
                        org_id=org_id,
                        document_id=doc.id,
                        chunk_index=idx,
                        content=chunk_text,
                        allowed_roles_json=norm_roles,
                        embedding=vec,
                    )
                )
            await session.flush()
            doc_id = doc.id

        return {
            "document_id": str(doc_id),
            "title": title.strip(),
            "chunks_count": len(parts),
            "allowed_roles": norm_roles,
            "embedding_mode": embedding_mode,
        }

    async def hybrid_search(
        self,
        *,
        org_id: UUID,
        role: str,
        query: str,
        limit: int = 5,
        is_superadmin: bool = False,
        api_key: str = "",
    ) -> list[dict[str, Any]]:
        """
        Execute Pre-Retrieval ACL + FORCE RLS + Reciprocal Rank Fusion (pgvector + FTS).
        Unauthorized chunks are excluded BEFORE vector distance or FTS ranking runs.
        """
        query_vec, _ = await self._compute_embedding(query, api_key=api_key)
        qvec = _vector_literal(query_vec)
        sql = text(
            """
            WITH acl_chunks AS (
                SELECT c.id, c.document_id, d.title, c.chunk_index, c.content,
                       c.allowed_roles_json, c.embedding
                FROM rag_chunks c
                JOIN rag_documents d ON d.id = c.document_id
                WHERE (
                    :is_superadmin = true
                    OR jsonb_array_length(c.allowed_roles_json) = 0
                    OR c.allowed_roles_json ? :user_role
                )
            ),
            vec_ranked AS (
                SELECT id,
                       ROW_NUMBER() OVER (ORDER BY embedding <=> CAST(:qvec AS vector)) AS v_rank,
                       1.0 - (embedding <=> CAST(:qvec AS vector)) AS cosine_score
                FROM acl_chunks
                LIMIT :pool_limit
            ),
            fts_ranked AS (
                SELECT id,
                       ROW_NUMBER() OVER (
                           ORDER BY ts_rank_cd(to_tsvector('simple', content), plainto_tsquery('simple', :query)) DESC
                       ) AS f_rank,
                       ts_rank_cd(to_tsvector('simple', content), plainto_tsquery('simple', :query)) AS fts_score
                FROM acl_chunks
                WHERE to_tsvector('simple', content) @@ plainto_tsquery('simple', :query)
                LIMIT :pool_limit
            )
            SELECT a.id,
                   a.document_id,
                   a.title,
                   a.chunk_index,
                   a.content,
                   a.allowed_roles_json,
                   COALESCE(1.0 / (60.0 + v.v_rank), 0.0) + COALESCE(1.0 / (60.0 + f.f_rank), 0.0) AS rrf_score,
                   COALESCE(v.cosine_score, 0.0) AS cosine_score,
                   COALESCE(f.fts_score, 0.0) AS fts_score
            FROM acl_chunks a
            LEFT JOIN vec_ranked v ON v.id = a.id
            LEFT JOIN fts_ranked f ON f.id = a.id
            WHERE v.id IS NOT NULL OR f.id IS NOT NULL
            ORDER BY rrf_score DESC, cosine_score DESC
            LIMIT :top_k
            """
        )
        async with tenant_transaction(org_id, self._sf) as session:
            rows = (
                await session.execute(
                    sql,
                    {
                        "is_superadmin": is_superadmin,
                        "user_role": role,
                        "qvec": qvec,
                        "query": query,
                        "pool_limit": max(20, limit * 4),
                        "top_k": limit,
                    },
                )
            ).mappings().all()

        return [
            {
                "chunk_id": str(r["id"]),
                "document_id": str(r["document_id"]),
                "title": r["title"],
                "chunk_index": int(r["chunk_index"]),
                "content": r["content"],
                "allowed_roles": list(r["allowed_roles_json"] or []),
                "rrf_score": round(float(r["rrf_score"]), 6),
                "cosine_score": round(float(r["cosine_score"]), 4),
                "fts_score": round(float(r["fts_score"]), 4),
            }
            for r in rows
        ]

    async def list_documents(self, org_id: UUID) -> list[dict[str, Any]]:
        """List all tenant-isolated RAG documents stored in PostgreSQL with first-chunk preview."""
        async with tenant_transaction(org_id, self._sf) as session:
            docs = (await session.execute(select(RagDocument).order_by(RagDocument.created_at.desc()))).scalars().all()
            chunks = (
                await session.execute(select(RagChunk).where(RagChunk.chunk_index == 0))
            ).scalars().all()
        excerpt_by_doc = {str(c.document_id): c.content[:220] for c in chunks}
        return [
            {
                "id": str(d.id),
                "title": d.title,
                "source_uri": d.source_uri,
                "allowed_roles": list(d.allowed_roles_json or []),
                "metadata": dict(d.metadata_json or {}),
                "sector": str((d.metadata_json or {}).get("sector") or ""),
                "excerpt": excerpt_by_doc.get(str(d.id), ""),
                "created_at": d.created_at.strftime("%Y-%m-%d %H:%M") if d.created_at else "",
            }
            for d in docs
        ]

    async def delete_document(self, org_id: UUID, document_id: UUID) -> bool:
        """Delete a tenant-isolated RAG document and cascade-delete its pgvector chunks."""
        async with tenant_transaction(org_id, self._sf) as session:
            res = await session.execute(
                delete(RagDocument).where(RagDocument.id == document_id).returning(RagDocument.id)
            )
            return res.scalar_one_or_none() is not None
