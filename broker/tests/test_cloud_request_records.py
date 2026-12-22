"""Run records for a cloud-provider model list what the provider request carries.

Defect: for a model such as ``openai:gpt-6.2-sol`` the run records copied the agent type's
``llm_params`` block (top_p, top_k, num_ctx, num_predict, ...) into
``reproducibility_manifest.json`` (``llm_params_resolved``, ``model_roles`` decoding options)
and ``llm_calls.jsonl`` (``options``), but ``OpenAIProvider._request_kwargs`` sends only the
model, the prompt and temperature, and ``AnthropicProvider._request_kwargs`` only the model,
the prompt, max_tokens and temperature. ``done_reason`` also stayed null for every cloud call
although the provider reports why the reply ended.

The fakes below stand in for the SDK clients: no SDK install, no key, no network.
"""
from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from broker.core.experiment_runner import ExperimentRunner
from broker.utils import llm_call_log, llm_utils

# An llm_params block of the shape the single-agent cases use.
CASE_LLM_PARAMS = {
    "temperature": 1.0, "top_p": 0.95, "top_k": 64, "num_ctx": 8192, "num_predict": 4096,
}
REPLY = '{"decision": 1}'


class _AgentTypeConfig:
    def __init__(self, llm_params_by_type):
        self._by_type = llm_params_by_type

    def get_llm_params(self, agent_type):
        return dict(self._by_type.get(agent_type, {}))


def _runner(llm_params_by_type):
    runner = ExperimentRunner.__new__(ExperimentRunner)
    runner.config = MagicMock()
    runner.config.model = "mock"
    runner.config.verbose = False
    runner._llm_cache = {}
    runner._llm_resolved_params = {}
    runner.broker = MagicMock()
    runner.broker.config = _AgentTypeConfig(llm_params_by_type)
    return runner


def _install_fake_openai(monkeypatch, sent, finish_reason="stop"):
    module = importlib.import_module("providers.openai_provider")

    def create(**kwargs):
        sent.append(kwargs)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=REPLY),
                                     finish_reason=finish_reason)],
            model=kwargs["model"], id="fake-openai",
            usage=SimpleNamespace(prompt_tokens=11, completion_tokens=7, total_tokens=18))

    class Client:
        def __init__(self, **_kwargs):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))

    monkeypatch.setattr(module, "OPENAI_AVAILABLE", True)
    monkeypatch.setattr(module, "openai", SimpleNamespace(OpenAI=Client, AsyncOpenAI=Client),
                        raising=False)
    return module


def _install_fake_anthropic(monkeypatch, sent, stop_reason="end_turn"):
    module = importlib.import_module("providers.anthropic")

    def create(**kwargs):
        sent.append(kwargs)
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=REPLY)], model=kwargs["model"],
            id="fake-anthropic", stop_reason=stop_reason,
            usage=SimpleNamespace(input_tokens=5, output_tokens=3))

    class Client:
        def __init__(self, **_kwargs):
            self.messages = SimpleNamespace(create=create)

    monkeypatch.setattr(module, "ANTHROPIC_AVAILABLE", True)
    monkeypatch.setattr(module, "anthropic",
                        SimpleNamespace(Anthropic=Client, AsyncAnthropic=Client), raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-placeholder-not-a-key")
    return module


def _call_through_runner(runner, agent_type, log_dir):
    """One decision call with the model-call log active; returns (reply, the log line, log)."""
    log = llm_call_log.LLMCallLog(Path(log_dir) / llm_call_log.LOG_FILENAME)
    llm_call_log.activate(log)
    try:
        with llm_call_log.call_context(kind="decision", year=1, agent_ids=["A1"]):
            reply, _stats = runner.get_llm_invoke(agent_type)("the prompt")
    finally:
        llm_call_log.deactivate(log)
        log.close()
    lines = (Path(log_dir) / llm_call_log.LOG_FILENAME).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    return reply, json.loads(lines[0]), log


# --------------------------------------------------------------------------- providers


@pytest.mark.parametrize("base_url, config, expected", [
    (None, {}, {"model": "gpt-x"}),
    (None, {"temperature": 1.0}, {"model": "gpt-x", "temperature": 1.0}),
    (None, {"max_tokens": 900}, {"model": "gpt-x", "max_completion_tokens": 900}),
    ("http://compat.local/v1", {"max_tokens": 900}, {"model": "gpt-x", "max_tokens": 900}),
])
def test_openai_request_params_equal_what_the_client_receives(monkeypatch, base_url, config,
                                                              expected):
    sent = []
    module = _install_fake_openai(monkeypatch, sent)
    from providers.factory import create_provider
    provider = create_provider({"type": "openai", "model": "gpt-x", "base_url": base_url,
                                "rpm_limit": 0, **config})
    provider.invoke("hello")
    assert isinstance(provider.base_provider, module.OpenAIProvider)
    assert provider.request_params() == expected
    assert {k: v for k, v in sent[0].items() if k != "messages"} == expected


@pytest.mark.parametrize("config, expected", [
    ({}, {"model": "claude-x", "max_tokens": 16000}),
    ({"temperature": 0.5, "max_tokens": 300},
     {"model": "claude-x", "max_tokens": 300, "temperature": 0.5}),
])
def test_anthropic_request_params_equal_what_the_client_receives(monkeypatch, config,
                                                                 expected):
    sent = []
    _install_fake_anthropic(monkeypatch, sent)
    from providers.factory import create_provider
    provider = create_provider({"type": "anthropic", "model": "claude-x", **config})
    provider.invoke("hello")
    assert provider.request_params() == expected
    assert {k: v for k, v in sent[0].items() if k != "messages"} == expected


def test_gemini_request_params_equal_the_generation_config_it_sends(monkeypatch):
    pytest.importorskip("google.generativeai")
    module = importlib.import_module("providers.gemini")
    sent = []

    class Model:
        def __init__(self, **_kwargs):
            pass

        def generate_content(self, prompt, generation_config=None):
            sent.append(generation_config)
            return SimpleNamespace(
                text=REPLY, candidates=[SimpleNamespace(finish_reason="STOP")],
                usage_metadata=SimpleNamespace(prompt_token_count=1, candidates_token_count=1,
                                               total_token_count=2))

    monkeypatch.setattr(module.genai, "configure", lambda **_kwargs: None)
    monkeypatch.setattr(module.genai, "GenerativeModel", Model)
    from providers.llm_provider import LLMConfig
    provider = module.GeminiProvider(LLMConfig(model="gem-x", temperature=None, max_tokens=50),
                                     api_key="test-placeholder-not-a-key")
    provider.invoke("hello")
    assert sent[0] == {"temperature": None, "max_output_tokens": 50}
    assert provider.request_params() == {"model": "gem-x", "max_output_tokens": 50}
    # Why the None field counts as not sent: the SDK's GenerationConfig leaves it unset.
    from google.ai import generativelanguage as glm
    proto = glm.GenerationConfig(**sent[0])
    assert "temperature" not in proto and "max_output_tokens" in proto


def test_provider_invoke_reports_its_request_and_the_finish_reason(monkeypatch):
    sent = []
    _install_fake_anthropic(monkeypatch, sent, stop_reason="max_tokens")
    invoke = llm_utils.create_provider_invoke(
        {"type": "anthropic", "model": "claude-x", "top_k": 64, "num_ctx": 8192})
    assert invoke.request_params == {"model": "claude-x", "max_tokens": 16000}
    content, stats = invoke("hello")
    assert content == REPLY
    assert stats.done_reason == "max_tokens"


def test_provider_invoke_without_a_reported_request_says_so(monkeypatch):
    provider = SimpleNamespace(
        provider_name="openai", config=SimpleNamespace(model="gpt-x"),
        invoke=lambda _prompt: SimpleNamespace(content="ok", metadata={"finish_reason": 7}))
    monkeypatch.setattr("providers.factory.create_provider", lambda _config: provider)
    invoke = llm_utils.create_provider_invoke({"type": "openai", "model": "gpt-x"})
    assert invoke.request_params is None
    _content, stats = invoke("hello")
    assert stats.done_reason is None  # a non-string finish reason is not recorded


# --------------------------------------------------------------------------- run records


EXPECTED_OPENAI_RECORD = {
    "model": "openai:gpt-6.2-sol",
    "temperature": 1.0,
    "not_sent": {"top_p": 0.95, "top_k": 64, "num_ctx": 8192, "num_predict": 4096,
                 "think": None, "seed": None},
}


def test_openai_run_records_list_only_what_the_request_carries(monkeypatch, tmp_path):
    sent = []
    _install_fake_openai(monkeypatch, sent, finish_reason="length")
    runner = _runner({"household": {"model": "openai:gpt-6.2-sol", **CASE_LLM_PARAMS}})

    reply, call, log = _call_through_runner(runner, "household", tmp_path)

    assert reply == REPLY
    assert len(sent) == 1
    assert {k: v for k, v in sent[0].items() if k != "messages"} == {
        "model": "gpt-6.2-sol", "temperature": 1.0}
    # reproducibility_manifest.json -> llm_params_resolved
    assert runner._llm_resolved_params["household"] == EXPECTED_OPENAI_RECORD
    # llm_calls.jsonl -> options (null = not sent) and done_reason
    assert call["options"] == {"model": "openai:gpt-6.2-sol", "temperature": 1.0, "top_p": None,
                               "top_k": None, "num_ctx": None, "num_predict": None,
                               "think": None, "seed": None}
    assert call["done_reason"] == "length"
    assert (call["prompt_eval_count"], call["eval_count"]) == (11, 7)
    assert log.summary()["calls_done_reason_length"] == 1
    # reproducibility_manifest.json -> model_roles[*].entries[*].decoding_options
    runner._llm_roles_used = log.roles_used()
    runner._model_metadata_at_launch = {}
    [entry] = runner._model_roles_block()["decision"]["entries"]
    assert entry["decoding_options"] == {"temperature": 1.0, "top_p": None, "top_k": None,
                                         "num_ctx": None, "num_predict": None, "think": None}


def test_cloud_manifest_carries_the_request_record(monkeypatch, tmp_path):
    sent = []
    _install_fake_openai(monkeypatch, sent)
    runner = _runner({"household": {"model": "openai:gpt-6.2-sol", **CASE_LLM_PARAMS}})
    runner.get_llm_invoke("household")

    finalize = ExperimentRunner.__new__(ExperimentRunner)
    finalize.broker = MagicMock()
    finalize.broker.model_adapter = MagicMock()
    finalize.broker.model_adapter.config_path = None
    finalize.memory_engine = MagicMock()
    finalize.agents = {}
    finalize.sim_engine = MagicMock()
    finalize.config = MagicMock()
    finalize.config.model = "openai:gpt-6.2-sol"
    finalize.config.verbose = False
    finalize.config.seed = 42
    finalize.config.governance_profile = "strict"
    finalize.config.output_dir = tmp_path
    finalize._llm_resolved_params = runner._llm_resolved_params
    with patch("broker.utils.llm_utils.capture_ollama_modelfile_defaults") as capture_spy:
        metadata = finalize._collect_reproducibility_metadata()

    capture_spy.assert_not_called()
    assert metadata["llm_params_resolved"] == {"household": EXPECTED_OPENAI_RECORD}
    assert metadata["temperature"] == 1.0
    assert [metadata[k] for k in ("top_p", "top_k", "num_ctx", "num_predict")] == [None] * 4
    assert sent == []  # building the record makes no request


def test_anthropic_run_records_name_the_max_tokens_it_sends(monkeypatch, tmp_path):
    sent = []
    _install_fake_anthropic(monkeypatch, sent, stop_reason="end_turn")
    runner = _runner({"household": {"model": "anthropic:claude-x", **CASE_LLM_PARAMS}})

    _reply, call, _log = _call_through_runner(runner, "household", tmp_path)

    assert {k: v for k, v in sent[0].items() if k != "messages"} == {
        "model": "claude-x", "max_tokens": 16000, "temperature": 1.0}
    assert runner._llm_resolved_params["household"] == {
        "model": "anthropic:claude-x", "max_tokens": 16000, "temperature": 1.0,
        "not_sent": {"top_p": 0.95, "top_k": 64, "num_ctx": 8192, "num_predict": 4096,
                     "think": None, "seed": None},
    }
    assert call["options"]["num_predict"] is None
    assert call["done_reason"] == "end_turn"


def test_cloud_invoke_that_reports_no_request_is_marked_unreported(monkeypatch):
    """A cloud invoke that does not say what its request carries (a test double, or a
    provider without request_params) is recorded as unreported, with the configured values
    kept apart from the sent ones."""
    monkeypatch.setattr(llm_utils, "create_provider_invoke",
                        lambda _config, verbose=False: (lambda _prompt: ("{}", None)))
    runner = _runner({"trader": {"model": "gemini:pro", "temperature": 0.3, "top_k": 40,
                                 "api_key": "${GOOGLE_API_KEY}"}})
    runner.get_llm_invoke("trader")
    assert runner._llm_resolved_params["trader"] == {
        "model": "gemini:pro", "request_params_reported": False,
        "configured": {"temperature": 0.3, "top_k": 40},
    }


# --------------------------------------------------------------------------- unchanged paths


def test_ollama_run_records_keep_their_keys_values_and_order(monkeypatch, tmp_path):
    """Pins the local Ollama records this fix must leave as they were."""
    fake = ModuleType("langchain_ollama")

    class _FakeOllama:
        def __init__(self, model, **params):
            pass

    fake.ChatOllama = fake.OllamaLLM = _FakeOllama
    monkeypatch.setitem(sys.modules, "langchain_ollama", fake)
    monkeypatch.setattr(llm_utils, "LLM_CONFIG", llm_utils.LLMConfig(num_predict=999, num_ctx=1234))
    monkeypatch.setattr(llm_utils, "get_ollama_model_supports_thinking", lambda *a, **k: None)
    monkeypatch.setitem(llm_call_log._SEED_STATE, "mode", "off")
    bodies = []

    class _Resp:
        status_code = 200

        def json(self):
            return {"response": REPLY, "done_reason": "length", "prompt_eval_count": 12,
                    "eval_count": 5, "eval_duration": 1_000_000}

    def fake_post(url, json=None, timeout=None):
        bodies.append(json)
        return _Resp()

    monkeypatch.setattr("requests.post", fake_post)
    runner = _runner({"household": {"model": "gemma3:4b", **CASE_LLM_PARAMS}})

    reply, call, log = _call_through_runner(runner, "household", tmp_path)

    assert reply == REPLY
    assert bodies[0]["options"] == {"num_predict": 4096, "num_ctx": 8192, "temperature": 1.0,
                                    "top_p": 0.95, "top_k": 64}
    assert list(runner._llm_resolved_params["household"].items()) == [
        ("num_predict", 4096), ("num_ctx", 8192), ("temperature", 1.0), ("top_p", 0.95),
        ("top_k", 64), ("model", "gemma3:4b")]
    assert list(call["options"].items()) == [
        ("model", "gemma3:4b"), ("temperature", 1.0), ("top_p", 0.95), ("top_k", 64),
        ("num_ctx", 8192), ("num_predict", 4096), ("think", None), ("seed", None)]
    assert (call["done_reason"], call["prompt_eval_count"], call["eval_count"]) == ("length", 12, 5)
    runner._llm_roles_used = log.roles_used()
    runner._model_metadata_at_launch = {"model_digest": "sha256:x", "model_quantization": "Q4"}
    [entry] = runner._model_roles_block()["decision"]["entries"]
    assert list(entry["decoding_options"].items()) == [
        ("temperature", 1.0), ("top_p", 0.95), ("top_k", 64), ("num_ctx", 8192),
        ("num_predict", 4096), ("think", None)]


def test_mock_run_records_keep_their_keys_values_and_order(monkeypatch, tmp_path):
    """Pins the mock-model records this fix must leave as they were."""
    monkeypatch.setattr(llm_utils, "LLM_CONFIG", llm_utils.LLMConfig(num_predict=999, num_ctx=1234))
    monkeypatch.setitem(llm_call_log._SEED_STATE, "mode", "off")
    runner = _runner({"household": {"model": "mock", "temperature": 0.2}})

    _reply, call, _log = _call_through_runner(runner, "household", tmp_path)

    assert list(runner._llm_resolved_params["household"].items()) == [
        ("num_predict", 999), ("num_ctx", 1234), ("temperature", 0.2), ("model", "mock")]
    assert list(call["options"].items()) == [
        ("model", "mock"), ("temperature", 0.2), ("top_p", None), ("top_k", None),
        ("num_ctx", 1234), ("num_predict", 999), ("think", None), ("seed", None)]
    assert call["done_reason"] is None
