"""Opt-in browser endpoints for the isolated synthetic planning host."""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from uuid import UUID

import httpx
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse

from personal_travel.auth.contracts import VerifiedPrincipal
from personal_travel.clients.private_dispatch import DispatchPreviewExpired
from personal_travel.services.errors import DomainError
from personal_travel.services.private_trip_planning import PrivateTripPlanning, PrivateTripPlanState

PATH = "/v1/trips/{trip_id}/assistant/private-plan"
HEADERS = {"Cache-Control": "no-store"}


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=1000)


class ConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intent: UUID


def mount_private_trip_planning(
    app: FastAPI,
    *,
    synthetic_only: bool,
    sessions: Callable[[], Session],
    current_planning: Callable[[Session, VerifiedPrincipal, UUID], PrivateTripPlanning | None],
) -> None:
    """Mount behind the Travel verified session and CSRF middleware."""
    if synthetic_only is not True or app.middleware_stack is not None:
        raise ValueError("private trip planning requires an isolated synthetic host")

    def run(
        request: Request, trip_id: UUID, use: Callable[[PrivateTripPlanning], PrivateTripPlanState]
    ) -> PrivateTripPlanState:
        user = request.scope.get("principal")
        if type(user) is not VerifiedPrincipal or user.expires_at <= datetime.now(UTC).timestamp():
            raise HTTPException(404, "private_plan_unavailable", headers=HEADERS)
        try:
            with sessions() as session:
                planning = current_planning(session, user, trip_id)
                if planning is None:
                    raise HTTPException(404, "private_plan_unavailable", headers=HEADERS)
                return use(planning)
        except DispatchPreviewExpired:
            return PrivateTripPlanState(state="expired")
        except DomainError as error:
            code = error.status_code if error.status_code in {409, 410, 503} else 404
            raise HTTPException(code, "private_plan_unavailable", headers=HEADERS) from None
        except (httpx.HTTPError, ValueError):
            raise HTTPException(503, "private_plan_unavailable", headers=HEADERS) from None

    def availability(request: Request, trip_id: UUID) -> PrivateTripPlanState:
        return run(request, trip_id, lambda service: service.availability(trip_id))

    def status(request: Request, trip_id: UUID) -> PrivateTripPlanState:
        return run(request, trip_id, lambda service: service.status(trip_id))

    def preview(request: Request, trip_id: UUID, body: PreviewRequest) -> PrivateTripPlanState:
        return run(request, trip_id, lambda service: service.preview(trip_id, body.question))

    def confirm(request: Request, trip_id: UUID, body: ConfirmRequest) -> PrivateTripPlanState:
        return run(request, trip_id, lambda service: service.confirm(trip_id, body.intent))

    for suffix, method, handler in (
        ("/availability", "GET", availability),
        ("", "GET", status),
        ("/preview", "POST", preview),
        ("/confirm", "POST", confirm),
    ):
        app.add_api_route(
            PATH + suffix,
            handler,
            methods=[method],
            include_in_schema=False,
            response_model=PrivateTripPlanState,
            response_class=NoStoreJSONResponse,
        )


class NoStoreJSONResponse(JSONResponse):
    def init_headers(self, headers: Mapping[str, str] | None = None) -> None:
        super().init_headers({**(headers or {}), **HEADERS})
