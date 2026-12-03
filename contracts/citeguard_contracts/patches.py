"""What `revision_patcher` produces (TDD §3.2, §3.5).

`PatchDecision` is the model's own answer, under constrained decoding: why the
lines were changed and which of the papers `search_candidate_citations`
returned it recommends. The diff is not part of it. `RevisionPatch` is the
checked result the patcher stores under the `patch` state key, assembled from
what the tools returned: the unified diff from `generate_latex_diff` and the
recommended candidates as the search returned them, so neither the diff nor a
citation can be invented by the model. It is cached with the verdict and
persisted as a `revision_patches` row.
"""

from pydantic import BaseModel, ConfigDict, Field

from citeguard_contracts.tools import CandidateCitation

MAX_RECOMMENDED = 3


class PatchDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rationale: str = Field(
        ...,
        max_length=700,
        description="Why the lines were changed (or not), for the author reviewing the patch",
    )
    recommended_citations: list[str] = Field(
        default_factory=list,
        description=(
            f"At most {MAX_RECOMMENDED}: the DOI, arXiv ID or exact title of papers that "
            "search_candidate_citations returned and that support the claim better"
        ),
    )


class RevisionPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_path: str | None = Field(..., description="Relative to the project; None without a diff")
    line_start: int = Field(..., ge=1)
    line_end: int = Field(..., ge=1)
    unified_diff: str | None = Field(
        default=None, description="From generate_latex_diff; touches only the claim's lines"
    )
    candidate_citations: list[CandidateCitation] = Field(default_factory=list)
    rationale: str = ""
