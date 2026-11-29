"""AI-Chat: richtige Parameter je OpenAI-Modellgeneration (ohne echten API-Aufruf)."""
import sys
import types

from conftest import run

from votebot import ai


class _FakeCompletions:
    def __init__(self, calls):
        self.calls = calls

    async def create(self, **kw):
        self.calls.append(kw)
        msg = types.SimpleNamespace(content="Antwort", tool_calls=None)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])


def _fake_openai(monkeypatch, calls):
    class AsyncOpenAI:
        def __init__(self, api_key):
            self.chat = types.SimpleNamespace(completions=_FakeCompletions(calls))
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(AsyncOpenAI=AsyncOpenAI))


def test_new_models_use_completion_tokens_and_no_reasoning(monkeypatch):
    calls = []
    _fake_openai(monkeypatch, calls)
    assert run(ai.generate_ai_reply("sk-test", "gpt-6-luna", "Hallo")) == "Antwort"
    kw = calls[0]
    assert kw["max_completion_tokens"] == 150 and kw["reasoning_effort"] == "none"
    assert "max_tokens" not in kw and "temperature" not in kw
    assert kw["tools"], "Websuche bleibt als Tool verfügbar"


def test_old_models_keep_max_tokens(monkeypatch):
    calls = []
    _fake_openai(monkeypatch, calls)
    run(ai.generate_ai_reply("sk-test", "gpt-4o", "Hallo"))
    assert calls[0]["max_tokens"] == 150 and calls[0]["temperature"] == 0.7
    assert "reasoning_effort" not in calls[0]


def test_default_model():
    assert ai.DEFAULT_MODEL == "gpt-6-luna"
