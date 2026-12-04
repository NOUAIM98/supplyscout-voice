"""Versioned AI-disclosure / recording-notice opening lines and their deterministic check.

The create-call request sends the template as ``assistantOverrides.firstMessage``. After
the call, ``ai_disclosure_delivered`` and ``recording_notice_delivered`` are computed
only from the FIRST assistant turn in ``artifact.messages``: it must contain every key
phrase of the lead's language after normalisation (case-folded, punctuation stripped,
combining marks removed, whitespace collapsed). Model-reported values are never used.

Changing any template or phrase means a new DISCLOSURE_VERSION.
"""
import re
import unicodedata
from dataclasses import dataclass

DISCLOSURE_VERSION = "v1"

# Vapi transcript roles for the assistant. The canonical fixture uses "assistant";
# "bot" is accepted as well (unverified against a real call; see docs/VAPI_ASSISTANT.md).
ASSISTANT_ROLES = frozenset({"assistant", "bot"})


@dataclass(frozen=True)
class DisclosureTemplate:
    first_message: str
    ai_phrases: tuple[str, ...]
    recording_phrases: tuple[str, ...]


TEMPLATES: dict[str, DisclosureTemplate] = {
    "en": DisclosureTemplate(
        first_message=(
            "Hello {first_name}, this is an AI assistant calling about your property "
            "enquiry {listing_ref}. This call is recorded. Is now a good time?"
        ),
        ai_phrases=("this is an ai assistant",),
        recording_phrases=("this call is recorded",),
    ),
    "fr": DisclosureTemplate(
        first_message=(
            "Bonjour {first_name}, ici un assistant IA qui vous appelle au sujet de votre "
            "demande pour le bien {listing_ref}. Cet appel est enregistré. "
            "Est-ce un bon moment ?"
        ),
        ai_phrases=("un assistant ia",),
        recording_phrases=("cet appel est enregistré",),
    ),
    # needs native review
    "ar": DisclosureTemplate(
        first_message=(
            "مرحبا {first_name}، معك مساعد ذكاء اصطناعي يتصل بخصوص استفسارك عن العقار "
            "{listing_ref}. هذه المكالمة مسجلة. هل الوقت مناسب الآن؟"
        ),
        ai_phrases=("مساعد ذكاء اصطناعي",),
        recording_phrases=("هذه المكالمة مسجلة",),
    ),
}

_SPACES = re.compile(r"\s+")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", text).casefold()
    kept = []
    for char in text:
        category = unicodedata.category(char)
        if category.startswith("P") or category.startswith("S"):
            kept.append(" ")
        elif category == "Mn":
            continue  # combining marks, e.g. Arabic harakat
        else:
            kept.append(char)
    return _SPACES.sub(" ", "".join(kept)).strip()


def _template(language: str | None) -> DisclosureTemplate:
    return TEMPLATES.get(language or "en", TEMPLATES["en"])


def first_message(language: str | None, *, first_name: str, listing_ref: str) -> str:
    return _template(language).first_message.format(
        first_name=first_name or "", listing_ref=listing_ref or ""
    )


def _contains(text: str, phrase: str) -> bool:
    return f" {normalize(phrase)} " in f" {text} "


def detect(messages: object, language: str | None) -> tuple[bool, bool]:
    """(ai_disclosure_delivered, recording_notice_delivered) from the first assistant turn."""
    if not isinstance(messages, (list, tuple)):
        return False, False
    first = next(
        (m for m in messages if isinstance(m, dict) and m.get("role") in ASSISTANT_ROLES),
        None,
    )
    text = first.get("message") if first else None
    if not isinstance(text, str) or not text.strip():
        return False, False
    normalized = normalize(text)
    template = _template(language)
    return (
        all(_contains(normalized, phrase) for phrase in template.ai_phrases),
        all(_contains(normalized, phrase) for phrase in template.recording_phrases),
    )
