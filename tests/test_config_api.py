"""Tests for provider order and `.env` key names."""

import pytest
from agent_smith.orchestrator.config_api import (
    get_default_model,
    get_providers_config,
)

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
GROQ_URL = "https://api.groq.com/openai/v1"
OPENROUTER_URL = "https://openrouter.ai/api/v1"
KEY_VARIABLES = (
    "OPENROUTER_API_KEYS", "OPENROUTER_API_KEY",
    "GOOGLE_GEMINI_KEYS", "GEMINI_API_KEY", "GOOGLE_API_KEY",
    "GROQ_API_KEYS", "GROQ_API_KEY",
)


@pytest.fixture(autouse=True)
def clean_key_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """config_api loads the real `.env` on import: start from no keys."""
    for name in KEY_VARIABLES:
        monkeypatch.delenv(name, raising=False)


def test_providers_are_ordered_gemini_groq_openrouter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    monkeypatch.setenv("OPENROUTER_API_KEYS", "o1,o2")
    monkeypatch.setenv("GROQ_API_KEYS", "q1,q2")
    monkeypatch.setenv("GOOGLE_GEMINI_KEYS", "g1,g2")

    config = get_providers_config()

    assert [p["url"] for p in config] == [
        GEMINI_URL, GROQ_URL, OPENROUTER_URL,
    ]
    assert get_default_model(0) == "gemini-3.5-flash-lite"


def test_singular_variable_names_are_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-x")
    monkeypatch.setenv("GROQ_API_KEY", "gsk-x")
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-x")
    config = get_providers_config()
    assert [(p["url"], p["keys"]) for p in config] == [
        (GEMINI_URL, ["AIza-x"]),
        (GROQ_URL, ["gsk-x"]),
        (OPENROUTER_URL, ["sk-or-x"]),
    ]


def test_plural_and_singular_names_merge_without_duplicates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    monkeypatch.setenv("GROQ_API_KEYS", "q1, q2")
    monkeypatch.setenv("GROQ_API_KEY", "q2")
    monkeypatch.setenv("GOOGLE_GEMINI_KEYS", "g1")
    monkeypatch.setenv("GEMINI_API_KEY", "g2")
    monkeypatch.setenv("GOOGLE_API_KEY", "g1,g3")

    config = {p["url"]: p["keys"] for p in get_providers_config()}

    assert config == {
        GEMINI_URL: ["g1", "g2", "g3"],
        GROQ_URL: ["q1", "q2"],
    }
