"""The per-claim graph of TDD §3.1.

The three agents are parameters, so the same graph runs with the real
`LlmAgent`s (W2-08, W2-09, assembled in W2-10) and with stand-ins in tests.
`faithfulness_judge`, `cache_writer` and `result_emitter` have several incoming
edges and are plain nodes: a plain node runs when any predecessor triggers it,
whereas a `JoinNode` would wait for all of them and the cache-hit and retry
paths would never finish.
"""

from google.adk.workflow import START, BaseNode, Workflow

from app.pipeline.nodes import DeterministicNodes
from app.pipeline.state import (
    CACHE_HIT,
    CACHE_MISS,
    NEEDS_PATCH,
    RETRY_JUDGE,
    UNGROUNDED,
    VERIFIED_OK,
)

WORKFLOW_NAME = "citeguard_claim_pipeline"


def build_claim_workflow(
    nodes: DeterministicNodes,
    *,
    evidence_retriever: BaseNode,
    faithfulness_judge: BaseNode,
    revision_patcher: BaseNode,
    name: str = WORKFLOW_NAME,
) -> Workflow:
    return Workflow(
        name=name,
        edges=[
            (START, nodes.cache_router),
            (
                nodes.cache_router,
                {CACHE_HIT: nodes.result_emitter, CACHE_MISS: evidence_retriever},
            ),
            (
                evidence_retriever,
                nodes.evidence_sanitizer,
                faithfulness_judge,
                nodes.quote_verifier,
            ),
            (
                nodes.quote_verifier,
                {
                    RETRY_JUDGE: faithfulness_judge,
                    VERIFIED_OK: nodes.cache_writer,
                    NEEDS_PATCH: revision_patcher,
                    UNGROUNDED: nodes.result_emitter,
                },
            ),
            (revision_patcher, nodes.cache_writer),
            (nodes.cache_writer, nodes.result_emitter),
        ],
    )
