"""`query_lightrag_graph`: LightRAG's graph and the typed graph of TDD §5.2, read-only.

Two sources answer a graph query for one project:

- **LightRAG** (`aquery_data`, no answer generation): `MODEL_FAST` names the query's
  keywords, and LightRAG returns the entities, relations and source chunks of its
  graph that match them, in the requested mode (`local`: entities, `global`:
  relations, `hybrid`: both). Its instances are built exactly like the ingest
  worker's (`backend/app/graph/lightrag_index.py`, `build_lightrag()`): the same
  storages, embedding model name, dimensions and tokenizer, with the response cache
  off. Anything else would read other tables than the worker writes;
  `test_lightrag_is_configured_like_the_ingest_worker` compares the two.
- **The typed graph**, by deterministic Cypher on the project's `workspace`:
  the `MetricResult`s of the methods and datasets the query or LightRAG names,
  the `CONTRADICTS` edges between papers, and the `CITES` lineage. These are the
  facts that make a conflict visible: two papers' numbers for the same method,
  dataset, metric and split.

The query is anchored three ways: methods and datasets whose name occurs in the
query, LightRAG entities whose name is a method or dataset of the project, and the
papers of the chunks LightRAG retrieved. `local` returns reported results;
`global` returns contradictions and citations; `hybrid` returns all of them.
"""

import asyncio
import logging
import re
import unicodedata
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, LiteralString, Protocol

import numpy as np
from citeguard_contracts import GraphContext, GraphEntity, GraphRelation
from lightrag import LightRAG, QueryParam
from lightrag.utils import EmbeddingFunc, TiktokenTokenizer, Tokenizer
from neo4j import AsyncDriver

from corpus_rag_mcp.embeddings import DIMENSIONS, QueryEmbedder
from corpus_rag_mcp.store import ChunkSource

log = logging.getLogger(__name__)

Mode = Literal["local", "global", "hybrid"]

# Kept equal to backend/app/graph/lightrag_index.py.
EMBEDDING_MAX_TOKENS = 8192
TIKTOKEN_MODEL = "gpt-4o-mini"
CHAT_OPTIONS = ("response_format", "temperature")

# Bounds on one answer, so the agent's context stays small.
MAX_PASSAGES = 6
MAX_LIGHTRAG_ITEMS = 20
MAX_RESULTS = 40
MAX_EDGES = 200
LINEAGE_HOPS = 3


class ChatModel(Protocol):
    async def complete(
        self,
        messages: Sequence[Mapping[str, Any]],
        response_format: Mapping[str, Any] | None = None,
        temperature: float | None = None,
    ) -> str: ...


def model_function(chat: ChatModel) -> Any:
    """LightRAG's `llm_model_func`, as in the ingest worker."""

    async def complete(
        prompt: str,
        system_prompt: str | None = None,
        history_messages: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> str:
        if kwargs.get("stream"):
            raise ValueError("streaming completions are not supported")
        messages: list[dict[str, Any]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.extend(history_messages or [])
        messages.append({"role": "user", "content": prompt})
        options = {key: kwargs[key] for key in CHAT_OPTIONS if kwargs.get(key) is not None}
        return await chat.complete(messages, **options)

    return complete


def embedding_function(embedder: QueryEmbedder, model_name: str) -> EmbeddingFunc:
    async def embed(texts: list[str], **_: Any) -> np.ndarray:
        return np.array([await embedder.embed_query(text) for text in texts], dtype=np.float32)

    # model_name suffixes LightRAG's vector tables: it must be MODEL_EMBEDDING.
    return EmbeddingFunc(
        embedding_dim=DIMENSIONS,
        max_token_size=EMBEDDING_MAX_TOKENS,
        func=embed,
        model_name=model_name,
    )


def build_lightrag(
    workspace: str,
    *,
    chat: ChatModel,
    embedder: QueryEmbedder,
    embedding_model: str,
    working_dir: Path,
    tokenizer: Tokenizer | None = None,
) -> LightRAG:
    """An uninitialised LightRAG for one project, configured like the ingest worker's."""
    return LightRAG(
        working_dir=str(working_dir),
        workspace=workspace,
        kv_storage="PGKVStorage",
        vector_storage="PGVectorStorage",
        graph_storage="Neo4JStorage",
        doc_status_storage="PGDocStatusStorage",
        embedding_func=embedding_function(embedder, embedding_model),
        llm_model_func=model_function(chat),
        tokenizer=tokenizer or TiktokenTokenizer(TIKTOKEN_MODEL),
        enable_llm_cache=False,
        enable_llm_cache_for_entity_extract=False,
    )


@dataclass(frozen=True)
class Retrieved:
    """What LightRAG returned: its entities and relations, and the chunk texts."""

    entities: list[dict[str, Any]] = field(default_factory=list)
    relations: list[dict[str, Any]] = field(default_factory=list)
    chunks: list[str] = field(default_factory=list)


class LightRagReader:
    """One LightRAG per workspace, built on first use and kept for the process."""

    def __init__(
        self,
        *,
        chat: ChatModel,
        embedder: QueryEmbedder,
        embedding_model: str,
        working_dir: Path,
        tokenizer: Tokenizer | None = None,
    ) -> None:
        self._chat = chat
        self._embedder = embedder
        self._embedding_model = embedding_model
        self._working_dir = working_dir
        self._tokenizer = tokenizer
        self._instances: dict[str, LightRAG] = {}
        self._lock = asyncio.Lock()

    def build(self, workspace: str) -> LightRAG:
        return build_lightrag(
            workspace,
            chat=self._chat,
            embedder=self._embedder,
            embedding_model=self._embedding_model,
            working_dir=self._working_dir,
            tokenizer=self._tokenizer,
        )

    async def _instance(self, workspace: str) -> LightRAG:
        async with self._lock:
            rag = self._instances.get(workspace)
            if rag is None:
                self._working_dir.mkdir(parents=True, exist_ok=True)
                rag = self.build(workspace)
                await rag.initialize_storages()
                self._instances[workspace] = rag
            return rag

    async def retrieve(self, workspace: str, query: str, mode: Mode) -> Retrieved:
        rag = await self._instance(workspace)
        answer = await rag.aquery_data(
            query, QueryParam(mode=mode, chunk_top_k=MAX_PASSAGES, enable_rerank=False)
        )
        if answer.get("status") != "success":
            # Nothing matched, or the model named no keywords.
            return Retrieved()
        data = answer.get("data") or {}
        return Retrieved(
            entities=list(data.get("entities") or [])[:MAX_LIGHTRAG_ITEMS],
            relations=list(data.get("relationships") or [])[:MAX_LIGHTRAG_ITEMS],
            chunks=[
                str(chunk["content"])
                for chunk in (data.get("chunks") or [])[:MAX_PASSAGES]
                if chunk.get("content")
            ],
        )

    async def close(self) -> None:
        for workspace, rag in list(self._instances.items()):
            try:
                await rag.finalize_storages()
            except Exception:
                log.exception("could not close LightRAG for workspace %s", workspace)
        self._instances.clear()


# --------------------------------------------------------------- typed graph


def name_key(text: str) -> str:
    """The matching key of a method or dataset name; equal to `app.graph.metrics.name_key`."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(re.sub(r"[^\w.+]+", " ", folded).split())


def mentioned(key: str, text_key: str) -> bool:
    """Whether the name with this key occurs in the text as whole words."""
    return len(key) >= 2 and f" {key} " in f" {text_key} "


def query_key(query: str) -> str:
    # A sentence-final full stop stays on the last word in name_key; drop it.
    return " ".join(word.rstrip(".") for word in name_key(query).split())


@dataclass(frozen=True)
class PaperInfo:
    paper_id: str
    cite_key: str
    title: str | None
    year: int | None


@dataclass(frozen=True)
class ResultFact:
    paper_id: str
    role: str
    method: str
    dataset: str
    dataset_version: str | None
    metric: str
    value: str
    unit: str | None
    split: str | None
    page: int | None


@dataclass(frozen=True)
class Contradiction:
    paper_id: str
    other_paper_id: str
    method: str
    dataset: str
    metric: str
    split: str | None
    value: str
    other_value: str


@dataclass
class TypedFacts:
    papers: dict[str, PaperInfo] = field(default_factory=dict)
    methods: list[str] = field(default_factory=list)
    datasets: list[str] = field(default_factory=list)
    results: list[ResultFact] = field(default_factory=list)
    contradictions: list[Contradiction] = field(default_factory=list)
    citations: list[tuple[str, str]] = field(default_factory=list)


ANCHORS: LiteralString = (
    "MATCH (n:Method {workspace: $workspace}) RETURN 'Method' AS label, n.key AS key, "
    "n.name AS name "
    "UNION ALL "
    "MATCH (n:Dataset {workspace: $workspace}) RETURN 'Dataset' AS label, n.key AS key, "
    "n.name AS name"
)

RESULTS: LiteralString = (
    "MATCH (p:Paper {workspace: $workspace})-[role:PROPOSES|EVALUATES]->"
    "(m:Method {workspace: $workspace})-[:REPORTED_METRIC]->"
    "(r:MetricResult {workspace: $workspace})-[:ON_DATASET]->(d:Dataset {workspace: $workspace}) "
    "WHERE r.paper_id = p.paper_id AND ("
    "  ((size($methods) > 0 OR size($datasets) > 0) "
    "   AND (size($methods) = 0 OR m.key IN $methods) "
    "   AND (size($datasets) = 0 OR d.key IN $datasets)) "
    "  OR p.paper_id IN $papers) "
    "OPTIONAL MATCH (r)-[:EXTRACTED_FROM]->(c:Chunk {workspace: $workspace}) "
    "RETURN DISTINCT p.paper_id AS paper_id, type(role) AS role, m.name AS method, "
    "d.name AS dataset, d.version AS dataset_version, r.name AS metric, "
    "r.value_text AS value, r.unit AS unit, r.split AS split, c.page_number AS page, "
    "r.result_id AS result_id "
    "ORDER BY method, dataset, metric, paper_id, result_id "
    "LIMIT $limit"
)

CONTRADICTIONS: LiteralString = (
    "MATCH (a:Paper {workspace: $workspace})-[c:CONTRADICTS]->(b:Paper {workspace: $workspace}) "
    "RETURN a.paper_id AS paper_id, b.paper_id AS other_paper_id, c.method AS method, "
    "c.dataset AS dataset, c.metric AS metric, c.split AS split, c.value AS value, "
    "c.other_value AS other_value "
    "ORDER BY paper_id, other_paper_id, method, dataset, metric "
    "LIMIT $limit"
)

# The papers an anchored paper cites, up to LINEAGE_HOPS away (where a number came
# from), and the papers that cite it (who repeated it).
LINEAGE: LiteralString = (
    "MATCH (a:Paper {workspace: $workspace}) WHERE a.paper_id IN $papers "
    "CALL (a) { "
    "  MATCH path = (a)-[:CITES*1..3]->(:Paper {workspace: $workspace}) "
    "  UNWIND relationships(path) AS edge RETURN edge "
    "  UNION "
    "  MATCH (:Paper {workspace: $workspace})-[edge:CITES]->(a) RETURN edge "
    "} "
    "WITH DISTINCT edge "
    "RETURN startNode(edge).paper_id AS citing, endNode(edge).paper_id AS cited "
    "ORDER BY citing, cited "
    "LIMIT $limit"
)

PAPERS: LiteralString = (
    "MATCH (p:Paper {workspace: $workspace}) WHERE p.paper_id IN $papers "
    "RETURN p.paper_id AS paper_id, p.cite_key AS cite_key, p.title AS title, p.year AS year"
)


class TypedGraph:
    """Read-only Cypher over the typed nodes of one workspace (TDD §5.2)."""

    def __init__(self, driver: AsyncDriver, database: str | None = None) -> None:
        self.driver = driver
        self.database = database

    async def _read(self, query: LiteralString, **params: Any) -> list[dict[str, Any]]:
        records, _, _ = await self.driver.execute_query(
            query, params, database_=self.database, routing_="r"
        )
        return [record.data() for record in records]

    async def facts(
        self,
        workspace: str,
        query: str,
        entity_names: Collection[str],
        paper_ids: Collection[str],
        mode: Mode,
    ) -> TypedFacts:
        facts = TypedFacts()
        text_key = query_key(query)
        entity_keys = {name_key(name) for name in entity_names}
        methods: set[str] = set()
        datasets: set[str] = set()
        for row in await self._read(ANCHORS, workspace=workspace):
            if row["key"] in entity_keys or mentioned(row["key"], text_key):
                if row["label"] == "Method":
                    methods.add(row["key"])
                    facts.methods.append(row["name"])
                else:
                    datasets.add(row["key"])
                    facts.datasets.append(row["name"])
        papers = set(paper_ids)

        if mode in ("local", "hybrid"):
            rows = await self._read(
                RESULTS,
                workspace=workspace,
                methods=sorted(methods),
                datasets=sorted(datasets),
                papers=sorted(papers),
                limit=MAX_RESULTS,
            )
            facts.results = [
                ResultFact(
                    paper_id=row["paper_id"],
                    role=row["role"],
                    method=row["method"],
                    dataset=row["dataset"],
                    dataset_version=row["dataset_version"],
                    metric=row["metric"],
                    value=row["value"],
                    unit=row["unit"],
                    split=row["split"],
                    page=row["page"],
                )
                for row in rows
            ]
            papers.update(result.paper_id for result in facts.results)

        if mode in ("global", "hybrid"):
            for row in await self._read(CONTRADICTIONS, workspace=workspace, limit=MAX_EDGES):
                on_topic = bool(methods or datasets) and (
                    (not methods or name_key(row["method"]) in methods)
                    and (not datasets or name_key(row["dataset"]) in datasets)
                )
                if on_topic or row["paper_id"] in papers or row["other_paper_id"] in papers:
                    facts.contradictions.append(Contradiction(**row))
            for contradiction in facts.contradictions:
                papers.update((contradiction.paper_id, contradiction.other_paper_id))
            rows = await self._read(
                LINEAGE, workspace=workspace, papers=sorted(papers), limit=MAX_EDGES
            )
            facts.citations = [(row["citing"], row["cited"]) for row in rows]
            for citing, cited in facts.citations:
                papers.update((citing, cited))

        if papers:
            for row in await self._read(PAPERS, workspace=workspace, papers=sorted(papers)):
                facts.papers[row["paper_id"]] = PaperInfo(**row)
        return facts


# ------------------------------------------------------------------ answer


def _value(value: str, unit: str | None) -> str:
    if not unit:
        return value
    return f"{value}{unit}" if unit == "%" else f"{value} {unit}"


def _split(split: str | None) -> str:
    return f" ({split})" if split else ""


def assemble(
    mode: Mode,
    retrieved: Retrieved,
    sources: Mapping[str, ChunkSource],
    facts: TypedFacts,
) -> GraphContext:
    """The tool's answer: readable context first, then entities and relations."""

    def cite(paper_id: str) -> str:
        info = facts.papers.get(paper_id)
        return info.cite_key if info else f"paper {paper_id}"

    lines: list[str] = []
    entities: dict[tuple[str, str], GraphEntity] = {}
    relations: dict[tuple[str, str, str], GraphRelation] = {}

    def entity(name: str, kind: str, description: str | None = None) -> None:
        entities.setdefault(
            (name, kind), GraphEntity(name=name, type=kind, description=description)
        )

    def relation(source: str, target: str, kind: str, description: str | None = None) -> None:
        relations.setdefault(
            (source, target, kind),
            GraphRelation(source=source, target=target, type=kind, description=description),
        )

    for info in facts.papers.values():
        details = ", ".join(str(part) for part in (info.title, info.year) if part)
        entity(info.cite_key, "Paper", details or None)

    if facts.contradictions:
        lines.append("Conflicting results between papers of the project:")
        for c in facts.contradictions:
            what = f"{c.method} {c.metric} on {c.dataset}{_split(c.split)}"
            lines.append(
                f"- {cite(c.paper_id)} reports {what} = {c.value}, "
                f"but {cite(c.other_paper_id)} reports {c.other_value}."
            )
            relation(
                cite(c.paper_id),
                cite(c.other_paper_id),
                "CONTRADICTS",
                f"{what}: {c.value} vs {c.other_value}",
            )
        lines.append("")

    if facts.results:
        lines.append("Reported results:")
        for r in facts.results:
            paper = cite(r.paper_id)
            page = f", page {r.page}" if r.page else ""
            dataset = f"{r.dataset} {r.dataset_version}" if r.dataset_version else r.dataset
            value = _value(r.value, r.unit)
            lines.append(
                f"- {paper}{page}: {r.method} ({r.role.lower()}) "
                f"{r.metric} on {dataset}{_split(r.split)} = {value}"
            )
            result_name = f"{paper}: {r.method} {r.metric} on {r.dataset}{_split(r.split)}"
            entity(r.method, "Method")
            entity(r.dataset, "Dataset", r.dataset_version)
            entity(result_name, "MetricResult", f"{value}{page}")
            relation(paper, r.method, r.role)
            relation(r.method, result_name, "REPORTED_METRIC")
            relation(result_name, r.dataset, "ON_DATASET")
        lines.append("")

    if facts.citations:
        lines.append("Citations between papers of the project:")
        for citing, cited in facts.citations:
            lines.append(f"- {cite(citing)} cites {cite(cited)}")
            relation(cite(citing), cite(cited), "CITES")
        lines.append("")

    for name in facts.methods:
        entity(name, "Method")
    for name in facts.datasets:
        entity(name, "Dataset")

    if retrieved.entities:
        lines.append("Knowledge-graph entities:")
        for item in retrieved.entities:
            name = str(item.get("entity_name") or "").strip()
            if not name:
                continue
            kind = str(item.get("entity_type") or "entity").strip()
            description = str(item.get("description") or "").strip() or None
            lines.append(f"- {name} ({kind})" + (f": {description}" if description else ""))
            entity(name, kind, description)
        lines.append("")

    if retrieved.relations:
        lines.append("Knowledge-graph relations:")
        for item in retrieved.relations:
            source = str(item.get("src_id") or "").strip()
            target = str(item.get("tgt_id") or "").strip()
            if not (source and target):
                continue
            kind = str(item.get("keywords") or "related").strip()
            description = str(item.get("description") or "").strip() or None
            lines.append(
                f"- {source} -> {target} ({kind})" + (f": {description}" if description else "")
            )
            relation(source, target, kind, description)
        lines.append("")

    if retrieved.chunks:
        lines.append("Source passages:")
        for text in retrieved.chunks:
            origin = sources.get(text)
            where = f"{origin.cite_key}, page {origin.page_number}" if origin else "unknown paper"
            lines.append(f"[{where}]\n{text}")
        lines.append("")

    context = "\n".join(lines).strip() or "The knowledge graph has nothing on this query."
    return GraphContext(
        mode=mode,
        context=context,
        entities=list(entities.values()),
        relations=list(relations.values()),
    )


def chunk_papers(sources: Mapping[str, ChunkSource]) -> set[str]:
    return {str(source.paper_id) for source in sources.values()}
