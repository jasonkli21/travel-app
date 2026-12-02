# Phase 10 remediation follow-up — 2026-12-02

This follow-up records the source corrections made after the Luna High handoff.
It supplements, and does not replace, the synthetic integration verification.
No production or live account behavior is accepted by this work.

## Source changes

Travel `main` is at `fe37549e98552859a9b228fc1ed19200c20be1d4` (tree
`0641c36d7c7ceaec5ba202b81c733babcd5d2fd1`). The focused commits are:

- `a8f0a28`: bind confirmation to the question submitted in the successful
  preview response; status recovery and edited questions cannot authorize it.
- `c8e63d4`: show confirmation expiry as a safe manual-planning outcome.
- `fb1fe4a`: derive displayed source classes and fields from verified preview
  receipt metadata, with a focused backend regression test.
- `fe37549`: clear prior result state and recheck status after the browser tab
  returns to the foreground.

Lock and retained migration hashes at this pin:

| Artifact | SHA-256 |
| --- | --- |
| `backend/uv.lock` | `f2aa182b0c071c852f6a44621ddd4432c5b61127f6747cfacf4962d300399267` |
| `frontend/pnpm-lock.yaml` | `fe8295647f67cbff7d69ac93505afbce981c9f3f073b0993923b93141546878f` |
| migration `0024_answer_context_grants.py` | `9198a28d8a622415d5781f7a427f7281d5ac3c39c05cf38dbe5025f9b473a924` |
| migration `0025_private_plan_prepared.py` | `8cba594e09756a0b2659fb134f9555c6c36e094901ea8ec182a3eecaa686e75b` |

No schema migration or persisted identity changed in this follow-up.

## Checks run

- Frontend `pnpm lint`, `pnpm typecheck`, and `pnpm test`: pass; 17 tests.
- Backend `uv run --locked pytest tests/test_private_trip_planning.py -q`:
  pass; 1 test.
- Backend Ruff check and format check for the changed service and test: pass.
- `make docs-check`: pass; 247 local links across 77 files.
- Health regression `test_step_aggregate_representative_uses_preference_revision_and_correction`:
  pass.
- Health regression `test_device_day_aggregates_use_the_declared_preferred_installation`:
  skipped because `TEST_DATABASE_URL` is absent.
- Frontend production build: compilation succeeded, then Next.js failed while
  parsing `tsc --showConfig`. Direct `tsc --showConfig` and the project
  typecheck pass; the production build is not counted as passing.
- Docker-native checks could not start: Docker reports permission denied for
  `/var/run/docker.sock`. No PostgreSQL paired run, real two-tab browser race,
  receiver counters, or native consumer proof was produced.

## Still held

- The safe fresh-intent lifecycle is not implemented. Existing binding and
  journal identities cannot be reused or deleted to bypass the uniqueness and
  ambiguous-delivery protections. This requires a reviewed additive lifecycle
  design and database concurrency, migration, restore, and erasure tests.
- A live PAS capability preflight is not available through the current Travel
  contract. The displayed projection is receipt-derived, but capability
  currentness and route-disabled behavior remain unverified.
- Independent native authority/recovery matrices, private second-consumer
  proof, cross-store continuity, and source-seal/raw-receipt review remain
  unverified. Existing synthetic evidence does not satisfy them.
- Production remains **NO_GO**. No provider activation, live credentials,
  deployment, real user data, or production eligibility is authorized or
  claimed.

The paired review handoff's acceptance checklist therefore remains open. These
source fixes reduce the known UI consent risks; they do not self-certify the
integration.
