"""A resumed run's llm_calls.jsonl holds the replayed calls too.

The journal keeps, with each live call, the call-log lines that call wrote
(``capture_records``). On replay they are written again into the resumed
run's own log, marked ``"replayed": true``. Drives LLMJournalManager and
LLMCallLog directly, with the call-log wrapper the runner puts inside the
journal (``wrap_invoke_with_call_log``); no runner, no model.
"""
import json

import pytest

from broker.utils import llm_call_log as cl
from broker.utils.llm_journal import LLMJournalManager, load_journal_for_resume
from broker.utils.llm_utils import LLMStats


@pytest.fixture(autouse=True)
def _clean_state():
    cl.deactivate()
    yield
    cl.deactivate()


def _lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def _invoke(prompt):
    return f"answer to {prompt}", LLMStats(retries=0, success=True)


def _forbidden(prompt, *args, **kwargs):
    raise AssertionError("a replayed call must never reach the live invoke")


def _logged(invoke, agent_type="agent_a"):
    return cl.wrap_invoke_with_call_log(invoke, model="mock", agent_type=agent_type)


def _live_run(tmp_path, name, steps, invoke=_invoke):
    """Run ``steps`` (a list of prompt lists, one per step) live with a log and a journal."""
    folder = tmp_path / name
    log = cl.LLMCallLog(folder / "llm_calls.jsonl")
    cl.activate(log)
    manager = LLMJournalManager(header={"model": "mock"}, output_path=folder / "j.jsonl")
    wrapped = manager.wrap("agent_a", _logged(invoke))
    for step, prompts in enumerate(steps, start=1):
        for i, prompt in enumerate(prompts):
            with cl.call_context(agent_id=f"a{i}", year=step, kind="decision", attempt=1):
                wrapped(prompt)
        manager.step_end(step)
    manager.close()
    log.close()
    cl.deactivate(log)
    return folder, log


def _resume(tmp_path, name, source, steps, invoke=_invoke):
    folder = tmp_path / name
    log = cl.LLMCallLog(folder / "llm_calls.jsonl")
    cl.activate(log)
    manager = LLMJournalManager(header={"model": "mock"}, output_path=folder / "j.jsonl",
                                resume_from=source)
    wrapped = manager.wrap("agent_a", _logged(invoke))
    for step, prompts in enumerate(steps, start=1):
        for i, prompt in enumerate(prompts):
            with cl.call_context(agent_id=f"a{i}", year=step, kind="decision", attempt=1):
                wrapped(prompt)
        manager.step_end(step)
    manager.close()
    log.close()
    cl.deactivate(log)
    return folder, log


def _without(row, *keys):
    return {k: v for k, v in row.items() if k not in keys}


def test_capture_records_collects_only_the_lines_written_inside_the_block(tmp_path):
    log = cl.LLMCallLog(tmp_path / "llm_calls.jsonl")
    cl.activate(log)
    cl.record_llm_call(prompt="before", reply="r")
    with cl.capture_records() as captured:
        cl.record_llm_call(prompt="inside", reply="r")
    cl.record_llm_call(prompt="after", reply="r")
    assert [row["prompt"] for row in captured] == ["inside"]
    assert captured[0]["call_index"] == 2


def test_journal_keeps_the_lines_without_index_or_matched_prompt(tmp_path):
    folder, _ = _live_run(tmp_path, "a", [["p1", "p2"]])
    calls = [rec for rec in _lines(folder / "j.jsonl") if rec.get("type") == "call"]
    assert len(calls) == 2
    for rec, prompt in zip(calls, ("p1", "p2")):
        (entry,) = rec["call_log"]
        assert "call_index" not in entry and "prompt" not in entry
        assert entry["reply"] == f"answer to {prompt}"
        assert entry["prompt_sha256"] == cl._sha256(prompt)


def test_a_prompt_the_log_saw_differently_is_kept(tmp_path):
    log = cl.LLMCallLog(tmp_path / "llm_calls.jsonl")
    cl.activate(log)
    manager = LLMJournalManager(header={}, output_path=tmp_path / "j.jsonl")

    def invoke(prompt):  # a lower layer that logs the text it really sent
        cl.record_llm_call(prompt="SYSTEM\n" + prompt, reply="x")
        return "x", LLMStats(retries=0, success=True)

    manager.wrap("agent_a", invoke)("p1")
    manager.step_end(1)
    manager.close()
    (rec,) = [r for r in _lines(tmp_path / "j.jsonl") if r.get("type") == "call"]
    assert rec["call_log"][0]["prompt"] == "SYSTEM\np1"


def test_resumed_log_holds_the_replayed_lines_marked_replayed(tmp_path):
    steps = [["p1", "p2"], ["p3", "p4"], ["p5"]]
    a, a_log = _live_run(tmp_path, "a", steps)
    crashed, _ = _live_run(tmp_path, "b", steps[:2])
    resumed, b2_log = _resume(tmp_path, "b2", crashed / "j.jsonl", steps)

    rows_a, rows_b, rows_b2 = (_lines(f / "llm_calls.jsonl") for f in (a, crashed, resumed))
    assert [r["call_index"] for r in rows_b2] == [1, 2, 3, 4, 5]
    assert [r.get("replayed", False) for r in rows_b2] == [True] * 4 + [False]
    # A replayed line is the crashed run's own line: same start time and wall time.
    assert [_without(r, "call_index", "replayed") for r in rows_b2[:4]] == \
        [_without(r, "call_index") for r in rows_b]
    assert list(rows_b2[0])[-1] == "replayed"
    # Apart from times and the mark, the resumed log equals the uninterrupted run's.
    drop = ("started_at_utc", "wall_seconds", "replayed")
    assert [_without(r, *drop) for r in rows_b2] == [_without(r, *drop) for r in rows_a]

    summary_a, summary_b2 = a_log.summary(), b2_log.summary()
    assert "calls_replayed" not in summary_a
    assert summary_b2["calls_replayed"] == 4
    assert summary_b2["calls_logged"] == summary_a["calls_logged"] == 5
    assert b2_log.roles_used() == a_log.roles_used()


def test_a_resumed_journal_keeps_the_lines_for_the_next_resume(tmp_path):
    steps = [["p1"], ["p2"], ["p3"]]
    crashed, _ = _live_run(tmp_path, "b", steps[:1])
    first, _ = _resume(tmp_path, "b2", crashed / "j.jsonl", steps[:2])
    loaded = load_journal_for_resume(first / "j.jsonl")
    assert all(rec.get("call_log") for pool in loaded.pools.values()
               for dq in pool.values() for rec in dq)
    second, log = _resume(tmp_path, "b3", first / "j.jsonl", steps)
    rows = _lines(second / "llm_calls.jsonl")
    assert [r["prompt"] for r in rows] == ["p1", "p2", "p3"]
    assert [r.get("replayed", False) for r in rows] == [True, True, False]
    assert log.summary()["calls_replayed"] == 2


def test_a_journal_without_call_log_lines_replays_without_logging(tmp_path):
    # A journal written with no call log active (or before this change) has no call_log.
    manager = LLMJournalManager(header={}, output_path=tmp_path / "old.jsonl")
    manager.wrap("agent_a", _invoke)("p1")
    manager.step_end(1)
    manager.close()
    assert "call_log" not in [r for r in _lines(tmp_path / "old.jsonl")
                              if r.get("type") == "call"][0]
    resumed, log = _resume(tmp_path, "b2", tmp_path / "old.jsonl", [["p1"], ["p2"]])
    rows = _lines(resumed / "llm_calls.jsonl")
    assert [r["prompt"] for r in rows] == ["p2"]
    assert "calls_replayed" not in log.summary()


def test_a_replayed_exception_logs_its_line_then_raises_again(tmp_path):
    def failing(prompt):
        raise ValueError("model down")

    # The caller catches the error and the step still finishes.
    log = cl.LLMCallLog(tmp_path / "b" / "llm_calls.jsonl")
    cl.activate(log)
    manager = LLMJournalManager(header={}, output_path=tmp_path / "b" / "j.jsonl")
    wrapped = manager.wrap("agent_a", _logged(failing))
    with pytest.raises(ValueError):
        wrapped("p1")
    manager.step_end(1)
    manager.close()
    cl.deactivate(log)

    resumed_log = cl.LLMCallLog(tmp_path / "b2" / "llm_calls.jsonl")
    cl.activate(resumed_log)
    resumed = LLMJournalManager(header={}, output_path=tmp_path / "b2" / "j.jsonl",
                                resume_from=tmp_path / "b" / "j.jsonl")
    with pytest.raises(ValueError, match="model down"):
        resumed.wrap("agent_a", _logged(_forbidden))("p1")
    (row,) = _lines(tmp_path / "b2" / "llm_calls.jsonl")
    assert row["replayed"] is True and row["error"] == "ValueError" and row["prompt"] == "p1"
    assert resumed_log.summary()["calls_with_error"] == log.summary()["calls_with_error"] == 1


def test_a_call_that_wrote_several_lines_replays_them_all(tmp_path):
    # A retried request (the backoff wrapper) writes one line per attempt.
    def retried(prompt):
        for attempt in (1, 2):
            with cl.call_context(attempt=attempt):
                cl.record_llm_call(prompt=prompt, reply=f"try {attempt}")
        return "try 2", LLMStats(retries=1, success=True)

    crashed, _ = _live_run(tmp_path, "b", [["p1"]], invoke=retried)
    (rec,) = [r for r in _lines(crashed / "j.jsonl") if r.get("type") == "call"]
    assert [e["reply"] for e in rec["call_log"]] == ["try 1", "try 2"]
    resumed, log = _resume(tmp_path, "b2", crashed / "j.jsonl", [["p1"]], invoke=_forbidden)
    rows = _lines(resumed / "llm_calls.jsonl")
    assert [(r["call_index"], r["attempt"], r["reply"], r["replayed"]) for r in rows] == \
        [(1, 1, "try 1", True), (2, 2, "try 2", True)]
    assert log.summary()["calls_replayed"] == 2


def test_replayed_calls_need_an_active_log_and_never_raise(tmp_path):
    cl.record_replayed_calls([{"reply": "x"}], "p")  # no active log: nothing happens
    log = cl.LLMCallLog(tmp_path / "llm_calls.jsonl")
    cl.activate(log)
    cl.record_replayed_calls(["not a dict"], "p")
    assert log.write_failures == 1 and "replayed record failed" in log.failure
    # A bad entry is refused before it takes a call_index: the next line is still number 1.
    cl.record_replayed_calls([{"kind": 7, "reply": "x"}], "p")
    assert log.write_failures == 2 and log.calls == 0
    cl.record_replayed_calls([{"kind": "decision", "reply": "x"}], "p")
    assert [r["call_index"] for r in _lines(tmp_path / "llm_calls.jsonl")] == [1]
