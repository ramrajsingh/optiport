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
    assert fake.kwargs["model"] == settings.agent_model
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
