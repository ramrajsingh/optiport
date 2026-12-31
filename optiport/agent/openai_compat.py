"""OpenAI-compatible backend: OpenAI, Gemini, Groq, OpenRouter, Ollama or any
server that speaks the chat-completions API with tool calling.

Uses a manual tool loop (request → run tool calls → send results → repeat).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass

from optiport.agent.core import (
    COMPARE_DESCRIPTION,
    COMPARE_SCHEMA,
    LIST_DESCRIPTION,
    MAX_ITERATIONS,
    SYSTEM,
    AgentTools,
    AgentUnavailable,
    user_turn,
)
from optiport.config import Settings
from optiport.orchestrator import Orchestrator


@dataclass(frozen=True)
class Preset:
    base_url: str | None  # None = the SDK's default (api.openai.com)
    key_env: str | None  # provider's usual API key variable; None = no key needed


PRESETS: dict[str, Preset] = {
    "openai": Preset(None, "OPENAI_API_KEY"),
    "gemini": Preset("https://generativelanguage.googleapis.com/v1beta/openai/", "GEMINI_API_KEY"),
    "groq": Preset("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "openrouter": Preset("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "ollama": Preset("http://localhost:11434/v1", None),
    "openai_compatible": Preset(None, None),
}

TOOLS = [
    {"type": "function", "function": {"name": "compare_rides", "description": COMPARE_DESCRIPTION, "parameters": COMPARE_SCHEMA}},
    {"type": "function", "function": {"name": "list_providers", "description": LIST_DESCRIPTION,
                                      "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
]
_COMPARE_ARGS = set(COMPARE_SCHEMA["properties"])


def make_client(s: Settings):
    try:
        import openai
    except ImportError as e:
        raise AgentUnavailable("this agent provider needs the OpenAI SDK: pip install 'optiport[openai]'") from e
    preset = PRESETS.get(s.agent_provider)
    if preset is None:
        raise AgentUnavailable(f"unknown agent provider {s.agent_provider!r}; use anthropic or one of {', '.join(PRESETS)}")
    base_url = s.agent_base_url or preset.base_url
    if s.agent_provider == "openai_compatible" and not base_url:
        raise AgentUnavailable("set OPTIPORT_AGENT_BASE_URL for the openai_compatible provider")
    key = s.agent_api_key.get_secret_value() if s.agent_api_key else None
    if key is None and preset.key_env:
        key = os.environ.get(preset.key_env)
    if key is None:
        if preset.key_env:
            raise AgentUnavailable(f"set OPTIPORT_AGENT_API_KEY or {preset.key_env} for the {s.agent_provider} agent")
        key = "not-needed"  # local servers such as Ollama ignore the key
    return openai.AsyncOpenAI(api_key=key, base_url=base_url, timeout=60)


async def _run_tool(tools: AgentTools, name: str, raw_args: str | None) -> str:
    try:
        args = json.loads(raw_args or "{}")
        if not isinstance(args, dict):
            raise ValueError("arguments must be a JSON object")
    except ValueError as e:
        return json.dumps({"error": f"invalid arguments: {e}"})
    if name == "compare_rides":
        missing = {"pickup", "drop"} - args.keys()
        if missing:
            return json.dumps({"error": f"missing arguments: {', '.join(sorted(missing))}"})
        return await tools.compare_rides(**{k: v for k, v in args.items() if k in _COMPARE_ARGS})
    if name == "list_providers":
        return await tools.list_providers()
    return json.dumps({"error": f"unknown tool {name}"})


async def run_openai_compat(message: str, orch: Orchestrator, s: Settings, history: list[dict] | None, client=None) -> dict:
    if not s.agent_model:
        raise AgentUnavailable(f"set OPTIPORT_AGENT_MODEL to a {s.agent_provider} model that supports tool calling")
    try:
        import openai

        api_error: type[BaseException] | tuple = openai.OpenAIError
    except ImportError:  # only reachable with an injected client
        openai, api_error = None, ()
    client = client or make_client(s)
    tools = AgentTools(orch)
    messages: list[dict] = [{"role": "system", "content": SYSTEM}, *(history or []), user_turn(message)]

    finish: str | None = None
    try:
        for _ in range(MAX_ITERATIONS):
            resp = await client.chat.completions.create(model=s.agent_model, messages=messages, tools=TOOLS)
            choice = resp.choices[0]
            msg, finish = choice.message, choice.finish_reason
            if getattr(msg, "refusal", None):
                return tools.output("Sorry, I can't help with that request.", "refusal")
            if not msg.tool_calls:
                return tools.output((msg.content or "").strip(), finish)
            messages.append(msg.model_dump(exclude_none=True))
            for call in msg.tool_calls:
                result = await _run_tool(tools, call.function.name, call.function.arguments)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
    except api_error as e:
        if isinstance(e, openai.AuthenticationError):
            raise AgentUnavailable(f"{s.agent_provider} credentials missing or invalid") from e
        if isinstance(e, openai.APIConnectionError):  # includes timeouts
            raise AgentUnavailable(f"cannot reach the {s.agent_provider} API: {e}") from e
        raise AgentUnavailable(f"agent error: {e}") from e
    return tools.output("Sorry, I couldn't finish that; please try rephrasing.", "max_iterations")
