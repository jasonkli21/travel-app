from personal_travel.clients.private_plan import PlanPreview
from personal_travel.services.private_trip_planning import _disclosure_context


def test_disclosure_context_comes_from_verified_selected_projection() -> None:
    metadata = PlanPreview.model_validate(
        {
            "confirmation": "a" * 64,
            "destination": {
                "application": "travel",
                "provider": "fake",
                "model": "synthetic",
                "runtime": "synthetic",
                "recipient": "synthetic",
            },
            "purpose": "foreground_application_plan",
            "selected_context": [
                {"category": "conversation_history", "turns": 5},
                {"category": "domain_current", "fields": ["trip_title"]},
                {"category": "ai_memory", "fields": ["content"]},
            ],
            "input_tokens_estimated": 200,
            "expires_at": "2026-12-02T12:00:30+00:00",
        }
    )

    assert _disclosure_context(metadata) == (
        "Private conversation history: up to 5 turns",
        "trip title",
        "saved memory content",
    )
