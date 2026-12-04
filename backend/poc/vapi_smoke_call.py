"""Operator smoke test: place ONE real Vapi call to a number the operator owns (spec 3.9).

    python -m backend.poc.vapi_smoke_call +1XXXXXXXXXX --agency-id <id> [--country US]

Refuses (exit code 2, no database write, no HTTP request) unless ALL of these hold:

- CALL_PROVIDER_MODE=vapi, LIVE_CALLS_ENABLED=true, PORTFOLIO_DEMO_ONLY=false;
- the number is E.164 and listed in ALLOWED_CALL_RECIPIENTS;
- the operator types exactly ``CALL <last 4 digits>`` at the prompt.

Only then does it create a manual lead with ``consent_source="operator_smoke_test"`` and run
the normal workflow, so the call still passes every live-call guard in the dispatch node.
The number is never printed or logged; output is the lead id and workflow status only.
The tests never run this against Vapi: they cover the refusals only.
"""
from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from uuid import uuid4

from backend.app.config import Settings, settings as app_settings

E164 = re.compile(r"\+[1-9]\d{7,14}")
REFUSED = 2
CONSENT_SOURCE = "operator_smoke_test"


def refusal(configured: Settings, number: str) -> str | None:
    """Why the call must not be placed, or None. Pure: touches no database or network."""
    if configured.call_provider_mode != "vapi":
        return "CALL_PROVIDER_MODE must be vapi"
    if not configured.live_calls_enabled:
        return "LIVE_CALLS_ENABLED must be true"
    if configured.portfolio_demo_only:
        return "PORTFOLIO_DEMO_ONLY must be false"
    if not E164.fullmatch(number):
        return "number must be E.164, e.g. +1..."
    if number not in configured.allowed_call_recipients:
        return "number is not in ALLOWED_CALL_RECIPIENTS"
    return None


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Place one real Vapi smoke-test call.")
    parser.add_argument("number", help="E.164 number you own, listed in ALLOWED_CALL_RECIPIENTS")
    parser.add_argument("--agency-id", required=True)
    parser.add_argument("--country", default="US", help="ISO country code of the number")
    parser.add_argument("--language", default="en", choices=["en", "fr", "ar"])
    return parser.parse_args(argv)


def main(
    argv: list[str] | None = None,
    *,
    configured: Settings | None = None,
    input_fn: Callable[[str], str] = input,
    session_factory: Callable | None = None,
    provider_factory: Callable | None = None,
) -> int:
    args = parse_args(argv)
    configured = configured or app_settings
    reason = refusal(configured, args.number)
    if reason is not None:
        print(f"Refused: {reason}. No call placed.")
        return REFUSED
    expected = f"CALL {args.number[-4:]}"
    answer = input_fn(f"This places ONE real call. Type '{expected}' to continue: ")
    if answer != expected:
        print("Refused: confirmation did not match. No call placed.")
        return REFUSED

    # Imported only after every check, so a refusal never builds a provider or engine.
    from backend.app.agent.graph import LeadAgent
    from backend.app.agent.nodes import AgentDependencies
    from backend.app.db.models import Agency, Lead

    if session_factory is None:
        from backend.app.db.session import get_session_factory
        session_factory = get_session_factory()
    if provider_factory is None:
        from backend.app.providers.calls.factory import create_call_provider
        provider_factory = lambda: create_call_provider(configured)  # noqa: E731

    with session_factory() as session:
        if session.get(Agency, args.agency_id) is None:
            print("Refused: unknown agency id. No call placed.")
            return REFUSED
        lead = Lead(
            id=str(uuid4()), agency_id=args.agency_id, full_name="Operator Smoke Test",
            phone_e164=args.number, country_code=args.country.upper(),
            preferred_language=args.language, source="manual", source_ref="SMOKE-TEST",
            consent_given=True, consent_text_version="operator-smoke-v1",
            consent_captured_at=datetime.now(timezone.utc), consent_source=CONSENT_SOURCE,
            status="lead_received", knowledge_chunk_ids=[],
        )
        session.add(lead)
        session.flush()
        agent = LeadAgent(AgentDependencies(session, provider_factory()))
        state = agent.run(agent.initial_state(lead.id))
        session.commit()
    print(f"lead_id={lead.id} workflow_status={state['workflow_status']}")
    return 0 if state["workflow_status"] == "call_in_progress" else 1


if __name__ == "__main__":
    sys.exit(main())
