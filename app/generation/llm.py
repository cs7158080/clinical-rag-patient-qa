"""
llm.py — the one call to Claude that writes answers and summaries.
"""

from typing import NamedTuple, Optional

from anthropic import AsyncAnthropic

from app.config import AppConfig

# Haiku 4.5 takes temperature and rejects effort; the models after it do the opposite.
_TEMPERATURE_MODEL = "claude-haiku-4-5"


class Reply(NamedTuple):
    text: str
    stop_reason: Optional[str]


async def ask_claude(config: AppConfig, user: str, system: str = "") -> Reply:
    settings = config.anthropic
    request = {
        "model": settings.generation_model,
        "max_tokens": settings.max_tokens_generation,
        "messages": [{"role": "user", "content": user}],
    }
    if system:      # the API rejects an empty system message
        request["system"] = system
    if settings.generation_model.startswith(_TEMPERATURE_MODEL):
        request["temperature"] = settings.temperature_generation
    else:
        request["output_config"] = {"effort": settings.effort_generation}

    async with AsyncAnthropic(api_key=config.anthropic_api_key, max_retries=10) as client:
        response = await client.messages.create(**request)
    text = "".join(block.text for block in response.content if block.type == "text")
    return Reply(text.strip(), response.stop_reason)
