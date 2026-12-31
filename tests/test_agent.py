"""Agent tests use a fake client: no network, no credentials."""

from types import SimpleNamespace

import pytest

from optiport.agent import AgentUnavailable, _summarise, run_agent
from optiport.models import TripRequest


class FakeRunner:
    def __init__(self, tools, reply):
        self.tools, self.reply = tools, reply

    async def until_done(self):
        compare = next(t for t in self.tools if t.name == "compare_rides")
        await compare.call({"pickup": "Koramangala", "drop": "Kempegowda Airport", "optimize": "cheapest"})
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=self.reply)])


class FakeClient:
    def __init__(self, reply="Take Namma Yatri Auto."):
        self.kwargs = None
        self.beta = SimpleNamespace(messages=SimpleNamespace(tool_runner=self._runner))
        self.reply = reply

    def _runner(self, **kwargs):
        self.kwargs = kwargs
        return FakeRunner(kwargs["tools"], self.reply)


async def test_agent_calls_compare_and_returns_result(orch, settings):
    fake = FakeClient()
    out = await run_agent("cheapest to airport from koramangala", orch, settings=settings, client=fake)
    assert out["reply"] == "Take Namma Yatri Auto."
    assert out["result"]["city"] == "bengaluru"
    assert fake.kwargs["model"] == "claude-opus-5-6"
    assert "Current time" in fake.kwargs["messages"][-1]["content"]


async def test_agent_wraps_api_errors(orch, settings):
    import anthropic

    class Boom(FakeClient):
        def _runner(self, **kwargs):
            raise anthropic.APIConnectionError(request=None)

    with pytest.raises(AgentUnavailable):
        await run_agent("hi", orch, settings=settings, client=Boom())


async def test_summary_is_compact(orch):
    res = await orch.compare(TripRequest(pickup="Indiranagar", drop="Whitefield"))
    s = _summarise(res, top=3)
    assert len(s["options"]) == 3 and "fare_inr" in s["options"][0]


# ---------------------------------------------------------------- OpenAI-compatible backend
def _call(cid, name, args):
    return SimpleNamespace(id=cid, type="function", function=SimpleNamespace(name=name, arguments=args))


class FakeMsg(SimpleNamespace):
    def model_dump(self, exclude_none=True):
        out = {"role": "assistant", "content": self.content}
        if self.tool_calls:
            out["tool_calls"] = [{"id": c.id, "type": "function",
                                  "function": {"name": c.function.name, "arguments": c.function.arguments}}
                                 for c in self.tool_calls]
        return out


class FakeChat:
    """Scripted chat-completions client: first asks for tools, then answers."""

    def __init__(self, script):
        self.script, self.calls = list(script), []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs):
        self.calls.append(kwargs)
        msg, finish = self.script.pop(0)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason=finish)])


def _oa_settings(settings, **kw):
    return settings.model_copy(update={"agent_provider": "openai", "agent_model": "test-model", **kw})


async def test_openai_compat_runs_tool_loop(orch, settings):
    fake = FakeChat([
        (FakeMsg(content=None, refusal=None, tool_calls=[
            _call("c1", "compare_rides", '{"pickup": "Koramangala", "drop": "Kempegowda Airport", "optimize": "cheapest"}'),
            _call("c2", "compare_rides", "{not json"),
            _call("c3", "nope", "{}"),
        ]), "tool_calls"),
        (FakeMsg(content="Take the auto.", refusal=None, tool_calls=None), "stop"),
    ])
    out = await run_agent("cheapest to airport", orch, settings=_oa_settings(settings), client=fake)
    assert out["reply"] == "Take the auto." and out["stop_reason"] == "stop"
    assert out["result"]["city"] == "bengaluru"
    first, second = fake.calls
    assert first["model"] == "test-model" and first["messages"][0]["role"] == "system"
    assert {t["function"]["name"] for t in first["tools"]} == {"compare_rides", "list_providers"}
    tool_msgs = [m for m in second["messages"] if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["c1", "c2", "c3"]
    assert "invalid arguments" in tool_msgs[1]["content"] and "unknown tool" in tool_msgs[2]["content"]


async def test_openai_compat_needs_model_and_key(orch, settings, monkeypatch):
    with pytest.raises(AgentUnavailable, match="OPTIPORT_AGENT_MODEL"):
        await run_agent("hi", orch, settings=_oa_settings(settings, agent_model=None))
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(AgentUnavailable, match="GROQ_API_KEY"):
        await run_agent("hi", orch, settings=_oa_settings(settings, agent_provider="groq"))
    with pytest.raises(AgentUnavailable, match="AGENT_BASE_URL"):
        await run_agent("hi", orch, settings=_oa_settings(settings, agent_provider="openai_compatible"))
    with pytest.raises(AgentUnavailable, match="unknown agent provider"):
        await run_agent("hi", orch, settings=_oa_settings(settings, agent_provider="bogus"))


def test_presets_build_clients(settings):
    from pydantic import SecretStr

    from optiport.agent.openai_compat import make_client

    c = make_client(_oa_settings(settings, agent_provider="ollama"))
    assert str(c.base_url).startswith("http://localhost:11434")
    c = make_client(_oa_settings(settings, agent_provider="gemini", agent_api_key=SecretStr("k")))
    assert "generativelanguage" in str(c.base_url)


async def test_openai_compat_wraps_errors(orch, settings):
    import httpx
    import openai

    class Boom(FakeChat):
        async def _create(self, **kwargs):
            raise openai.APIConnectionError(request=httpx.Request("POST", "http://x"))

    with pytest.raises(AgentUnavailable, match="cannot reach"):
        await run_agent("hi", orch, settings=_oa_settings(settings), client=Boom([]))
