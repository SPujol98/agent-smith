import os
from typing import Any, Dict, List
from dotenv import load_dotenv

load_dotenv()


def _parse_keys(env_var_name: str) -> List[str]:
    """Helper function to parse comma-separated API keys safely."""
    raw_value = os.getenv(env_var_name, "")
    keys: List[str] = []
    for key in raw_value.split(","):
        cleaned = key.strip()
        if cleaned:
            keys.append(cleaned)
    return keys


def _collect_keys(*env_var_names: str) -> List[str]:
    keys: List[str] = []
    for name in env_var_names:
        for key in _parse_keys(name):
            if key not in keys:
                keys.append(key)
    return keys


def get_providers_config() -> List[Dict[str, Any]]:
    """Reads API keys from the environment / `.env` file for Google Gemini,
    Groq and OpenRouter, returning structured providers with URLs, keys
    and default models.

    Providers are returned in priority order: Gemini, then Groq, then
    OpenRouter. Each provider accepts a comma-separated plural variable and
    its singular form(s); see `_collect_keys`.
    """

    openrouter_keys = _collect_keys(
        "OPENROUTER_API_KEYS", "OPENROUTER_API_KEY"
    )
    gemini_keys = _collect_keys(
        "GOOGLE_GEMINI_KEYS", "GEMINI_API_KEY", "GOOGLE_API_KEY"
    )
    groq_keys = _collect_keys("GROQ_API_KEYS", "GROQ_API_KEY")

    providers_config: List[Dict[str, Any]] = []

    if gemini_keys:
        providers_config.append({
            "url": "https://generativelanguage.googleapis.com/v1beta/openai/",
            "keys": gemini_keys,
            "default_model": "gemini-3.5-flash-lite",
        })

    if groq_keys:
        providers_config.append({
            "url": "https://api.groq.com/openai/v1",
            "keys": groq_keys,
            "default_model": "qwen/qwen3.8-27b",
        })

    if openrouter_keys:
        providers_config.append({
            "url": "https://openrouter.ai/api/v1",
            "keys": openrouter_keys,
            "default_model": "nvidia/nemotron-3-ultra-550b-a55b:free",
        })

    return providers_config


def get_default_model(provider_index: int = 0) -> str:
    """Gets the default model for a specific provider config index,
    falling back to a safe standard model if none are configured.
    """
    config = get_providers_config()
    if config and 0 <= provider_index < len(config):
        return str(config[provider_index].get("default_model", ""))
    if config:
        return str(config[0].get("default_model", ""))
    return ""
