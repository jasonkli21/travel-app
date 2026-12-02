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
from shutil import which
from threading import Event
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import Session

from personal_travel.api.routes.answer_context import mount_answer_context_source
from personal_travel.auth.contracts import VerifiedPrincipal
from personal_travel.models.answer_context import AnswerContextGrant
from personal_travel.models.auth import AuthIdentity
from personal_travel.models.trip import Trip
from personal_travel.services.answer_context import (
    SOURCE_PATH,
    AnswerContextRegistration,
    AnswerContextRequest,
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


def access(key, *, subject, audience, client, kind="access_token", issuer=ISSUER):
    def encode(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=")

    message = b".".join(
        (
            encode({"alg": "HS256", "typ": "JWT"}),
            encode(
                {
                    "iss": issuer,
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


@pytest.mark.parametrize("family", ["chatgpt", "claude", "gemini"])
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
    pause_search = False
    release_search = Event()
    returned_search = Event()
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
            if pause_search and op == "search":
                release_search.wait(timeout=4)
                returned_search.set()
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
                    swaps = [
                        {"kind": "id_token"},
                        {"issuer": "https://foreign-issuer.invalid"},
                    ]
                    for foreign in {"chatgpt", "claude", "gemini"} - {family}:
                        swaps.extend(
                            (
                                {"client": f"{foreign}-native-client"},
                                {"audience": f"https://{foreign}.invalid/mcp"},
                            )
                        )
                    for token in swaps:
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
                    before = counts.copy()
                    assert call("search", {"query": "界" * 86})["result"] is None
                    assert counts == before
                    pause_search = True
                    try:
                        assert call("search", {"query": "Harbor"})["result"]["isError"]
                    finally:
                        release_search.set()
                    assert returned_search.wait(timeout=2)
                    assert counts["search:200"] == before["search:200"] + 1
                    assert counts["verify"] == before["verify"]
                    print("Native source counters:", dict(sorted(counts.items())))
                    write({"stop": True})
                    assert peer.wait(timeout=10) == 0
                finally:
                    if peer.poll() is None:
                        peer.kill()
    event.remove(database_engine, "before_cursor_execute", db_observer)
    with Session(database_engine) as session:
        assert len(session.scalars(select(Trip.id)).all()) == 3


def test_named_grant_restore_requires_new_consent(database_engine, clean_database, tmp_path):
    original = database_engine.url
    pg_dump, pg_restore = which("pg_dump"), which("pg_restore")
    if (
        original.host != "127.0.0.1"
        or not original.database.startswith("test_")
        or not pg_dump
        or not pg_restore
    ):
        pytest.skip("named restore requires a dedicated loopback test database and matching tools")

    owners, trips = seed(database_engine)
    expiry = datetime.now(UTC) + timedelta(minutes=4)
    args = (ISSUER, "client", "https://claude.invalid/mcp", "claude-mcp", "source", "conn", 1)
    source = AnswerContextSource(AnswerContextRegistration(*args))
    with Session(database_engine) as session:
        grant = source.issue(
            session,
            principal=owners["a"],
            trip_id=trips[0],
            include_dates=False,
            expires_at=expiry,
        )
        schema = session.scalar(text("SELECT current_schema()"))
    native = original.set(drivername="postgresql")
    archive = str(tmp_path / "answer-context.dump")
    env = os.environ | {"PGPASSWORD": original.password or ""}
    subprocess.run(
        [pg_dump, "-w", "-Fc", "-n", schema, "-f", archive, "--dbname", native.render_as_string()],
        check=True,
        timeout=20,
        env=env,
    )
    with Session(database_engine) as session:
        source.revoke(session, principal=owners["a"], grant_id=grant, version=1)
        assert source.status(session, principal=owners["a"], grant_id=grant)[2] == "revoked"

    name = f"test_travel_grant_restore_{uuid4().hex}"
    admin = create_engine(original, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.exec_driver_sql(f'CREATE DATABASE "{name}"')
    restored = create_engine(
        original.set(database=name),
        connect_args={"options": f"-csearch_path={schema}"},
    )
    try:
        subprocess.run(
            [
                pg_restore,
                "-w",
                "--exit-on-error",
                "--dbname",
                native.set(database=name).render_as_string(),
                archive,
            ],
            check=True,
            timeout=20,
            env=env,
        )
        restarted = AnswerContextSource(AnswerContextRegistration(*args))
        with Session(restored) as session:
            assert session.get(AnswerContextGrant, grant).revoked is False
            session.rollback()
            body = {
                "protocol": "travel-answer-context/1",
                "path": SOURCE_PATH,
                "method": "POST",
                "purpose": "answer-context",
                "registration": restarted.registration.digest,
                "grant_id": grant,
                "version": 1,
                "operation": "search",
                "query": "Harbor",
                **restarted.registration.binding,
            }
            with session.begin(), pytest.raises(DomainError):
                restarted.read(
                    session,
                    AnswerContextRequest.model_validate(body),
                    issuer=ISSUER,
                    subject="a",
                )
            replacement = restarted.issue(
                session,
                principal=owners["a"],
                trip_id=trips[0],
                include_dates=False,
                expires_at=expiry,
            )
            with session.begin():
                request = AnswerContextRequest.model_validate(body | {"grant_id": replacement})
                assert (
                    restarted.read(session, request, issuer=ISSUER, subject="a")["matched"] is True
                )
    finally:
        restored.dispose()
        with admin.connect() as connection:
            connection.exec_driver_sql(f'DROP DATABASE "{name}"')
        admin.dispose()
