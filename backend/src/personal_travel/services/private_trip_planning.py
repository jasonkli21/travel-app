"""Browser-safe state derived from the private plan journals."""

from collections.abc import Callable
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel

from personal_travel.clients.private_dispatch import DispatchBinding, canonical, verify_preview
from personal_travel.clients.private_plan import PlanPreview
from personal_travel.models.private_plan import PrivatePlanPrepared
from personal_travel.services.errors import not_found
from personal_travel.services.private_dispatch import (
    CreatedForDispatch,
    PreparedTravelDispatch,
    PrivateDispatchCaller,
)
from personal_travel.services.trips import TripService

AllocatePreview = Callable[[UUID, CreatedForDispatch, UUID, UUID], DispatchBinding]


def _disclosure_context(metadata: PlanPreview) -> tuple[str, ...]:
    selected: list[str] = []
    for item in metadata.selected_context:
        if item.category == "conversation_history":
            selected.append(f"Private conversation history: up to {item.turns} turns")
        elif item.category == "domain_current":
            labels = {"trip_revision": "trip revision", "trip_title": "trip title"}
            selected.extend(labels[field] for field in item.fields)
        elif item.category == "ai_memory":
            labels = {"content": "saved memory content"}
            selected.extend(labels[field] for field in item.fields)
    return tuple(selected)


class PrivateTripPlanState(BaseModel):
    state: Literal[
        "ready",
        "preview",
        "not_sent",
        "expired",
        "unknown",
        "claimed",
        "send_started",
        "completed",
        "quarantined",
    ]
    route: Literal["synthetic"] = "synthetic"
    intent: UUID | None = None
    expires_at: datetime | None = None
    input_tokens_estimated: int | None = None
    context: tuple[str, ...] = ()
    answer: str | None = None


class PrivateTripPlanning:
    def __init__(self, caller: PrivateDispatchCaller, allocate: AllocatePreview) -> None:
        if not caller.journal.retain_preview:
            raise ValueError("browser planning requires durable previews")
        self.caller = caller
        self.allocate = allocate

    def _preview_state(
        self, prepared: PreparedTravelDispatch, expiry: datetime
    ) -> PrivateTripPlanState:
        return PrivateTripPlanState(
            state="preview",
            intent=UUID(prepared.binding.original_key),
            expires_at=expiry,
            input_tokens_estimated=prepared.metadata.input_tokens_estimated,
            context=_disclosure_context(prepared.metadata),
        )

    def _load(
        self,
        trip_id: UUID,
        expected: UUID | None = None,
    ) -> tuple[PrivateTripPlanState, PreparedTravelDispatch | None]:
        journal = self.caller.journal
        legacy = journal.legacy
        with journal.session.begin():
            identity = journal._principal()
            plan = legacy._create_for_trip(identity=identity, trip_id=trip_id, lock=True)
            trip = TripService(journal.session, identity.owner_id).get(trip_id)
            if plan is None:
                if expected is not None:
                    raise not_found("private plan")
                return PrivateTripPlanState(state="ready"), None
            intent = legacy._intent(plan, lock=True)
            if intent is None:
                if expected is not None:
                    raise not_found("private plan")
                return PrivateTripPlanState(state="not_sent"), None
            if expected is not None and intent.original_key != expected:
                raise not_found("private plan")
            row = journal._row(plan)
            if row is not None and row.quarantined_at is not None:
                return PrivateTripPlanState(state="quarantined"), None
            if intent.source_revision != trip.revision:
                raise not_found("private plan")
            stored = journal.session.get(PrivatePlanPrepared, plan.id)
            if stored is None or stored.owner_id != identity.owner_id:
                state: Literal["unknown", "not_sent"] = "unknown" if row is not None else "not_sent"
                return PrivateTripPlanState(state=state), None
            prepared = PreparedTravelDispatch.load(stored.artifacts)
            phase: Literal["disclose", "preview"] = "disclose" if row is not None else "preview"
            authority = journal._authorize(prepared.binding, phase, trip_id=trip_id)
            journal._check_continuity(prepared.binding, row)
            if row is not None:
                if not journal._matches_row(row, prepared.binding):
                    return PrivateTripPlanState(state="unknown"), None
                return PrivateTripPlanState(state="unknown"), prepared
            expiry = authority.intent.preview_expires_at
            if expiry is None or expiry <= legacy.clock():
                return PrivateTripPlanState(state="expired"), None
            journal._verify_artifacts(
                prepared.binding,
                authority,
                prepared.create_receipt,
                prepared.preview_receipt,
            )
            claims, dispatch_expiry = verify_preview(
                prepared.envelope,
                prepared.binding,
                journal._registration().preview_role,
                legacy.clock().timestamp(),
            )
            if canonical(claims.model_dump()) != prepared.confirmation_body:
                raise not_found("private plan")
            return self._preview_state(
                prepared,
                min(expiry, datetime.fromtimestamp(dispatch_expiry, expiry.tzinfo)),
            ), prepared

    def availability(self, trip_id: UUID) -> PrivateTripPlanState:
        journal = self.caller.journal
        with journal.session.begin():
            identity = journal._principal()
            TripService(journal.session, identity.owner_id).get(trip_id)
        return PrivateTripPlanState(state="ready")

    def status(self, trip_id: UUID) -> PrivateTripPlanState:
        state, prepared = self._load(trip_id)
        if state.state != "unknown" or prepared is None:
            return state
        observation = self.caller.observe(trip_id=trip_id, binding=prepared.binding)
        return PrivateTripPlanState(state=observation.state, answer=observation.result)

    def preview(self, trip_id: UUID, content: str) -> PrivateTripPlanState:
        state, _ = self._load(trip_id)
        if state.state != "ready":
            raise not_found("private plan")
        create_key, original = uuid4(), uuid4()
        created = self.caller.create(
            trip_id=trip_id,
            create_key=create_key,
            title="Private trip planning",
        )
        expected = self.allocate(trip_id, created, create_key, original)
        prepared = self.caller.preview(
            trip_id=trip_id,
            created=created,
            original_key=original,
            content=content,
            expected=expected,
        )
        if prepared is None:
            return PrivateTripPlanState(state="not_sent")
        return self._load(trip_id, original)[0]

    def confirm(self, trip_id: UUID, intent: UUID) -> PrivateTripPlanState:
        state, prepared = self._load(trip_id, intent)
        if state.state != "preview" or prepared is None:
            return self.status(trip_id)
        observation = self.caller.confirm(
            trip_id=trip_id,
            prepared=prepared,
            human_confirmation=prepared.confirmation_body,
        )
        return PrivateTripPlanState(state=observation.state, answer=observation.result)
