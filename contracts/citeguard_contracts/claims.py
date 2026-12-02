"""The output of `claim_extractor` (TDD §3.1): the cited claims of one chapter file.

One `ExtractedClaim` audits one citation. A sentence citing several papers
(`\\cite{a,b}`) yields one claim per key, because the claim cache fingerprint
and the benchmark's extraction recall are both per `cite_key`.
"""

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ExtractedClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_text: str = Field(..., min_length=1, description="The claim as written in the thesis")
    cite_key: str = Field(..., min_length=1, max_length=128, description="The one key audited")
    line_start: int = Field(..., ge=1, description="1-based line in the source file")
    line_end: int = Field(..., ge=1, description="Inclusive; equals line_start for one line")
    section: str | None = Field(default=None, description="Heading of the enclosing section")

    @model_validator(mode="after")
    def validate_lines(self) -> "ExtractedClaim":
        if self.line_end < self.line_start:
            raise ValueError("line_end must not be before line_start")
        return self


class ExtractedClaimBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_path: str = Field(..., min_length=1, description="Relative to the project directory")
    claims: list[ExtractedClaim]
