"""``/memory/facts`` (contract §4)."""

from __future__ import annotations

from fastapi import APIRouter, Response

from santro.api.deps import ServicesDep
from santro.api.errors import SantroError
from santro.api.pagination import DEFAULT_LIMIT, LimitQuery, decode_cursor
from santro.api.schemas import Fact, FactCreate, FactUpdate, Page
from santro.api.schemas.models import FactKind

router = APIRouter()


@router.get("/memory/facts", response_model=Page[Fact], tags=["memory"])
async def list_facts(
    services: ServicesDep,
    kind: FactKind | None = None,
    q: str | None = None,
    limit: LimitQuery = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> Page[Fact]:
    return await services.facts.list(limit=limit, offset=decode_cursor(cursor), kind=kind, q=q)


@router.post("/memory/facts", status_code=201, response_model=Fact, tags=["memory"])
async def create_fact(body: FactCreate, services: ServicesDep) -> Fact:
    return await services.facts.create(kind=body.kind, content=body.content, key=body.key)


@router.patch("/memory/facts/{fact_id}", response_model=Fact, tags=["memory"])
async def update_fact(fact_id: str, body: FactUpdate, services: ServicesDep) -> Fact:
    changes = body.model_dump(exclude_unset=True)
    if "content" in changes and changes["content"] is None:
        raise SantroError("validation_error", "content cannot be null")
    if "key" in changes:
        return await services.facts.update(fact_id, content=body.content, key=body.key)
    return await services.facts.update(fact_id, content=body.content)


@router.delete("/memory/facts/{fact_id}", status_code=204, tags=["memory"])
async def delete_fact(fact_id: str, services: ServicesDep) -> Response:
    await services.facts.delete(fact_id)
    return Response(status_code=204)
