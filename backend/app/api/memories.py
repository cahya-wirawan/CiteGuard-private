"""The author's remembered exceptions in a project (TDD §6.4, §7.1; W3-05).

`GET /projects/{project_id}/memories` lists what the author keeps in long-term
memory for the project, oldest first; `DELETE /projects/{project_id}/memories/{id}`
forgets one, so that the next audit raises its finding again. Both are scoped to
the project's owner (`OwnedProject`) and to their own memories; a memory of
another project, and a missing one, answer `404 memory_not_found`.

Memories are written by reviewing a patch (`PATCH /patches/{id}` with
`remember`), not here.
"""

import uuid
from typing import cast

from citeguard_contracts import MemoryType, RememberedException
from fastapi import APIRouter, Response

from app.api.deps import SessionDep
from app.api.errors import ApiError
from app.auth.deps import CurrentUser, OwnedProject
from app.db.models import AuthorMemory
from app.db.repositories import AuthorMemoryRepository

router = APIRouter(prefix="/projects/{project_id}/memories", tags=["memories"])


def remembered_exception(memory: AuthorMemory) -> RememberedException:
    return RememberedException(
        memory_id=memory.id,
        memory_type=cast(MemoryType, memory.memory_type),
        content=memory.content,
        claim_fingerprint=memory.claim_fingerprint,
        claim_id=memory.claim_audit_id,
        created_at=memory.created_at,
    )


@router.get("")
async def list_memories(
    project: OwnedProject, user: CurrentUser, db: SessionDep
) -> list[RememberedException]:
    memories = await AuthorMemoryRepository(db).list_for_author(project.id, user.id)
    return [remembered_exception(m) for m in memories]


@router.delete(
    "/{memory_id}",
    status_code=204,
    responses={404: {"description": "No such memory of the author in this project"}},
)
async def forget_memory(
    memory_id: uuid.UUID, project: OwnedProject, user: CurrentUser, db: SessionDep
) -> Response:
    memories = AuthorMemoryRepository(db)
    memory = await memories.get(memory_id)
    if memory is None or memory.project_id != project.id or memory.user_id != user.id:
        raise ApiError(404, "memory_not_found", "No such memory.")
    await memories.delete(memory)
    await db.commit()
    return Response(status_code=204)
