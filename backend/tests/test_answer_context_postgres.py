"""Native Travel authority plus an independently installed PAS read-only peer."""

import base64
import hmac
import json
import os
import secrets
import subprocess
import sys
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from personal_travel.api.routes.answer_context import mount_answer_context_source
from personal_travel.auth.contracts import VerifiedPrincipal
from personal_travel.models.answer_context import AnswerContextGrant
from personal_travel.models.auth import AuthIdentity
from personal_travel.models.trip import Trip
from personal_travel.services.answer_context import (
    SOURCE_PATH,
    AnswerContextRegistration,
    AnswerContextSource,
)
from personal_travel.services.errors import DomainError

ISSUER = "https://synthetic-issuer.invalid"


def seed(engine):
    with Session(engine) as session, session.begin():
        trips = []
        principals = {}
        now = int(datetime.now(UTC).timestamp())
        for index, title in enumerate(("Demo Harbor", "Demo Inland", "Demo Mountain")):
            subject = "a" if index < 2 else "b"
            owner = f"travel-{subject}"
            if subject not in principals:
                principals[subject] = VerifiedPrincipal(
                    ISSUER,
                    subject,
                    owner,
                    "fixture@invalid",
                    now,
                    now + 1200,
                )
                session.add(
                    AuthIdentity(
                        issuer=ISSUER,
                        subject=subject,
                        owner_id=owner,
                        email="fixture@invalid",
                    )
                )
            trip = Trip(
                title=title,
                owner_id=owner,
                start_date=date(2027, 1, 3),
                end_date=date(2027, 1, 5),
                destination="Excluded location",
            )
            session.add(trip)
            session.flush()
            trips.append(trip.id)
        return principals, trips


def test_grant_owner_cas_and_restart(database_engine, clean_database):
    owners, trips = seed(database_engine)
    installation = AnswerContextRegistration(
        ISSUER,
        "test-client",
        "https://claude.invalid/mcp",
        "claude-mcp",
        "installation",
        "connection",
        1,
    )
    source = AnswerContextSource(installation)
    expires_at = datetime.now(UTC) + timedelta(minutes=5)
    with Session(database_engine) as session:
        with pytest.raises(DomainError):
            source.issue(
                session,
                principal=owners["b"],
                trip_id=trips[0],
                include_dates=False,
                expires_at=expires_at,
            )
        grant_id = source.issue(
            session,
            principal=owners["a"],
            trip_id=trips[0],
            include_dates=False,
            expires_at=expires_at,
        )
        assert source.status(session, principal=owners["a"], grant_id=grant_id) == (
            1,
            expires_at,
            "active",
        )
        with pytest.raises(DomainError):
            source.status(session, principal=owners["b"], grant_id=grant_id)
        for owner, revision in (("b", 1), ("a", 2)):
            with pytest.raises(DomainError):
                source.revoke(session, principal=owners[owner], grant_id=grant_id, version=revision)
        source.revoke(session, principal=owners["a"], grant_id=grant_id, version=1)
        with pytest.raises(DomainError):
            source.revoke(session, principal=owners["a"], grant_id=grant_id, version=1)
        assert source.status(session, principal=owners["a"], grant_id=grant_id) == (
            2,
            expires_at,
            "revoked",
        )
        new_id = source.issue(
            session,
            principal=owners["a"],
            trip_id=trips[0],
            include_dates=False,
            expires_at=expires_at,
        )
        assert new_id != grant_id
        assert session.get(AnswerContextGrant, grant_id).revoked
        assert session.get(AnswerContextGrant, grant_id).version == 2
        trip = session.get(Trip, trips[0])
        assert trip is not None
        session.delete(trip)
        session.commit()
        assert session.get(AnswerContextGrant, new_id) is None
    assert (
        AnswerContextRegistration(
            ISSUER,
            "test-client",
            "https://claude.invalid/mcp",
            "claude-mcp",
            "installation",
            "connection",
            1,
        ).digest
        != installation.digest
    )


def access(key, *, subject, audience, client, kind="access_token"):
    def encode(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=")

    message = b".".join(
        (
            encode({"alg": "HS256", "typ": "JWT"}),
            encode(
                {
                    "iss": ISSUER,
                    "sub": subject,
                    "aud": audience,
                    "client": client,
                    "kind": kind,
                    "exp": int(datetime.now(UTC).timestamp()) + 600,
                }
            ),
        )
    )
    signature = base64.urlsafe_b64encode(hmac.digest(key, message, "sha256")).rstrip(b"=")
    return b".".join((message, signature)).decode()


@pytest.mark.parametrize("family", ["claude", "gemini"])
def test_native_pas_peer(database_engine, clean_database, tmp_path, family):
    peer_python = os.getenv("ANSWER_CONTEXT_PAS_PYTHON")
    peer_script = os.getenv("ANSWER_CONTEXT_PAS_PEER")
    if not peer_python or not peer_script:
        pytest.skip("set ANSWER_CONTEXT_PAS_PYTHON and ANSWER_CONTEXT_PAS_PEER")
    # The historical private witness supplies only generic loopback/TLS test helpers.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "verification" / "step4_travel"))
    try:
        from wire import cert_pair, make_server, threaded
    finally:
        sys.path.pop(0)
    owners, trips = seed(database_engine)
    resource = f"https://{family}.invalid/mcp"
    client = f"{family}-native-client"
    registration = AnswerContextRegistration(
        ISSUER,
        client,
        resource,
        f"{family}-mcp",
        "synthetic-travel-installation",
        "connection",
        1,
    )
    source = AnswerContextSource(registration)
    expiry = datetime.now(UTC) + timedelta(minutes=5)
    with Session(database_engine) as session:
        grants = {
            owner: str(
                source.issue(
                    session,
                    principal=owners[owner],
                    trip_id=trip,
                    include_dates=True,
                    expires_at=expiry,
                )
            )
            for owner, trip in (("a", trips[0]), ("b", trips[2]))
        }
    counts = Counter()
    race = False
    key = Ed25519PrivateKey.generate()
    access_key = secrets.token_bytes(32)
    service_token = secrets.token_urlsafe(32)
    service_audience = "synthetic-travel-answer-context"
    delegation_issuer = "synthetic-pas-answer-context"

    def verify(token, *, audience, expected_service_account):
        if (
            not hmac.compare_digest(token, service_token)
            or audience != service_audience
            or expected_service_account != "answer-context-service"
        ):
            raise ValueError("service denied")

    app = FastAPI()
    mount_answer_context_source(
        app,
        synthetic_only=True,
        source=source,
        sessions=lambda: Session(database_engine),
        verify_service=verify,
        service_audience=service_audience,
        service_account="answer-context-service",
        delegation_issuer=delegation_issuer,
        delegation_key_id="answer-context",
        delegation_key=key.public_key(),
    )
    cert, tls_key = cert_pair(tmp_path, "travel-source")

    def db_observer(_conn, _cursor, statement, *_):
        if "FROM trips" in statement:
            counts["trip_sql"] += 1

    event.listen(database_engine, "before_cursor_execute", db_observer)
    with TestClient(app, base_url="https://127.0.0.1") as travel_client:

        def route(method, path, headers, body):
            nonlocal race
            if path != SOURCE_PATH:
                return 404, {}, b""
            op = json.loads(body)["operation"]
            counts[op] += 1
            result = travel_client.request(method, path, headers=headers, content=body)
            counts[f"{op}:{result.status_code}"] += 1
            if race and op == "fetch" and result.status_code == 200:
                with Session(database_engine) as session:
                    source.revoke(
                        session,
                        principal=owners["a"],
                        grant_id=UUID(grants["a"]),
                        version=1,
                    )
                race = False
            return result.status_code, dict(result.headers), result.content

        with threaded(make_server(0, route, cert=cert, key=tls_key)) as port:
            config = {
                "family": family,
                "issuer": ISSUER,
                "resource": resource,
                "client": client,
                "key": key.private_bytes_raw().hex(),
                "access_key": access_key.hex(),
                "expiry": expiry.isoformat(),
                "grants": grants | {"crossed": grants["b"]},
                "connection": registration.connection,
                "registration": registration.digest,
                "endpoint": f"https://127.0.0.1:{port}{SOURCE_PATH}",
                "cert": cert,
                "service_token": service_token,
                "service_audience": service_audience,
                "delegation_issuer": delegation_issuer,
            }
            with subprocess.Popen(
                [peer_python, "-I", peer_script],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
                env={"PATH": os.environ["PATH"], "LITELLM_LOCAL_MODEL_COST_MAP": "True"},
            ) as peer:
                assert peer.stdin is not None and peer.stdout is not None

                def write(value):
                    peer.stdin.write(json.dumps(value) + "\n")
                    peer.stdin.flush()

                def read():
                    return json.loads(peer.stdout.readline())

                def call(name, arguments, subject="a", **token):
                    write(
                        {
                            "name": name,
                            "arguments": arguments,
                            "access": access(
                                access_key,
                                subject=subject,
                                **({"audience": resource, "client": client} | token),
                            ),
                        }
                    )
                    return read()

                try:
                    write(config)
                    provenance = read()
                    assert provenance["fence_sentinel"]
                    print("PAS reader origin:", provenance["origin"])
                    for token in (
                        {"client": "other-native-client"},
                        {"audience": "https://other.invalid/mcp"},
                        {"kind": "id_token"},
                    ):
                        assert call("search", {"query": "Demo"}, **token)["status"] == 401
                    assert not counts
                    assert call("search", {"query": "Demo"}, "unknown")["result"]["isError"]
                    assert not counts
                    assert call("search", {"query": "Demo"}, "crossed")["result"]["isError"]
                    assert counts["trip_sql"] == 0
                    write({"set_grant": ["a", grants["b"]]})
                    assert read() == {"binding_updated": True}
                    assert call("search", {"query": "Demo"}, "a")["result"]["isError"]
                    assert counts["trip_sql"] == 0
                    write({"set_grant": ["a", grants["a"]]})
                    assert read() == {"binding_updated": True}
                    search = call("search", {"query": "Demo"})
                    (hit,) = search["result"]["structuredContent"]["results"]
                    assert hit["title"] == "Demo Harbor"
                    found = call("fetch", {"id": hit["id"]})["result"]["structuredContent"]
                    assert "2027-01-03" in found["text"] and "Excluded" not in found["text"]
                    assert call("search", {"query": "Inland"})["result"]["structuredContent"] == {
                        "results": [],
                    }
                    assert (
                        call("search", {"query": "Mountain"}, "b")["result"]["structuredContent"][
                            "results"
                        ][0]["title"]
                        == "Demo Mountain"
                    )
                    before = counts.copy()
                    assert call("fetch", {"id": hit["id"]}, "b")["result"]["isError"]
                    assert counts == before
                    with Session(database_engine) as session, session.begin():
                        trip = session.get(Trip, trips[0])
                        assert trip is not None
                        trip.title = "Demo Harbor revised"
                        trip.revision += 1
                    assert call("fetch", {"id": hit["id"]})["result"]["isError"]
                    (revised,) = call("search", {"query": "Harbor"})["result"]["structuredContent"][
                        "results"
                    ]
                    write({"restart": True})
                    assert read() == {"restarted": True}
                    before = counts.copy()
                    assert call("fetch", {"id": revised["id"]})["result"]["isError"]
                    assert counts == before
                    (revised,) = call("search", {"query": "Harbor"})["result"]["structuredContent"][
                        "results"
                    ]
                    race = True
                    assert call("fetch", {"id": revised["id"]})["result"]["isError"]
                    assert counts["verify:404"] == 1 and counts["fetch:200"] == 2
                    assert call("search", {"query": "Harbor"})["result"]["isError"]
                    assert counts["search:200"] == 5 and counts["verify:200"] == 6
                    with Session(database_engine) as session:
                        replacement = source.issue(
                            session,
                            principal=owners["a"],
                            trip_id=trips[0],
                            include_dates=True,
                            expires_at=expiry,
                        )
                    write({"set_grant": ["a", str(replacement)]})
                    assert read() == {"binding_updated": True}
                    before = counts.copy()
                    assert call("fetch", {"id": revised["id"]})["result"]["isError"]
                    assert counts == before
                    assert call("search", {"query": "Harbor"})["result"]["structuredContent"][
                        "results"
                    ]
                    print("Native source counters:", dict(sorted(counts.items())))
                    write({"stop": True})
                    assert peer.wait(timeout=10) == 0
                finally:
                    if peer.poll() is None:
                        peer.kill()
    event.remove(database_engine, "before_cursor_execute", db_observer)
    with Session(database_engine) as session:
        assert len(session.scalars(select(Trip.id)).all()) == 3
