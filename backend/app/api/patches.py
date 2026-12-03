"""Reviewing a suggested revision patch (TDD §7.1).

`PATCH /patches/{patch_id}` records the author's decision on a patch of an audit
report: `ACCEPTED`, `DISMISSED`, or back to `PENDING` to undo either. Any state
may follow any other, and repeating a state is allowed. Accepting writes nothing
to the thesis (CiteGuard never does): the author applies the diff themselves, and
the decision is what the workbench shows after a reload. A citation-only patch
(no diff) is reviewed the same way.

Ownership is checked through the patch's claim, run and project in one query, so
a patch of another user's project and a missing patch both answer
`404 patch_not_found`. Unknown fields are refused with 422.

A re-audit stores new patches, so a decision belongs to one run's patch: the
claim cache serves the same patch again as `PENDING` on the next run. What stops
a dismissed finding from being raised again is long-term memory (W3-05):
`remember: true` with `DISMISSED` keeps the claim as a remembered exception in
`author_memories`, and the next audit marks the finding suppressed and stores
its patch already dismissed. `remember: false` with `DISMISSED` forgets it and
keeps the dismissal; `ACCEPTED` or `PENDING` forget it as well, since accepting
the fix or undoing the dismissal says the finding was real. `remember: true`
with any other state is refused with 422. The answer's `remembered` says whether
the claim is remembered now (`app.memory.service.review_patch`).
"""

import uuid

from citeguard_contracts import ReportPatch, ReviewState
from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.api.audits import report_patch
from app.api.deps import SessionDep
from app.api.errors import ApiError
from app.auth.deps import CurrentUser
from app.db.repositories import AuditRunRepository, RevisionPatchRepository
from app.memory.service import review_patch as record_review

router = APIRouter(tags=["patches"])


class PatchReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review_state: ReviewState = Field(
        ..., description="ACCEPTED or DISMISSED, or PENDING to undo the review"
    )
    remember: bool | None = Field(
        default=None,
        description="With DISMISSED: true keeps the finding as a remembered exception, so "
        "the next audit does not raise it again; false forgets it. Omitted: unchanged",
    )

    @model_validator(mode="after")
    def _remember_needs_dismissal(self) -> "PatchReview":
        if self.remember and self.review_state != "DISMISSED":
            raise ValueError("only a dismissed patch can be remembered")
        return self


@router.patch(
    "/patches/{patch_id}",
    responses={404: {"description": "No such patch, or a patch of another user's project"}},
)
async def review_patch(
    patch_id: uuid.UUID, body: PatchReview, user: CurrentUser, db: SessionDep
) -> ReportPatch:
    patches = RevisionPatchRepository(db)
    owned = await patches.get_for_owner(patch_id, user.id)
    if owned is None:
        raise ApiError(404, "patch_not_found", "No such patch.")
    patch, claim = owned
    run = await AuditRunRepository(db).get(claim.audit_run_id)
    assert run is not None  # the ownership query joined it
    remembered = await record_review(
        db, patch, claim, run.project_id, user.id, body.review_state, body.remember
    )
    await db.commit()
    await db.refresh(patch)  # reviewed_at is the database's now()
    return report_patch(claim, patch, remembered)
