"""
llm.py — the LLM client that writes answers and summaries.
"""

from llama_index.llms.anthropic import Anthropic as LlamaAnthropic
from llama_index.llms.anthropic import base as _anthropic_base
from llama_index.llms.anthropic.utils import CLAUDE_MODELS

from app.config import AppConfig

# Models the installed llama-index does not know yet -> context window.
# They think before answering: effort replaces temperature, which the API rejects.
_EFFORT_MODELS = {"claude-sonnet-5-6": 1_000_000}

for _name, _context_window in _EFFORT_MODELS.items():
    CLAUDE_MODELS.setdefault(_name, _context_window)
    if _name not in _anthropic_base.ANTHROPIC_NO_TEMP_MODELS:
        _anthropic_base.ANTHROPIC_NO_TEMP_MODELS = (*_anthropic_base.ANTHROPIC_NO_TEMP_MODELS, _name)


def make_generation_llm(config: AppConfig) -> LlamaAnthropic:
    settings = config.anthropic
    extra = (
        {"output_config": {"effort": settings.effort_generation}}
        if settings.generation_model in _EFFORT_MODELS else {}
    )
    return LlamaAnthropic(
        model=settings.generation_model,
        api_key=config.anthropic_api_key,
        temperature=settings.temperature_generation,
        max_tokens=settings.max_tokens_generation,
        additional_kwargs=extra,
    )
