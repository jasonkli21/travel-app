"""Explicit mount for the synthetic Travel answer-context service."""

import json
from collections.abc import Callable
from functools import partial
from hashlib import sha256
from threading import Lock
from time import time
from typing import Any

from anyio import CapacityLimiter, fail_after
from anyio.lowlevel import checkpoint_if_cancelled
from anyio.to_thread import run_sync
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import FastAPI, Request, Response
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.requests import ClientDisconnect

from personal_travel.auth.google_oidc import IdentityProviderUnavailable
from personal_travel.auth.private_plan import PrivatePlanServiceVerifier
from personal_travel.clients.task_wire import verify_delegated_user
from personal_travel.services.answer_context import (
    MAX_RESPONSE_BYTES,
    SOURCE_PATH,
    AnswerContextRequest,
    AnswerContextSource,
)
from personal_travel.services.errors import DomainError

HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate field")
    return result


def mount_answer_context_source(
    app: FastAPI,
    *,
    synthetic_only: bool,
    source: AnswerContextSource,
    sessions: Callable[[], Session],
    verify_service: PrivatePlanServiceVerifier,
    service_audience: str,
    service_account: str,
    delegation_issuer: str,
    delegation_key_id: str,
    delegation_key: Ed25519PublicKey,
) -> None:
    if (
        not synthetic_only
        or app.middleware_stack is not None
        or not all(
            (
                service_audience,
                service_account,
                delegation_issuer,
                delegation_key_id,
            )
        )
    ):
        raise ValueError("answer context requires an isolated synthetic host")
    limiter = CapacityLimiter(4)
    seen: dict[bytes, int] = {}
    lock = Lock()

    def execute(token: str, assertion: str, raw: bytearray) -> bytes:
        body = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        payload = AnswerContextRequest.model_validate(body)
        verify_service(token, audience=service_audience, expected_service_account=service_account)
        now = int(time())
        human = verify_delegated_user(
            assertion,
            body,
            public_key=delegation_key,
            issuer=delegation_issuer,
            audience=service_audience,
            key_id=delegation_key_id,
            now=now,
            allowed_user_issuers=frozenset({source.registration.issuer}),
        )
        proof = sha256(assertion.encode("ascii")).digest()
        with lock:
            for expired in [key for key, until in seen.items() if until <= now]:
                del seen[expired]
            if proof in seen or len(seen) >= 1024:
                raise ValueError("invalid delegation")
            seen[proof] = now + 90
        with sessions() as session:
            if session.get_bind().dialect.name != "postgresql":
                raise ValueError("native store required")
            session.execute(text("SET LOCAL statement_timeout = '600ms'"))
            session.execute(text("SET LOCAL lock_timeout = '400ms'"))
            result = source.read(session, payload, issuer=human.issuer, subject=human.subject)
        response = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(response) > MAX_RESPONSE_BYTES:
            raise ValueError("response too large")
        return response

    async def read(request: Request) -> Response:
        auth = request.headers.getlist("authorization")
        proof = request.headers.getlist("x-user-delegation")
        if (
            request.url.scheme != "https"
            or request.url.query
            or request.scope.get("raw_path") != SOURCE_PATH.encode()
            or request.headers.getlist("content-type") != ["application/json"]
            or len(auth) != 1
            or not auth[0].startswith("Bearer ")
            or not 7 < len(auth[0]) <= 8199
            or any(char.isspace() for char in auth[0][7:])
            or len(proof) != 1
            or not 1 <= len(proof[0]) <= 8192
            or any(
                name in request.headers
                for name in (
                    "cookie",
                    "origin",
                    "x-user-id-token",
                    "x-owner-id",
                    "forwarded",
                    "x-forwarded-for",
                )
            )
        ):
            return Response(status_code=404, headers=HEADERS)
        try:
            with fail_after(2):
                body = bytearray()
                async for chunk in request.stream():
                    if len(body) + len(chunk) > 2048:
                        return Response(status_code=404, headers=HEADERS)
                    body.extend(chunk)
                value = await run_sync(
                    partial(execute, auth[0][7:], proof[0], body), limiter=limiter
                )
                await checkpoint_if_cancelled()
        except (ValueError, RecursionError, DomainError, ClientDisconnect):
            return Response(status_code=404, headers=HEADERS)
        except (TimeoutError, IdentityProviderUnavailable, SQLAlchemyError):
            return Response(status_code=503, headers=HEADERS)
        return Response(value, media_type="application/json", headers=HEADERS)

    app.add_api_route(SOURCE_PATH, read, methods=["POST"], include_in_schema=False)
