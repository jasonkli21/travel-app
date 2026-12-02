"""Current owner, bounded trip projection and separate grant checks."""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, load_only

from personal_travel.api.routes.personal_ai_context import _context_records
from personal_travel.api.schemas.personal_ai_context import (
    ContextEntityReference,
    ContextReadRequest,
)
from personal_travel.auth.contracts import VerifiedPrincipal
from personal_travel.clients.task_wire import canonical_bytes
from personal_travel.models.answer_context import AnswerContextGrant
from personal_travel.models.auth import AuthIdentity
from personal_travel.models.owner_erasure import OwnerErasureLedger
from personal_travel.models.trip import Trip
from personal_travel.services.errors import not_found

SOURCE_PATH = "/internal/answer-context/v1"
MAX_RESPONSE_BYTES = 2048
MAX_LIFETIME = timedelta(minutes=30)


@dataclass(frozen=True, slots=True)
class AnswerContextRegistration:
    issuer: str
    client: str
    resource: str
    recipient: Literal["chatgpt-mcp", "claude-mcp", "gemini-mcp"]
    installation: str
    connection: str
    generation: int
    # Never recover this value from the Travel database or its backups.
    serving_epoch: UUID = field(default_factory=uuid4, init=False)

    @property
    def binding(self) -> dict[str, str | int]:
        return {
            "client": self.client,
            "resource": self.resource,
            "recipient": self.recipient,
            "installation": self.installation,
            "connection": self.connection,
            "generation": self.generation,
        }

    @property
    def digest(self) -> str:
        return sha256(
            canonical_bytes(
                {
                    "issuer": self.issuer,
                    **self.binding,
                    "epoch": str(self.serving_epoch),
                }
            )
        ).hexdigest()


class AnswerContextRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    protocol: Literal["travel-answer-context/1"]
    path: Literal["/internal/answer-context/v1"]
    method: Literal["POST"]
    purpose: Literal["answer-context"]
    registration: str = Field(pattern="^[0-9a-f]{64}$")
    client: str = Field(min_length=1, max_length=200)
    resource: str = Field(min_length=1, max_length=400)
    recipient: Literal["chatgpt-mcp", "claude-mcp", "gemini-mcp"]
    installation: str = Field(min_length=1, max_length=128)
    connection: str = Field(min_length=1, max_length=128)
    generation: int = Field(strict=True, ge=1)
    grant_id: UUID
    version: int = Field(strict=True, ge=1)
    operation: Literal["search", "fetch", "verify"]
    query: str | None = Field(default=None, max_length=256)
    record_ref: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    revision: int | None = Field(default=None, strict=True, ge=0)

    @model_validator(mode="after")
    def exact_selection(self) -> "AnswerContextRequest":
        if self.operation == "search":
            if (
                self.query is None
                or not self.query.strip()
                or len(self.query.encode("utf-8")) > 256
                or self.record_ref is not None
                or self.revision is not None
            ):
                raise ValueError("invalid search")
        elif self.query is not None or self.record_ref is None or self.revision is None:
            raise ValueError("invalid selection")
        return self


class AnswerContextSource:
    def __init__(self, registration: AnswerContextRegistration) -> None:
        self.registration = registration

    @staticmethod
    def _identity(session: Session, issuer: str, subject: str) -> AuthIdentity:
        identity = session.scalar(
            select(AuthIdentity)
            .where(
                AuthIdentity.issuer == issuer,
                AuthIdentity.subject == subject,
                AuthIdentity.status == "active",
            )
            .with_for_update(read=True)
        )
        if identity is None or session.get(OwnerErasureLedger, identity.owner_id) is not None:
            raise not_found("answer context")
        return identity

    def _owner(self, session: Session, principal: VerifiedPrincipal, now: datetime) -> str:
        if principal.issuer != self.registration.issuer or principal.expires_at <= now.timestamp():
            raise not_found("answer context")
        identity = self._identity(session, principal.issuer, principal.subject)
        if principal.owner_id != identity.owner_id:
            raise not_found("answer context")
        return identity.owner_id

    def issue(
        self,
        session: Session,
        *,
        principal: VerifiedPrincipal,
        trip_id: UUID,
        include_dates: bool,
        expires_at: datetime,
    ) -> UUID:
        now = datetime.now(UTC)
        if expires_at.tzinfo is None or not now < expires_at <= now + MAX_LIFETIME:
            raise ValueError("invalid grant expiry")
        with session.begin():
            owner = self._owner(session, principal, now)
            if self._revision(session, owner, trip_id) is None:
                raise not_found("answer context")
            grant = AnswerContextGrant(
                trip_id=trip_id,
                owner_id=owner,
                registration=self.registration.digest,
                include_dates=include_dates,
                expires_at=expires_at,
            )
            session.add(grant)
            session.flush()
            return grant.id

    def status(
        self,
        session: Session,
        *,
        principal: VerifiedPrincipal,
        grant_id: UUID,
    ) -> tuple[int, datetime, Literal["active", "revoked", "expired"]]:
        """Return only current owner-visible grant metadata."""
        now = datetime.now(UTC)
        with session.begin():
            owner = self._owner(session, principal, now)
            grant = session.scalar(
                select(AnswerContextGrant).where(
                    AnswerContextGrant.id == grant_id,
                    AnswerContextGrant.owner_id == owner,
                    AnswerContextGrant.registration == self.registration.digest,
                )
            )
            if grant is None:
                raise not_found("answer context")
            state: Literal["active", "revoked", "expired"] = (
                "revoked" if grant.revoked else "expired" if grant.expires_at <= now else "active"
            )
            return grant.version, grant.expires_at, state

    def revoke(
        self,
        session: Session,
        *,
        principal: VerifiedPrincipal,
        grant_id: UUID,
        version: int,
    ) -> None:
        with session.begin():
            owner = self._owner(session, principal, datetime.now(UTC))
            grant = session.scalar(
                select(AnswerContextGrant)
                .where(
                    AnswerContextGrant.id == grant_id,
                    AnswerContextGrant.owner_id == owner,
                    AnswerContextGrant.registration == self.registration.digest,
                    AnswerContextGrant.version == version,
                    AnswerContextGrant.revoked.is_(False),
                )
                .with_for_update()
            )
            if grant is None:
                raise not_found("answer context")
            grant.version += 1
            grant.revoked = True

    @staticmethod
    def _revision(session: Session, owner: str, trip_id: UUID) -> int | None:
        return session.scalar(
            select(Trip.revision)
            .where(Trip.id == trip_id, Trip.owner_id == owner)
            .with_for_update(read=True)
        )

    def read(
        self,
        session: Session,
        request: AnswerContextRequest,
        *,
        issuer: str,
        subject: str,
    ) -> dict[str, object]:
        if (
            issuer != self.registration.issuer
            or request.registration != self.registration.digest
            or any(
                getattr(request, field) != value
                for field, value in self.registration.binding.items()
            )
        ):
            raise not_found("answer context")
        owner = self._identity(session, issuer, subject).owner_id
        grant = session.scalar(
            select(AnswerContextGrant)
            .where(
                AnswerContextGrant.id == request.grant_id,
                AnswerContextGrant.owner_id == owner,
                AnswerContextGrant.registration == request.registration,
                AnswerContextGrant.version == request.version,
                AnswerContextGrant.revoked.is_(False),
                AnswerContextGrant.expires_at > datetime.now(UTC),
            )
            .with_for_update(read=True)
        )
        if grant is None:
            raise not_found("answer context")
        record_ref = sha256(f"{grant.id}/{grant.trip_id}".encode()).hexdigest()
        if request.operation != "search" and record_ref != request.record_ref:
            raise not_found("answer context")
        revision = self._revision(session, owner, grant.trip_id)
        if revision is None or (request.revision is not None and revision != request.revision):
            raise not_found("answer context")
        metadata = {"record_ref": record_ref, "revision": revision}
        if request.operation == "verify":
            return metadata
        fields = (
            ("trip_title", "start_date", "end_date")
            if grant.include_dates and request.operation == "fetch"
            else ("trip_title",)
        )
        columns = (Trip.start_date, Trip.end_date) if "start_date" in fields else ()
        trip = session.scalar(
            select(Trip)
            .where(Trip.id == grant.trip_id, Trip.owner_id == owner)
            .options(
                load_only(
                    Trip.id, Trip.title, Trip.revision, Trip.updated_at, *columns, raiseload=True
                )
            )
        )
        if trip is None:
            raise not_found("answer context")
        (projected,) = _context_records(
            trip,
            ContextReadRequest(
                operation="current",
                entity_refs=(
                    ContextEntityReference(
                        application_id="travel",
                        entity_type="trip",
                        entity_id=str(trip.id),
                    ),
                ),
                fields=fields,
                max_results=1,
                max_bytes=MAX_RESPONSE_BYTES,
            ),
        )
        title = str(projected.payload["trip_title"])
        if request.query is not None and request.query.casefold() not in title.casefold():
            return {"revision": revision, "record_ref": record_ref, "matched": False}
        return {
            **metadata,
            "matched": True,
            "expires_at": grant.expires_at.isoformat(),
            "observed_at": projected.observed_at,
            "payload": projected.payload,
        }
