# Current implementation state — Travel

Updated 2026-12-02. This is the living delivery boundary. Code, contracts,
migrations and tests take precedence over plans. The stabilization patch is based
on `09584976d46c67c97a19c72d173b2ee88dbcb31c`; final commit/source identity and exact checks are recorded in the
[verification record](stabilization-2026-10-14.md). Independent final review and
external acceptance remain open.

## Synthetic PAS integration

The isolated Travel source uses a separate trip grant and authenticated answer-context route.
The private planning panel previews the selected trip's synthetic context, requires confirmation
and recovers verified results by the original intent. Migrations `0024` and `0025` retain the
grant and server-held preview evidence and participate in owner erasure. Both integrations
are explicitly enabled for the demo. Release and real account acceptance remain open.
[Integration verification](reviews/2026-12-02-synthetic-pas-integration.md)
[Phase 10 remediation follow-up](reviews/2026-12-02-phase-10-remediation.md)

The browser displays the question submitted by the successful preview request
and suppresses confirmation when that exact question is unavailable after
status recovery or has been edited. Verified preview metadata now drives the
displayed source classes and fields. Confirmation expiry is presented as a
safe manual-planning outcome. These changes have frontend lint, typecheck, and
unit-test coverage, plus a backend test proving disclosure derives from
verified projection metadata. A real two-tab browser and native paired
acceptance run is still required. A distinct new-intent lifecycle and live PAS
capability check remain held pending an additive journal/dispatch design and
independent policy verification. Do not advertise repeat planning as available
or treat this synthetic integration as production-ready.

## Implemented locally

Travel owns trips, itinerary, reservations, places, private attachments, imports,
review, exports, revisions and UI. The existing source-comparison/proposal gates
remain bounded. Hosted private imports remain closed until shared private object
storage and deployed identity are accepted; LocalSourceStore is not a cloud store.

The default-off Shopping note path sends only consented destination/dates from
the canonical trip, through shared source command/confirmation/status transport.
Trip titles and richer private itinerary data are excluded. Migrations0018/0019
retain actual authentication time and immutable owner-scoped commands.

Migration0020 adds an independently retained erasure fence. Canonical writes
serialize with owner freeze. Bounded cleanup removes owned SQL and private bytes;
upstream extraction deletion stays pending until observed. Current ledger replay
is required before isolated encrypted restore promotion. Historical completion
flags cannot certify restored rows, and retained markers block downgrade.
This operator foundation is not a hosted account-erasure product workflow.

Recovery's schema check now derives the current head. The encrypted smoke at0020
verifies SQL/byte hashes, pending-upload recovery, export, owner isolation and a
deletion requested after backup. Baseline web/native checks pass locally; native
browser, cloud recovery/retention and approved RPO/RTO remain open.

The task panel now selects an active Shopping project through the read-only
Personal AI target-choice route and persists a distinct create, submit,
confirm, and effect-uncertain phase. Recovery retries the original create or
submission with the same command ID, and apply uncertainty reconciles the
original execution. Recoverable state is scoped to the authenticated owner and
cleared on owner change. Browser rendering and native session behavior still
need independent acceptance.

The offline private PAS preview candidate verifies signed PAS create and preview
receipts against the Travel-owned binding and original request. Migration 0022
quarantines bindings without receipt provenance. Recovery can inspect metadata
only by the original key after rechecking the current anchor and trip authority.
The original preview profile still requires independent paired verification.
[Proposed reverse-hop contract](decisions/0017-private-plan-preview-source.md)

An isolated Travel `pas-dispatch/1` candidate extends the private path with an
explicit confirmation, immutable original-key submission journal in migration
0023, and validated terminal recovery. It requires explicit synthetic
registration and awaits independent review and paired PAS verification.
[Travel Step 2 evidence](reviews/2026-11-23-private-dispatch-travel-step2.md)

## Verification and release boundary

Read [the local stabilization evidence](stabilization-2026-10-14.md) and
[suite verification](https://github.com/jasonkli21/personal-ai-agent/blob/main/stabilization/VERIFICATION.md).
The all-five synthetic PostgreSQL/loopback HTTPS paths do not prove real IAM,
provider, cloud, browser or native-device behavior. Feature gates remain off by
default. No cloud deployment or live-provider operation was run. The user
authorized local commits followed by pushes to each remote `main`. Hosted CI is
separate evidence.

## Minimum context

Read [the router](README.md), the owning module/contract and focused tests.
[Suite contracts](https://github.com/jasonkli21/personal-ai-agent/blob/main/stabilization/CROSS-REPO-CONTRACTS.md),
[operations](https://github.com/jasonkli21/personal-ai-agent/blob/main/stabilization/OPERATIONS.md) and the
[fresh re-review handoff](https://github.com/jasonkli21/personal-ai-agent/blob/main/stabilization/FRESH-REVIEW-HANDOFF.md) explain
cross-app assumptions and remaining acceptance. The
[previous status](history/stabilization/current-state-before-2026-10-14.md)
preserves detailed predecessor phase evidence and unresolved gates. This status
does not authorize implementation of the future roadmap.
