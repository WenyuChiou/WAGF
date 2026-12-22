"""The share check (reproduction/check_share.py), on run folders generated at test time.

Anything that looks like a drive path, user folder or key is assembled in code, never
stored in the repo.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
KIT = ROOT / "reproduction"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cs = _load("check_share", KIT / "check_share.py")

BS = chr(92)  # backslash: kept out of string literals so no path-looking text sits in this file
FAKE_DRIVE = "Q" + ":" + BS + "fixture"  # a synthetic drive path, built here, not stored


def _run_folder(tmp_path: Path, name: str = "Run_1") -> Path:
    d = tmp_path / name
    d.mkdir()
    (d / "reproducibility_manifest.json").write_text(json.dumps({"seed": 1, "model": "m"}), encoding="utf-8")
    (d / "config_snapshot.yaml").write_text("global_config:\n  llm:\n    provider: ollama\n    api_key: ${PROVIDER_KEY}\n", encoding="utf-8")
    (d / "simulation_log.csv").write_text("year,agent\n1,A\n", encoding="utf-8")
    return d


def test_share_check_passes_a_clean_folder(tmp_path, capsys):
    d = _run_folder(tmp_path)
    assert cs.main([str(d)]) == 0
    assert "0 finding(s)" in capsys.readouterr().out


def test_share_check_catches_a_drive_letter_a_user_folder_and_a_key_without_printing_them(tmp_path, capsys):
    planted_drive = "Z" + ":" + BS + "somewhere"
    planted_user = BS + "Users" + BS + "somebody"
    planted_key = "sk-" + "FIXTURE" * 5
    d = _run_folder(tmp_path)
    (d / "reproducibility_manifest.json").write_text(
        json.dumps({"agent_types_config": planted_drive + planted_user}), encoding="utf-8")
    (d / "config_snapshot.yaml").write_text(f"global_config:\n  llm:\n    api_key: {planted_key}\n", encoding="utf-8")
    (d / "simulation_log.csv").write_text("year,note\n1," + "/" + "home" + "/somebody/x\n", encoding="utf-8")
    assert cs.main([str(d)]) == 1
    out = capsys.readouterr().out
    assert "reproducibility_manifest.json: drive_letter x1 in field agent_types_config" in out
    assert "reproducibility_manifest.json: user_folder x1 in field agent_types_config" in out
    assert "config_snapshot.yaml: literal_key x1 in field global_config.llm.api_key" in out
    assert "simulation_log.csv: user_folder x1" in out
    for secret in (planted_drive, planted_user, planted_key, "somebody", "somewhere", "FIXTURE"):
        assert secret not in out


def test_share_check_flags_a_literal_value_under_a_key_name_but_not_an_environment_reference(tmp_path, capsys):
    d = _run_folder(tmp_path)
    (d / "config_snapshot.yaml").write_text("llm:\n  api_key: not-a-real-key-shape\n", encoding="utf-8")
    assert cs.main([str(d)]) == 1
    assert "literal_key x1 in field llm.api_key" in capsys.readouterr().out
    (d / "config_snapshot.yaml").write_text("llm:\n  api_key: ${SOME_ENV}\n  max_tokens: 100\n", encoding="utf-8")
    assert cs.main([str(d)]) == 0


def test_share_check_flags_files_off_the_allowlist_and_an_email(tmp_path, capsys):
    d = _run_folder(tmp_path)
    (d / "run.log").write_text("fine\n", encoding="utf-8")
    assert cs.main([str(d)]) == 1
    assert "run.log: not_allowed x1" in capsys.readouterr().out
    assert cs.main(["--scan-only", str(d)]) == 0
    (d / "run.log").write_text("contact " + "someone" + "@" + "example.invalid\n", encoding="utf-8")
    assert cs.main(["--scan-only", str(d)]) == 1
    out = capsys.readouterr().out
    assert "run.log: email x1" in out and "someone" not in out


def test_share_stage_blanks_paths_keeps_the_repo_relative_tail_and_leaves_a_clean_copy(tmp_path, capsys):
    d = _run_folder(tmp_path)
    cfg = FAKE_DRIVE + BS + "wt" + BS + "examples" + BS + "single_agent" + BS + "agent_types.yaml"
    (d / "reproducibility_manifest.json").write_text(json.dumps({"agent_types_config": cfg, "python": FAKE_DRIVE + BS + "py.exe"}), encoding="utf-8")
    (d / "launch_command.txt").write_text(f"cwd: {FAKE_DRIVE}{BS}wt\n{FAKE_DRIVE}{BS}py.exe run.py --seed 1\n", encoding="utf-8")
    (d / "run.log").write_text("log\n", encoding="utf-8")
    out_dir = tmp_path / "staged"
    assert cs.main(["--stage", str(out_dir), str(d)]) == 0
    staged = out_dir / d.name
    assert not (staged / "run.log").exists()  # not allowlisted: not copied
    m = json.loads((staged / "reproducibility_manifest.json").read_text(encoding="utf-8"))
    assert m["agent_types_config"] == "examples/single_agent/agent_types.yaml"
    assert m["python"] == "<path removed>"
    assert "--seed 1" in (staged / "launch_command.txt").read_text(encoding="utf-8")


def _make_dir_link(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=True)
        return
    except (OSError, NotImplementedError):
        pass
    if os.name == "nt":
        try:
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
            return
        except (ImportError, AttributeError, OSError):
            pass
    pytest.skip("cannot make a directory link here")


def test_share_check_and_stage_never_follow_a_link_out_of_the_folder(tmp_path, capsys):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "leak_governance_audit.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    d = _run_folder(tmp_path)
    _make_dir_link(d / "sub", outside)
    assert cs.main([str(d)]) == 1
    out = capsys.readouterr().out
    assert "  sub: link x1" in out and "leak_governance_audit" not in out
    dest = tmp_path / "staged"
    assert cs.main(["--stage", str(dest), str(d)]) == 1
    assert "  sub: link x1" in capsys.readouterr().out
    assert not (dest / d.name / "sub").exists()
    assert (dest / d.name / "reproducibility_manifest.json").is_file()


def test_share_allowlist_matches_the_top_of_the_run_folder_only_and_case_sensitively(tmp_path, capsys):
    pats = cs.load_allowlist(KIT / "share_allowlist.txt")
    assert cs.is_allowed("household_governance_audit.csv", pats)
    assert not cs.is_allowed("sub/household_governance_audit.csv", pats)
    assert not cs.is_allowed("REPRODUCIBILITY_MANIFEST.JSON", pats)
    d = _run_folder(tmp_path)
    (d / "sub").mkdir()
    (d / "sub" / "x_governance_audit.csv").write_text("a\n1\n", encoding="utf-8")
    assert cs.main([str(d)]) == 1
    assert "sub/x_governance_audit.csv: not_allowed x1" in capsys.readouterr().out


def test_stage_refuses_to_overwrite_or_overlap_a_run_folder(tmp_path, capsys):
    d = _run_folder(tmp_path)
    (d / "reproducibility_manifest.json").write_text(json.dumps({"python": FAKE_DRIVE + BS + "py.exe"}), encoding="utf-8")
    before = {f.name: f.read_bytes() for f in d.iterdir()}
    assert cs.main(["--stage", str(tmp_path), str(d)]) == 2       # the destination holds the run folder
    assert cs.main(["--stage", str(d / "out"), str(d)]) == 2      # the target would sit inside it
    assert {f.name: f.read_bytes() for f in d.iterdir()} == before
    dest = tmp_path / "staged"
    assert cs.main(["--stage", str(dest), str(d)]) == 0
    assert cs.main(["--stage", str(dest), str(d)]) == 2           # the target exists now
    assert "nothing was copied" in capsys.readouterr().err


def test_stage_names_same_named_run_folders_apart(tmp_path, capsys):
    results = tmp_path / "results"
    srcs = []
    for set_ in ("disabled", "silent", "strict"):
        (results / f"JOH_{set_}").mkdir(parents=True)
        srcs.append(_run_folder(results / f"JOH_{set_}", "Run_42"))
    want = ["JOH_disabled__Run_42", "JOH_silent__Run_42", "JOH_strict__Run_42"]
    assert cs.main(["--stage", str(tmp_path / "s1"), *map(str, srcs)]) == 0
    assert sorted(x.name for x in (tmp_path / "s1").iterdir()) == want
    assert cs.main(["--stage", str(tmp_path / "s2"), str(results)]) == 0  # found by walking the parent
    assert sorted(x.name for x in (tmp_path / "s2").iterdir()) == want


def test_share_check_reports_a_file_that_does_not_parse(tmp_path, capsys):
    d = _run_folder(tmp_path)
    (d / "config_snapshot.yaml").write_text("llm:\n  api_key: plainliteralvalue\n  hook: !!python/name:os.system\n",
                                            encoding="utf-8")
    assert cs.main([str(d)]) == 1
    out = capsys.readouterr().out
    assert "config_snapshot.yaml: parse_error x1" in out and "plainliteral" not in out
    (d / "config_snapshot.yaml").write_text("seed: 1\n", encoding="utf-8")
    (d / "reproducibility_manifest.json").write_text("{not json", encoding="utf-8")
    assert cs.main([str(d)]) == 1
    assert "reproducibility_manifest.json: parse_error x1" in capsys.readouterr().out


def test_share_check_reads_utf16_and_reports_binary_files_as_not_scanned(tmp_path, capsys):
    d = _run_folder(tmp_path)
    planted = FAKE_DRIVE + BS + "Users" + BS + "somebody" + BS + "x"
    (d / "simulation_log.csv").write_bytes(("year,note\n1," + planted + "\n").encode("utf-16"))
    assert cs.main([str(d)]) == 1
    out = capsys.readouterr().out
    assert "simulation_log.csv: drive_letter x1" in out and "simulation_log.csv: user_folder x1" in out
    dest = tmp_path / "staged"
    assert cs.main(["--stage", str(dest), str(d)]) == 0
    staged = (dest / d.name / "simulation_log.csv").read_bytes()
    assert staged.startswith((b"\xff\xfe", b"\xfe\xff"))
    assert "somebody" not in staged.decode("utf-16") and "<path removed>" in staged.decode("utf-16")
    (d / "cache.pkl").write_bytes(b"\x80\x04" + planted.encode("utf-8"))
    (d / "blob.bin").write_bytes(bytes(range(256)) * 4)
    assert cs.main(["--scan-only", str(d)]) == 1
    out = capsys.readouterr().out
    assert "cache.pkl: not_scanned x1" in out and "blob.bin: not_scanned x1" in out


@pytest.mark.parametrize("planted,cat", [
    (BS * 2 + "fileserver" + BS + "share" + BS + "somebody", "unc_path"),
    (BS + "home" + BS + "somebody" + BS + "x", "user_folder"),
    (BS + "users" + BS + "somebody" + BS + "x", "user_folder"),
    ("~/" + "somebody", "user_folder"),
    ("~" + BS + "somebody", "user_folder"),
    ("Q%3A%5C" + "somebody", "encoded_path"),
    ("%2F" + "Users%2F" + "somebody", "encoded_path"),
])
def test_share_check_finds_and_stage_blanks_other_path_forms(tmp_path, capsys, planted, cat):
    d = _run_folder(tmp_path)
    (d / "simulation_log.csv").write_text("year,note\n1," + planted + " end\n", encoding="utf-8")
    assert cs.main([str(d)]) == 1
    out = capsys.readouterr().out
    assert f"simulation_log.csv: {cat} x1" in out and "somebody" not in out
    dest = tmp_path / "staged"
    assert cs.main(["--stage", str(dest), str(d)]) == 0, capsys.readouterr().out
    text = (dest / d.name / "simulation_log.csv").read_text(encoding="utf-8")
    assert "somebody" not in text and " end" in text


def test_share_check_leaves_relative_paths_in_json_alone(tmp_path, capsys):
    d = _run_folder(tmp_path)
    rel = "config" + BS + "prompts" + BS + "household.txt"
    (d / "reproducibility_manifest.json").write_text(json.dumps({"prompt": rel, "glob": "a" + BS + "w" + BS + "s"}),
                                                     encoding="utf-8")
    assert cs.main([str(d)]) == 0, capsys.readouterr().out


def test_stage_blanks_a_user_folder_name_with_a_space(tmp_path):
    d = _run_folder(tmp_path)
    users = FAKE_DRIVE + BS + "Users" + BS + "First Last"
    (d / "launch_command.txt").write_text(
        "cwd: " + users + "\n" + users + BS + "My Project" + BS + "run.py --seed 1\n", encoding="utf-8")
    dest = tmp_path / "staged"
    assert cs.main(["--stage", str(dest), str(d)]) == 0
    text = (dest / d.name / "launch_command.txt").read_text(encoding="utf-8")
    for word in ("First", "Last", "Project", "fixture"):
        assert word not in text
    assert "--seed 1" in text


@pytest.mark.parametrize("value", ["hf_" + "A" * 34, "github_pat_" + "A" * 30, "AKIA" + "A" * 16,
                                   "gsk_" + "A" * 30, "xoxb-" + "1" * 12])
def test_share_check_finds_more_key_shapes(tmp_path, capsys, value):
    d = _run_folder(tmp_path)
    (d / "simulation_log.csv").write_text("year,note\n1," + value + "\n", encoding="utf-8")
    assert cs.main([str(d)]) == 1
    out = capsys.readouterr().out
    assert "simulation_log.csv: literal_key x1" in out and value not in out


def test_share_check_flags_key_named_fields_and_keeps_similar_names_apart(tmp_path, capsys):
    d = _run_folder(tmp_path)
    shaped = "sk-" + "FIXTURE" * 5
    (d / "config_snapshot.yaml").write_text(
        "llm:\n  api_key_2: " + shaped + "\n  api_key: plainliteral\n  hf_token: " + "abcdEFGH" + "1234" * 3 + "\n"
        "  private_key: abc\n  credential: abc\n  password: 123456\n  max_tokens: 100\n  token_limit: 5\n"
        "  provider: ollama\n  recall_skip_key: skip\n  fields:\n    - key: decision\n", encoding="utf-8")
    assert cs.main([str(d)]) == 1
    lines = capsys.readouterr().out.splitlines()
    for f in ("api_key_2", "api_key", "hf_token", "private_key", "credential", "password"):
        assert f"  config_snapshot.yaml: literal_key x1 in field llm.{f}" in lines, f
    for n in ("max_tokens", "token_limit", "provider", "recall_skip_key", "fields[].key"):
        assert not any(n in line for line in lines), n


def test_share_check_hides_a_field_name_that_looks_like_a_path(tmp_path, capsys):
    d = _run_folder(tmp_path)
    key = FAKE_DRIVE + BS + "Users" + BS + "somebody"
    (d / "reproducibility_manifest.json").write_text(json.dumps({key: key}), encoding="utf-8")
    assert cs.main([str(d)]) == 1
    out = capsys.readouterr().out
    assert "in field <field name hidden>" in out
    assert "somebody" not in out and "fixture" not in out


@pytest.mark.parametrize("encoding", ["utf-32", "utf-32-le", "utf-32-be"])
def test_share_check_fails_closed_on_utf32(tmp_path, capsys, encoding):
    """UTF-32 is not decoded: the file must be reported, never passed as clean."""
    d = _run_folder(tmp_path)
    planted = FAKE_DRIVE + BS + "Users" + BS + "somebody" + BS + "x"
    (d / "simulation_log.csv").write_bytes(("year,note\n1," + planted + "\n").encode(encoding))
    assert cs.main([str(d)]) == 1
    assert "simulation_log.csv: not_scanned x1" in capsys.readouterr().out
    assert cs.main(["--stage", str(tmp_path / "staged"), str(d)]) == 1  # the copy fails the check too


def test_share_check_reports_a_path_written_as_json_escapes(tmp_path, capsys):
    d = _run_folder(tmp_path)
    planted = FAKE_DRIVE + BS + "Users" + BS + "somebody" + BS + "x"
    escaped = "".join(f"\\u{ord(c):04x}" for c in planted)
    (d / "reproducibility_manifest.json").write_text('{"python": "' + escaped + '"}', encoding="utf-8")
    assert cs.main([str(d)]) == 1
    out = capsys.readouterr().out
    assert "reproducibility_manifest.json: drive_letter x1 in field python" in out
    assert cs.main(["--stage", str(tmp_path / "staged"), str(d)]) == 1  # not blanked in the copy, so the copy fails


@pytest.mark.parametrize("tail,hidden", [
    (BS + "Users" + BS + "First O'Last" + BS + "x", ("First", "Last")),
    (BS + "Users" + BS + "somebody" + BS + "OneDrive - Some Org" + BS + "Desktop" + BS + "x", ("somebody", "Some", "Org")),
])
def test_stage_blanks_an_apostrophe_name_and_a_work_onedrive_folder(tmp_path, tail, hidden):
    d = _run_folder(tmp_path)
    (d / "launch_command.txt").write_text("cwd: " + FAKE_DRIVE + tail + "\n" + FAKE_DRIVE + tail + " --seed 1\n",
                                          encoding="utf-8")
    dest = tmp_path / "staged"
    assert cs.main(["--stage", str(dest), str(d)]) == 0
    text = (dest / d.name / "launch_command.txt").read_text(encoding="utf-8")
    for word in hidden:
        assert word not in text, word
    assert "--seed 1" in text


def test_stage_names_differ_without_letter_case(tmp_path):
    srcs = []
    for parent, name in (("x", "Run_42"), ("y", "run_42")):
        (tmp_path / parent).mkdir()
        srcs.append(_run_folder(tmp_path / parent, name))
    dest = tmp_path / "staged"
    assert cs.main(["--stage", str(dest), *map(str, srcs)]) == 0
    assert len(list(dest.iterdir())) == 2


def test_unique_names_never_hold_a_drive_or_root():
    names = cs.unique_names([("C:" + BS, "x", "Run_1"), ("D:" + BS, "x", "Run_1"), ("/", "y", "Run_1")])
    assert len({n.casefold() for n in names}) == 3
    assert not any(":" in n or BS in n or "/" in n for n in names)


def test_share_allowlist_leaves_out_the_files_that_hold_paths_and_raw_traces():
    pats = cs.load_allowlist(KIT / "share_allowlist.txt")
    for rel in ("reproducibility_manifest.json", "config_snapshot.yaml", "launch_command.txt", "household_governance_audit.csv"):
        assert cs.is_allowed(rel, pats), rel
    for rel in ("run.log", "llm_journal.jsonl", "run_metadata.json", "raw/household_traces.jsonl", "adaptation_cumulative_state.png"):
        assert not cs.is_allowed(rel, pats), rel
