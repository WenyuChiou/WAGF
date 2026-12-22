"""check_share.py --stage records each staged file's sha256 (staged_files.json).

Anything that looks like a drive path or user folder is assembled in code, never stored.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KIT = ROOT / "reproduction"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cs = _load("check_share", KIT / "check_share.py")

BS = chr(92)  # backslash, kept out of literals
FAKE_DRIVE = "Q" + ":" + BS + "fixture"
USER_DIR = BS + "Users" + BS + "somebody"
PROMPT = "examples/irrigation_abm/config/prompts/farmer.txt"


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _win(rel: str) -> str:
    """An absolute Windows path to a repo file, as a run on the author's machine records it."""
    return FAKE_DRIVE + USER_DIR + BS + "wt" + BS + rel.replace("/", BS)


def _run_folder(tmp_path: Path, name: str = "Run_42") -> Path:
    d = tmp_path / "src" / name
    d.mkdir(parents=True)
    (d / "reproducibility_manifest.json").write_text(json.dumps({"seed": 42}), encoding="utf-8")
    (d / "resolved_agent_types.yaml").write_text(
        f"irrigation_farmer:\n  prompt_template_file: {_win(PROMPT)}\n", encoding="utf-8")
    (d / "config_snapshot.yaml").write_text(
        f"irrigation_farmer:\n  prompt_template_file: {_win(PROMPT)}\n", encoding="utf-8")
    (d / "simulation_log.csv").write_text("year,agent\n1,A\n", encoding="utf-8")
    return d


def _record(staged: Path) -> dict[str, dict]:
    data = json.loads((staged / cs.STAGE_RECORD).read_text(encoding="utf-8"))
    assert data["version"] == 1
    return {e["file"]: e for e in data["files"]}


def test_share_check_flags_absolute_paths_in_the_resolved_config_and_the_snapshot(tmp_path, capsys):
    d = _run_folder(tmp_path)
    assert cs.main([str(d)]) == 1
    out = capsys.readouterr().out
    assert "resolved_agent_types.yaml: drive_letter x1 in field irrigation_farmer.prompt_template_file" in out
    assert "config_snapshot.yaml: drive_letter x1 in field irrigation_farmer.prompt_template_file" in out
    assert "user_folder" in out
    assert "somebody" not in out and FAKE_DRIVE not in out


def test_stage_records_original_hashes_and_names_the_blanked_files(tmp_path, capsys):
    d = _run_folder(tmp_path)
    dest = tmp_path / "staged"
    assert cs.main(["--stage", str(dest), str(d)]) == 0
    out = capsys.readouterr().out
    assert ("staged 4 files: Run_42; blanked bytes in 2: config_snapshot.yaml, resolved_agent_types.yaml "
            "(original sha256 of every file in staged_files.json)") in out
    assert "OK     Run_42" in out  # the copy, record included, passes the share check
    staged = dest / "Run_42"
    rec = _record(staged)
    assert set(rec) == {"reproducibility_manifest.json", "resolved_agent_types.yaml", "config_snapshot.yaml",
                        "simulation_log.csv"}  # the record does not list itself
    for name, entry in rec.items():
        assert entry["sha256_original"] == _sha((d / name).read_bytes())
        assert entry["sha256_staged"] == _sha((staged / name).read_bytes())
        assert entry["blanked"] is (entry["sha256_original"] != entry["sha256_staged"])
    assert rec["resolved_agent_types.yaml"]["blanked"] and not rec["simulation_log.csv"]["blanked"]
    assert PROMPT in (staged / "resolved_agent_types.yaml").read_text(encoding="utf-8")  # repo tail kept


def test_staging_a_staged_copy_keeps_the_first_originals(tmp_path, capsys):
    d = _run_folder(tmp_path)
    first, second = tmp_path / "s1", tmp_path / "s2"
    assert cs.main(["--stage", str(first), str(d)]) == 0
    assert cs.main(["--stage", str(second), str(first / "Run_42")]) == 0
    assert "blanked bytes in 2: config_snapshot.yaml, resolved_agent_types.yaml" in capsys.readouterr().out
    rec = _record(second / "Run_42")
    assert rec["resolved_agent_types.yaml"]["sha256_original"] == _sha((d / "resolved_agent_types.yaml").read_bytes())
    assert rec["resolved_agent_types.yaml"]["blanked"] is True
