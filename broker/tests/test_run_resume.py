"""Unit tests for broker/utils/run_resume.py and the runner's journal wrap of installed invokes."""
from __future__ import annotations

import json

import pytest

from broker.core.experiment_runner import ExperimentRunner, effective_agent_model
from broker.utils.llm_journal import RESUME_PROVENANCE_KEY
from broker.utils.run_resume import (
    JOURNAL_FILENAME,
    ResumeError,
    add_agent_model_identity,
    add_git_identity,
    check_resume_identity,
    file_sha256,
    journal_path,
    read_resume_header,
    refuse_same_output_dir,
    resolve_resume_source,
)


def _write_journal(path, header):
    path.write_text(json.dumps({"type": "header", "format_version": 1, **header}) + "\n",
                    encoding="utf-8")
    return path


def test_resolve_accepts_folder_or_file(tmp_path):
    journal = _write_journal(tmp_path / JOURNAL_FILENAME, {"model": "m"})
    assert resolve_resume_source(tmp_path) == journal
    assert resolve_resume_source(journal) == journal
    assert journal_path(tmp_path) == journal


def test_resolve_refuses_a_missing_journal(tmp_path):
    with pytest.raises(ResumeError, match=r"--resume-from .*: no journal file found at"):
        resolve_resume_source(tmp_path / "missing")
    with pytest.raises(ResumeError, match="no journal file found"):
        resolve_resume_source(tmp_path)  # a folder without the journal


def test_read_header_names_the_flag_and_the_problem(tmp_path):
    journal = _write_journal(tmp_path / JOURNAL_FILENAME, {"model": "m", "seed": 1})
    assert read_resume_header(journal) == {"model": "m", "seed": 1}
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(ResumeError, match=r"^--resume-from given/path: .*empty journal file"):
        read_resume_header(empty, raw="given/path")


def test_same_output_folder_is_refused(tmp_path):
    journal = _write_journal(tmp_path / JOURNAL_FILENAME, {})
    with pytest.raises(ResumeError, match="SAME directory"):
        refuse_same_output_dir(journal, tmp_path)
    refuse_same_output_dir(journal, tmp_path / "new")  # a new folder passes


def test_identity_check_allows_provenance_and_workers_only():
    source = {"model": "m", "seed": 1, "workers": 4,
              RESUME_PROVENANCE_KEY: {"resumed_from": "x"}}
    check_resume_identity(source, {"model": "m", "seed": 1})
    with pytest.raises(ResumeError, match=r"seed: source=1 current=2"):
        check_resume_identity(source, {"model": "m", "seed": 2})
    # A header key the current settings lack is a difference, not a pass.
    with pytest.raises(ResumeError, match="model: source='m' current='<absent>'"):
        check_resume_identity(source, {"seed": 1})


def test_add_git_identity_and_file_hash(tmp_path):
    config = add_git_identity({"model": "m"}, git_state=("abc", False, "d1"))
    assert config == {"model": "m", "git_commit": "abc", "git_dirty": False, "git_diff_sha256": "d1"}
    target = tmp_path / "f.txt"
    target.write_bytes(b"x")
    assert file_sha256(target) == "2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db02258717921a4881"


class _LLMParams:
    def __init__(self, by_type):
        self._by_type = by_type

    def get_llm_params(self, agent_type):
        return dict(self._by_type.get(agent_type, {}))


@pytest.mark.parametrize("params, expected", [
    ({"model": "llama3.3:70b"}, "llama3.3:70b"),       # a per-type override
    ({"model": "command-line-override"}, "gemma3:4b"),  # the frozen configs' placeholder
    ({"model": "cli-override"}, "gemma3:4b"),
    ({"model": "  "}, "gemma3:4b"),
    ({"model": 7}, "gemma3:4b"),                         # not a name
    ({"num_ctx": 8192}, "gemma3:4b"),                    # no model key
])
def test_effective_agent_model_follows_get_llm_invoke(params, expected):
    assert effective_agent_model(_LLMParams({"t": params}), "t", "gemma3:4b") == expected


def test_effective_agent_model_without_a_config_is_the_run_model():
    assert effective_agent_model(None, "t", "gemma3:4b") == "gemma3:4b"


def test_agent_model_identity_records_each_override_once_per_model():
    # Codex review on PR #168: an agent type's llm_params.model override was
    # not in the identity, so a re-pulled override model was not refused.
    reads = []

    def read(model):
        reads.append(model)
        return f"digest-of-{model}", "0.40.6"

    config = add_agent_model_identity(
        {}, {"household": "gemma3:4b", "government": "llama3.3:70b",
             "insurer": "llama3.3:70b", "bank": "qwen3:8b"}, "gemma3:4b", read_state=read)
    assert config["agent_model_identity"] == {
        "bank": {"model": "qwen3:8b", "model_digest": "digest-of-qwen3:8b"},
        "government": {"model": "llama3.3:70b", "model_digest": "digest-of-llama3.3:70b"},
        "insurer": {"model": "llama3.3:70b", "model_digest": "digest-of-llama3.3:70b"},
    }
    assert sorted(reads) == ["llama3.3:70b", "qwen3:8b"]  # one reading per model


def test_agent_model_identity_is_none_without_overrides():
    def read(model):
        raise AssertionError("no override, nothing to read")

    config = add_agent_model_identity({}, {"household": "m"}, "m", read_state=read)
    assert config == {"agent_model_identity": None}


def test_a_changed_override_digest_is_refused():
    source = add_agent_model_identity({"model": "m"}, {"gov": "o"}, "m",
                                      read_state=lambda m: ("d1", "v"))
    current = add_agent_model_identity({"model": "m"}, {"gov": "o"}, "m",
                                       read_state=lambda m: ("d2", "v"))
    with pytest.raises(ResumeError, match="agent_model_identity"):
        check_resume_identity(source, current)


class _FakeJournal:
    def __init__(self):
        self.wrapped = []

    def wrap(self, agent_type, invoke):
        self.wrapped.append(agent_type)

        def journaled(*args, **kwargs):
            return invoke(*args, **kwargs)

        journaled.inner = invoke
        return journaled


def _bare_runner():
    runner = ExperimentRunner.__new__(ExperimentRunner)
    runner._llm_cache = {}
    return runner


def test_installed_invoke_is_journaled_once():
    runner = _bare_runner()
    runner.install_invoke("agent", lambda prompt: ("reply", None), model="mock")
    stored = runner._llm_cache["agent"]
    runner._llm_journal = _FakeJournal()
    runner._journal_wrap_installed_invokes()
    runner._journal_wrap_installed_invokes()  # a second run() must not wrap again
    assert runner._llm_journal.wrapped == ["agent"]
    assert runner._llm_cache["agent"].inner is stored
    assert runner._llm_cache["agent"]("p") == ("reply", None)


def test_installed_invoke_without_journal_is_unchanged():
    runner = _bare_runner()
    returned = runner.install_invoke("agent", lambda prompt: ("reply", None), model="mock")
    runner._journal_wrap_installed_invokes()
    assert runner._llm_cache["agent"] is returned
    assert not hasattr(returned, "inner")


def test_install_after_the_journal_exists_is_journaled_at_once():
    runner = _bare_runner()
    runner._llm_journal = _FakeJournal()
    returned = runner.install_invoke("agent", lambda prompt: ("reply", None), model="mock")
    assert runner._llm_journal.wrapped == ["agent"]
    assert returned is runner._llm_cache["agent"]
