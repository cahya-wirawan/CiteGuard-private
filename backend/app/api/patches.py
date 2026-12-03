"""Reviewing a suggested revision patch (TDD §7.1).

`PATCH /patches/{patch_id}` records the author's decision on a patch of an audit
report: `ACCEPTED`, `DISMISSED`, or back to `PENDING` to undo either. Any state
may follow any other, and repeating a state is allowed. Accepting writes nothing
to the thesis (CiteGuard never does): the author applies the diff themselves, and
the decision is what the workbench shows after a reload. A citation-only patch
(no diff) is reviewed the same way.

Ownership is checked through the patch's claim, run and project in one query, so
a patch of another user's project and a missing patch both answer
`404 patch_not_found`. Unknown fields are refused with 422; W3-05 adds
`remember` here, which writes a suppression rule into `author_memories` when a
patch is dismissed.

A re-audit stores new patches, so a decision belongs to one run's patch: the
claim cache serves the same patch again as `PENDING` on the next run, and it is
long-term memory (W3-05), not this review, that stops a dismissed finding from
being raised again.
"""

import uuid

from citeguard_contracts import ReportPatch, ReviewState
from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from app.api.audits import report_patch
from app.api.deps import SessionDep
from app.api.errors import ApiError
from app.auth.deps import CurrentUser
from app.db.repositories import RevisionPatchRepository

router = APIRouter(tags=["patches"])


class PatchReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review_state: ReviewState = Field(
        ..., description="ACCEPTED or DISMISSED, or PENDING to undo the review"
    )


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
    await patches.set_review_state(patch.id, body.review_state)
    await db.commit()
    await db.refresh(patch)  # reviewed_at is the database's now()
    return report_patch(claim, patch)
