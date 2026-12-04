# Vapi assistant setup (Phase 2 + 2.1)

The backend places the call, verifies the webhook and parses the result; the conversation
itself runs on a Vapi assistant configured in the Vapi dashboard. This document is the
source of truth for that configuration.

Facts used here were taken from docs.vapi.ai on 2026-11-27 (webhook HMAC credential,
end-of-call report fields, delivery behaviour, create-call request). Items marked
**unverified** have not been checked against a real call yet.

## Dashboard checklist

| Item | Value |
|---|---|
| Phone number | its id → `VAPI_PHONE_NUMBER_ID` |
| Assistant | its id → `VAPI_ASSISTANT_ID` |
| Private API key | → `VAPI_API_KEY` |
| Structured output | created from `docs/vapi/structured_output_schema.json`, name `lead_qualification`; attach to the assistant; its id → `VAPI_STRUCTURED_OUTPUT_ID` |
| Server URL | `https://<your-backend>/api/v1/webhooks/vapi` |
| Server credential | HMAC custom credential: algorithm `sha256`, encoding hex, signature header `x-signature`, timestamp header `x-timestamp`; its secret → `VAPI_WEBHOOK_HMAC_SECRET` |
| Server messages | `end-of-call-report`, optionally `status-update` (stored for dedup only; others are acknowledged and dropped) |
| `server.backoffPlan` | `maxRetries` ≥ 3; keep the total retry delay below `VAPI_WEBHOOK_MAX_SKEW_SECONDS` (default 900 s), since retries reuse the original timestamp |
| First message | leave empty: the backend sends `assistantOverrides.firstMessage` per call |
| Recording | on only if the lead's consent text covers it |
| Max duration | 5 minutes |
| Voicemail detection | on; hang up, do not leave a message |

## What the backend sends (`POST /call`)

`assistantId`, `phoneNumberId`, `customer.number`, and `assistantOverrides`:

- `firstMessage`: the versioned disclosure template for the lead's language
  (`backend/app/providers/calls/disclosure.py`, `DISCLOSURE_VERSION = "v2"`).
- `variableValues`: `lead_first_name`, `agency_name`, `preferred_language` (`en`, `fr`, `ar`),
  `listing_ref`, `listing_price_min`, `listing_price_max`, `listing_currency`,
  `knowledge_context` (agency-approved text, may be empty).

No request-level `metadata` is sent: it is not a verified field and nothing depends on it.

## Disclosure (deterministic)

The opening lines are fixed templates, sent as `firstMessage`:

| Lang | Template (v2) | Key phrases checked |
|---|---|---|
| en | Hello {first_name}, this is an AI assistant calling on behalf of {agency_name} about your property enquiry {listing_ref}. This call is recorded, and you can ask us to stop calling you at any time. Is now a good time? | "this is an ai assistant", "this call is recorded" |
| fr | Bonjour {first_name}, ici un assistant IA qui vous appelle de la part de {agency_name} au sujet de votre demande pour le bien {listing_ref}. Cet appel est enregistré, et vous pouvez nous demander à tout moment de ne plus vous appeler. Est-ce un bon moment ? | "un assistant ia", "cet appel est enregistré" |
| ar | (needs native review) مرحبا {first_name}، معك مساعد ذكاء اصطناعي يتصل نيابة عن {agency_name} بخصوص استفسارك عن العقار {listing_ref}. هذه المكالمة مسجلة، ويمكنك أن تطلب منا التوقف عن الاتصال بك في أي وقت. هل الوقت مناسب الآن؟ | "مساعد ذكاء اصطناعي", "هذه المكالمة مسجلة" |

v2 adds the agency name and the opt-out sentence (spec 3.3). v1 was never used on a real
call; `call_artifacts.disclosure_version` records which version each call used.

After the call, `ai_disclosure_delivered` and `recording_notice_delivered` are computed only
from the first assistant turn in `artifact.messages` (case-folded, punctuation and
combining marks removed, whitespace collapsed). The structured output does not contain
these fields, and any value a model reports is ignored. A reached lead without the
disclosure is flagged `ai_disclosure_missing`, gets no viewing and needs human review.
Roles `assistant` and `bot` both count as the assistant (**unverified** which one real
transcripts use).

## System prompt

```text
You are an AI assistant calling on behalf of {{agency_name}}, a real-estate agency, about an enquiry the
person made for listing {{listing_ref}}. Speak {{preferred_language}} (en = English,
fr = French, ar = Arabic); switch if the person prefers another of these.

Your opening line has already been said (it states you are an AI assistant acting for
{{agency_name}}, that the call is recorded, and that they can ask not to be called again).
Never contradict it.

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

## Structured output

Schema: [`docs/vapi/structured_output_schema.json`](vapi/structured_output_schema.json),
generated from `QualificationExtraction` in `backend/app/providers/calls/vapi_schema.py`
(`python -m backend.app.providers.calls.vapi_schema`); a test fails if the file drifts.

The backend reads only `message.artifact.structuredOutputs[VAPI_STRUCTURED_OUTPUT_ID].result`
(the legacy `analysis` block is ignored):

- id missing, or `result: null` on a connected call → no result, lead `needs_review`, audit
  `structured_output_missing`;
- a field outside the schema (unknown enum, wrong type, out of range) → that field alone
  becomes its unknown default (`"unknown"`, `null`, `[]`); every other field is kept and
  scored; audit `structured_output_field_coerced` with the field names only, never values;
- `opt_out_requested` or `wrong_number` unreadable → no result, lead `needs_review` (a
  `false` default could call someone who asked to stop);
- `result` not a JSON object → lead `call_failed`, audit `call_result_invalid`;
- fields the person did not clearly answer should be omitted or `"unknown"`.

## `endedReason` mapping

| `endedReason` | Outcome |
|---|---|
| `customer-did-not-answer`, `customer-busy`, `voicemail`, `twilio-reported-customer-misdialed`, `vonage-rejected` | `no_answer` → lead `unreached` |
| `customer-ended-call`, `assistant-ended-call`, `assistant-said-end-call-phrase`, `assistant-ended-call-after-message-spoken`, `assistant-ended-call-with-hangup-task`, `assistant-forwarded-call`, `silence-timed-out`, `exceeded-max-duration` | connected; structured output required |
| anything else, or missing | `failed` → lead `call_failed` |

A new Vapi reason fails closed until it is added to the lists in `vapi.py`. The exact
reason strings are **unverified** against real calls.

## Delivery and reconciliation

Vapi sends no event id, may deliver duplicates, does not order the report against
`status-update`, and by default delivers once. The backend dedups on
`f"{call.id}:end-of-call-report"` (and `f"{call.id}:status-update:{status}"`). The same key
with a different body hash is answered 200 `conflict`, audited as
`webhook_payload_conflict`, and never applied. Bodies over 1 MB get 413. A `status-update`
never changes the attempt or the lead, so the result is the same in either arrival order. If a report never arrives,
`POST /api/v1/leads/{id}/sync-call` (after 15 minutes) reads `GET /call/{id}` and processes
an ended call through the same code path. Whether `GET /call/{id}` returns
`artifact.structuredOutputs` in the same shape is **unverified**.
