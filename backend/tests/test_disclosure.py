"""G3: disclosure is decided from the first assistant turn only, per language template."""
import pytest

from backend.app.providers.calls import disclosure
from backend.app.providers.calls.disclosure import DISCLOSURE_VERSION, TEMPLATES, detect


def first(language: str) -> str:
    return disclosure.first_message(language, first_name="Fictional", listing_ref="DEMO-LISTING-001")


@pytest.mark.parametrize("language", ["en", "fr", "ar"])
def test_disclosure_template_first_turn_matches_per_language(language):
    messages = [{"role": "assistant", "message": first(language)},
                {"role": "user", "message": "ok"}]
    assert detect(messages, language) == (True, True)


def test_disclosure_version_and_languages():
    assert DISCLOSURE_VERSION == "v1" and set(TEMPLATES) == {"en", "fr", "ar"}


def test_disclosure_only_in_later_turn_is_false():
    messages = [{"role": "assistant", "message": "Hello, is now a good time?"},
                {"role": "user", "message": "Who is this?"},
                {"role": "assistant", "message": first("en")}]
    assert detect(messages, "en") == (False, False)


@pytest.mark.parametrize("messages", [[], None, "text", [{"role": "user", "message": first("en")}],
                                      [{"role": "assistant", "message": None}]])
def test_disclosure_no_assistant_messages_is_false(messages):
    assert detect(messages, "en") == (False, False)


def test_disclosure_normalisation_case_punctuation_whitespace():
    text = "HELLO!!  This   is an A.I. assistant? no -- This, call; is RECORDED."
    # "A.I." normalises to "a i", which is not the template phrase "ai": stays false.
    assert detect([{"role": "assistant", "message": text}], "en") == (False, True)
    text = "hello…THIS is   an AI-assistant calling.\nthis CALL is recorded!"
    assert detect([{"role": "assistant", "message": text}], "en") == (True, True)


def test_disclosure_recording_notice_missing():
    text = "Hello Fictional, this is an AI assistant calling about your enquiry."
    assert detect([{"role": "assistant", "message": text}], "en") == (True, False)


def test_disclosure_french_accents_and_case():
    text = "BONJOUR, ici UN ASSISTANT IA. Cet appel est ENREGISTRÉ."
    assert detect([{"role": "assistant", "message": text}], "fr") == (True, True)


def test_disclosure_arabic_with_diacritics():
    text = "مرحبا، معك مُساعد ذكاء اصطناعي. هذه المُكالمة مسجلة."
    assert detect([{"role": "assistant", "message": text}], "ar") == (True, True)


def test_disclosure_wrong_language_template_is_false():
    assert detect([{"role": "assistant", "message": first("en")}], "fr") == (False, False)


def test_disclosure_system_turn_is_skipped_and_bot_role_counts():
    messages = [{"role": "system", "message": "You are an assistant"},
                {"role": "bot", "message": first("en")}]
    assert detect(messages, "en") == (True, True)
