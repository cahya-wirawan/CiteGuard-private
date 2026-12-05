"""Record formats of `benchmarks/data/` (EVALUATION.md, "Format").

`papers.csv` holds one `PaperRecord` per corpus paper and `claims.jsonl` one
`ClaimRecord` per benchmark line. The rules that concern a single record are
validators here; rules across records and files are in `dataset.py`.
"""

import re
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Label = Literal["SUPPORTED", "PARTIALLY_SUPPORTED", "CONTRADICTED", "NOT_FOUND"]
FailureMode = Literal[
    "numeric_drift",
    "polarity_inversion",
    "scope_inflation",
    "citation_key_swap",
    "fabricated_metric",
]
# The four tracks of the group (IMPLEMENTATION_PLAN.md); annotators are named by track.
Member = Literal["A", "B", "C", "D"]
ChapterFile = Literal["chapter_clean.tex", "chapter_corrupted.tex"]

# The default expected label per failure mode (EVALUATION.md, "Corruptions"). The
# reviewer may decide otherwise for a specific claim; the validator then warns.
DEFAULT_LABEL: dict[FailureMode, Label] = {
    "numeric_drift": "CONTRADICTED",
    "polarity_inversion": "CONTRADICTED",
    "scope_inflation": "PARTIALLY_SUPPORTED",
    "citation_key_swap": "NOT_FOUND",
    "fabricated_metric": "NOT_FOUND",
}

# The split of the 90 corrupted twins over the failure modes (EVALUATION.md, "Corruptions").
CORRUPTION_TARGETS: dict[FailureMode, int] = {
    "numeric_drift": 25,
    "polarity_inversion": 10,
    "scope_inflation": 15,
    "citation_key_swap": 20,
    "fabricated_metric": 20,
}

# arXiv licences, as https://arxiv.org/licenses/ lists them, by SPDX-style name.
Licence = Literal[
    "CC-BY-4.0",
    "CC-BY-SA-4.0",
    "CC-BY-NC-4.0",
    "CC-BY-NC-SA-4.0",
    "CC-BY-NC-ND-4.0",
    "CC0-1.0",
    "arXiv-nonexclusive-1.0",
]

CiteKey = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]*[0-9]{4}[a-z]?$")]
# Always with its version, so the PDF and its hash are fixed.
ARXIV_ID = re.compile(r"^(\d{4}\.\d{4,5}|[a-z][a-z\-]*(\.[A-Z]{2})?/\d{7})v\d+$")
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class PaperRecord(BaseModel):
    """One row of `papers.csv`. `sha256` is empty until the PDF is first fetched
    (`python -m citeguard_bench fetch --record-hashes`)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    cite_key: CiteKey
    arxiv_id: Annotated[str, Field(pattern=ARXIV_ID.pattern)]
    title: Text
    year: Annotated[int, Field(ge=1990, le=2100)]
    licence: Licence
    sha256: Sha256 | None = None

    @property
    def pdf_url(self) -> str:
        return f"https://arxiv.org/pdf/{self.arxiv_id}"

    @property
    def pdf_name(self) -> str:
        return f"{self.cite_key}.pdf"


class GraphConflict(BaseModel):
    """For a contradiction probe: the other corpus paper that reports a different
    value on the same dataset and metric, and where."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    cite_key: CiteKey
    quote: Text
    page: Annotated[int, Field(ge=1)]


class ClaimRecord(BaseModel):
    """One line of `claims.jsonl`, joined to the chapter by `file` and `line`.

    Ground-truth claims are `C001a`, `C002a`, … in `chapter_clean.tex`; their
    corrupted twins are `C001b`, … in `chapter_corrupted.tex`, with the same
    `pair_id` (`C001`). `claim_text` is the whole line of the `.tex` file, including
    its single `\\cite{…}`.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    claim_id: Annotated[str, Field(pattern=r"^C\d{3}[ab]$")]
    pair_id: Annotated[str, Field(pattern=r"^C\d{3}$")]
    file: ChapterFile
    line: Annotated[int, Field(ge=1)]
    claim_text: Text
    cite_key: CiteKey
    label: Label
    failure_mode: FailureMode | None = None
    is_numeric: bool
    gold_quote: Text
    gold_page: Annotated[int, Field(ge=1)]
    # Additions to the EVALUATION.md example, needed to check its selection rules:
    # the section the evidence is in ("4.2"), and whether it is in a table.
    gold_section: Text
    gold_in_table: bool
    gold_value_paper: Text | None = None
    gold_value_claim: Text | None = None
    graph_conflict_expected: bool = False
    graph_conflict: GraphConflict | None = None
    # Citation-key swaps only: the paper that really supports the claim.
    gold_cite_key: CiteKey | None = None
    annotator: Member
    # Empty until a second member has checked the claim against the paper.
    verifier: Member | None = None

    @property
    def is_clean(self) -> bool:
        return self.claim_id.endswith("a")

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        problems: list[str] = []
        if self.claim_id[:-1] != self.pair_id:
            problems.append(f"claim_id {self.claim_id} does not belong to pair {self.pair_id}")
        if self.is_clean:
            if self.file != "chapter_clean.tex":
                problems.append("a ground-truth claim (…a) belongs in chapter_clean.tex")
            if self.label != "SUPPORTED":
                problems.append("a ground-truth claim is SUPPORTED by definition")
            if self.failure_mode is not None:
                problems.append("a ground-truth claim has no failure_mode")
        else:
            if self.file != "chapter_corrupted.tex":
                problems.append("a corrupted claim (…b) belongs in chapter_corrupted.tex")
            if self.failure_mode is None:
                problems.append("a corrupted claim needs a failure_mode")
        if (self.failure_mode == "citation_key_swap") != (self.gold_cite_key is not None):
            problems.append("gold_cite_key is set exactly for citation-key swaps")
        if self.gold_cite_key is not None and self.gold_cite_key == self.cite_key:
            problems.append("gold_cite_key must differ from the swapped-in cite_key")
        if self.is_numeric:
            if self.gold_value_paper is None or self.gold_value_claim is None:
                problems.append("a numeric claim needs gold_value_paper and gold_value_claim")
        elif self.gold_value_paper is not None or self.gold_value_claim is not None:
            problems.append("gold values are only recorded for numeric claims")
        if self.failure_mode == "numeric_drift":
            if not self.is_numeric:
                problems.append("numeric drift applies only to numeric claims")
            elif self.gold_value_paper == self.gold_value_claim:
                problems.append("numeric drift must change the value")
        if self.graph_conflict_expected != (self.graph_conflict is not None):
            problems.append("graph_conflict is recorded exactly when graph_conflict_expected")
        if self.graph_conflict is not None and self.graph_conflict.cite_key == self.cite_key:
            problems.append("the conflicting paper must be another corpus paper")
        if self.verifier is not None and self.verifier == self.annotator:
            problems.append("the verifier must be a different member than the annotator")
        if problems:
            raise ValueError("; ".join(problems))
        return self
