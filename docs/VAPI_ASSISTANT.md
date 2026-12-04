# Vapi assistant setup (Phase 2)

The backend places the call and parses the result; the conversation itself is run by a
Vapi assistant configured in the Vapi dashboard. This document is the source of truth for
that assistant. `backend/app/providers/calls/vapi.py` parses exactly the schema below.

> **Verify before the pilot.** The request body, the `x-vapi-secret` header, the
> `end-of-call-report` shape and the `endedReason` values were written from Vapi's
> public API as understood at build time. Check them against Vapi's current docs and one
> test call to a number you own before allowlisting anyone else.

## Assistant settings

| Setting | Value |
|---|---|
| Server URL | `https://<your-backend>/api/v1/webhooks/vapi` |
| Server secret | same value as `VAPI_WEBHOOK_SECRET` (sent as `x-vapi-secret`) |
| Server messages | `end-of-call-report` (others are acknowledged and dropped) |
| Recording | on only if the lead's consent text covers it |
| Max duration | 5 minutes |
| Voicemail detection | on; hang up, do not leave a message |
| Analysis → structured data | the JSON schema below |
| Analysis → summary | on; 2 to 3 sentences, no phone numbers or emails |

## Variables the backend sends

`assistantOverrides.variableValues`: `lead_first_name`, `preferred_language` (`en`, `fr`,
`ar`), `listing_ref`, `listing_price_min`, `listing_price_max`, `listing_currency`,
`knowledge_context` (agency-approved listing and policy text, may be empty).
`metadata` carries only `lead_id` and `call_type`.

## System prompt

```text
You are an AI assistant calling on behalf of a real-estate agency about an enquiry the
person made for listing {{listing_ref}}. Speak {{preferred_language}} (en = English,
fr = French, ar = Arabic); switch if the person prefers another of these.

Your first sentence, before anything else, must say that you are an AI assistant calling
for the agency about their enquiry, and that the call is recorded. Example:
"Hello {{lead_first_name}}, this is an AI assistant calling for the agency about your
enquiry on {{listing_ref}}. This call is recorded. Is now a good time?"

If they ask not to be called again, or ask to be removed, say you will make sure they are
not called again, thank them and end the call. Ask nothing else.
If they say it is the wrong number, apologise and end the call.
If they are busy, ask nothing else and end the call politely.

Otherwise, in a natural conversation of at most 3 minutes, find out:
- their budget range and currency, and whether that budget is confirmed;
- the areas they want;
- property type and minimum bedrooms;
- when they want to buy (0-3 months, 3-6, 6-12, 12+);
- financing: cash, mortgage already pre-approved, or still needs a mortgage;
- whether they will live in it or invest;
- whether they decide alone or with someone else;
- whether they want a viewing, and if so when suits them.

Use only this context for facts about the property or the agency:
{{knowledge_context}}
If you do not know an answer, say an agent will follow up. Never invent prices,
availability, legal or financing advice. Never ask for card, bank or ID numbers.
Do not book a time yourself: say an agent will confirm the viewing.
```

## Structured-data schema

Every field is optional; anything the person did not clearly say must be omitted or set to
`"unknown"`, never guessed. Values outside these lists make the whole result invalid and
the lead is marked `call_failed` (`call_result_invalid`) rather than scored.

```json
{
  "type": "object",
  "properties": {
    "reached": {"type": "string", "enum": ["yes", "no", "unknown"]},
    "ai_disclosure_delivered": {"type": "boolean"},
    "recording_notice_delivered": {"type": "boolean"},
    "opt_out_requested": {"type": "boolean"},
    "wrong_number": {"type": "boolean"},
    "budget_min": {"type": "number"},
    "budget_max": {"type": "number"},
    "budget_currency": {"type": "string", "description": "ISO 4217, e.g. USD, EUR, MAD"},
    "budget_confirmed": {"type": "string", "enum": ["yes", "no", "unknown"]},
    "areas": {"type": "array", "items": {"type": "string"}},
    "property_type": {"type": "string",
      "enum": ["apartment", "villa", "house", "land", "commercial", "other", "unknown"]},
    "bedrooms_min": {"type": "integer", "minimum": 0, "maximum": 50},
    "timeline": {"type": "string",
      "enum": ["0_3_months", "3_6_months", "6_12_months", "12_plus_months", "unknown"]},
    "financing": {"type": "string",
      "enum": ["cash", "pre_approved", "needs_mortgage", "unknown"]},
    "purpose": {"type": "string", "enum": ["live", "invest", "unknown"]},
    "is_decision_maker": {"type": "string", "enum": ["yes", "no", "unknown"]},
    "viewing_requested": {"type": "string", "enum": ["yes", "no", "unknown"]},
    "preferred_slot_text": {"type": "string"},
    "call_language": {"type": "string", "enum": ["en", "fr", "ar"]}
  }
}
```

`ai_disclosure_delivered` must be true only if the first sentence said it was an AI. When a
reached lead's result says it was not delivered, the lead is flagged
`ai_disclosure_missing`, gets no viewing and needs human review.

## How `endedReason` is mapped

| `endedReason` | Outcome |
|---|---|
| `customer-did-not-answer`, `customer-busy`, `voicemail`, `twilio-reported-customer-misdialed`, `vonage-rejected` | `no_answer` → lead `unreached` |
| `customer-ended-call`, `assistant-ended-call`, `assistant-said-end-call-phrase`, `assistant-ended-call-after-message-spoken`, `assistant-ended-call-with-hangup-task`, `assistant-forwarded-call`, `silence-timed-out`, `exceeded-max-duration` | `completed`; structured data required |
| anything else, or missing | `failed` → lead `call_failed` |

A new Vapi reason therefore fails closed until it is added to the lists in `vapi.py`.
