"""Two-person review for attribute updates. Only exposed through authenticated REST."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal
from uuid import UUID, uuid4

import asyncpg
from fastapi import APIRouter, HTTPException
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field

from pogeo.auth import Principal, principal
from pogeo.catalog import CollectionDefinition
from pogeo.runtime import get_runtime
from pogeo.sql import SQLBuilder

router = APIRouter(prefix="/api/changes", tags=["Human review"])


class Change(BaseModel, extra="forbid", allow_inf_nan=False):
    collection_id: str
    feature_id: int = Field(ge=-(2**63), lt=2**63)
    changes: dict[str, str | int | float | bool | None] = Field(min_length=1, max_length=32)
    reason: str = Field(min_length=1, max_length=1000, pattern=r"\S")


class Decision(BaseModel, extra="forbid"):
    decision: Literal["approve", "reject"]
    digest: str = Field(pattern="^[0-9a-f]{64}$")
    reason: str = Field(min_length=1, max_length=1000, pattern=r"\S")


def authorize(scope: str) -> Principal:
    if not get_runtime().settings.writes_enabled:
        raise HTTPException(404, "Writes disabled")
    actor = principal.get()
    if not actor.subject or not actor.tenant or scope not in actor.scopes:
        raise HTTPException(403, "A tenant and appropriate write scope are required")
    if scope == "pogeo:approve" and not actor.human:
        raise HTTPException(403, "Human reviewer required")
    return actor


def target(change: Change) -> CollectionDefinition:
    try:
        c = get_runtime().catalog.get(change.collection_id)
    except KeyError as exc:
        raise HTTPException(404, "Unknown collection") from exc
    if not set(change.changes) <= set(c.writable_properties):
        raise HTTPException(403, "Property is not writable")
    return c


def digest(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, allow_nan=False).encode()).hexdigest()


@router.post("", status_code=201)
async def propose(change: Change) -> dict[str, Any]:
    actor = authorize("pogeo:propose")
    runtime = get_runtime()
    c = target(change)
    if len(change.model_dump_json()) > 16384:
        raise HTTPException(422, "Change too large")
    statement = SQLBuilder.snapshot(c, change.feature_id, list(change.changes))
    proposal_id = uuid4()
    if any(isinstance(v, str) and "\x00" in v for v in change.changes.values()):
        raise HTTPException(422, "Unsupported character")
    async with runtime.database.transaction(write=True) as conn:
        row = await conn.fetchrow(statement.sql, *statement.parameters)
        if row is None:
            raise HTTPException(404, "Feature not found")
        payload = {
            "change": change.model_dump(),
            "catalog": digest(c.model_dump()),
            "version": row[0],
            "before": jsonable_encoder(dict(list(row.items())[1:])),
        }
        await conn.execute(
            """
            INSERT INTO pogeo.proposals(id,issuer,tenant,author,payload)
            VALUES ($1,$2,$3,$4,$5::jsonb)
        """,
            proposal_id,
            runtime.settings.oidc_issuer,
            actor.tenant,
            actor.subject,
            json.dumps(payload),
        )
    return {"id": proposal_id, "status": "pending"}


async def review(conn: asyncpg.Connection, proposal_id: UUID, actor: Principal) -> dict[str, Any]:
    row = await conn.fetchrow(
        """
        SELECT p.author, p.submitted_at, p.payload, d.reviewer, d.decision, d.reason, d.decided_at
        FROM pogeo.proposals p LEFT JOIN pogeo.decisions d ON p.id=d.proposal_id
        WHERE p.id=$1 AND p.issuer=$2 AND p.tenant=$3
    """,
        proposal_id,
        get_runtime().settings.oidc_issuer,
        actor.tenant,
    )
    if row is None:
        raise HTTPException(404, "Proposal not found")
    doc = dict(row)
    doc["payload"] = json.loads(doc["payload"])
    doc["digest"] = digest([str(proposal_id), doc["author"], doc["payload"]])
    return doc


@router.get("/{proposal_id}")
async def inspect_change(proposal_id: UUID) -> dict[str, Any]:
    actor = authorize("pogeo:approve")
    async with get_runtime().database.transaction() as conn:
        return await review(conn, proposal_id, actor)


@router.post("/{proposal_id}/decision")
async def decide(proposal_id: UUID, decision: Decision) -> dict[str, Any]:
    actor = authorize("pogeo:approve")
    try:
        async with get_runtime().database.transaction(write=True) as conn:
            doc = await review(conn, proposal_id, actor)
            if actor.subject == doc["author"]:
                raise HTTPException(403, "A different reviewer must decide")
            if doc["decision"] or doc["digest"] != decision.digest:
                raise HTTPException(409, "Already decided or review digest mismatch")
            # The unique key serializes competing reviews. Any failure rolls back both records.
            await conn.execute(
                """
                INSERT INTO pogeo.decisions(proposal_id,reviewer,decision,reason,digest)
                VALUES ($1,$2,$3,$4,$5)
            """,
                proposal_id,
                actor.subject,
                decision.decision,
                decision.reason,
                decision.digest,
            )
            if decision.decision == "approve":
                payload = doc["payload"]
                change = Change.model_validate(payload["change"])
                c = target(change)
                if digest(c.model_dump()) != payload["catalog"]:
                    raise HTTPException(409, "Catalog changed")
                sql = SQLBuilder.update(c, change.feature_id, payload["version"], change.changes)
                updated = await conn.fetch(sql.sql, *sql.parameters)
                if len(updated) != 1:
                    raise HTTPException(409, "Feature missing, inaccessible or changed")
                if jsonable_encoder(dict(updated[0])) != change.changes:
                    raise HTTPException(409, "Stored values would differ from reviewed values")
                await conn.execute(
                    "UPDATE pogeo.cache_revision SET version=version+1 WHERE singleton"
                )
    except (asyncpg.IntegrityConstraintViolationError, ValueError) as exc:
        raise HTTPException(409, "Decision conflicts with current data") from exc
    except asyncpg.InsufficientPrivilegeError as exc:
        raise HTTPException(403, "Update denied") from exc
    return {"id": proposal_id, "decision": decision.decision}
