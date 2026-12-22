"""Command-line wiring for resuming a crashed run from its LLM-call journal.

``broker/utils/llm_journal.py`` does the replay itself: it records every
model call, and on resume it re-runs the experiment from step 1, answers the
steps that finished from the record and goes live at the first unfinished
step. This module holds the checks a runner script makes around it, before
any heavy setup, so every domain refuses a bad resume the same way:

1. :func:`resolve_resume_source` -- ``--resume-from`` names either the
   crashed run's journal file or its output folder.
2. :func:`read_resume_header` -- read the source journal's header (cheap: one
   line), refusing an empty or incompatible journal.
3. :func:`refuse_same_output_dir` -- a resumed run must write to a NEW
   folder. Opening the source journal for writing would destroy the record
   being replayed, and logs opened for appending would get a second copy of
   the replayed steps.
4. :func:`check_resume_identity` -- the source header's identifying settings
   must equal the current run's. A runner builds its current identifying
   dict from its own command-line settings and file hashes
   (:func:`file_sha256`), adds the code identity with
   :func:`add_git_identity` and the model identity (digest, Ollama server
   version) with :func:`add_model_identity`; it sets the same dict on the runner as
   ``runner._llm_journal_identifying_extra`` so the new journal's header
   records it too.

Every check raises :class:`ResumeError` (a ``ValueError``) with a message
that names the flag and the problem; a runner turns it into its own exit
(``SystemExit`` for a script, a CLI error for ``python -m broker.run``).

Nothing here knows any domain: which settings identify an experiment is the
runner's call, made by what it puts into the current identifying dict.
"""
from __future__ import annotations

import hashlib
import logging
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple

from .llm_journal import RESUME_PROVENANCE_KEY, check_identifying_config, read_journal_header

logger = logging.getLogger(__name__)

#: Wait before the second try at a model reading Ollama did not give.
_MODEL_STATE_RETRY_SECONDS = 0.5

#: The one name a runner writes its journal under, inside its output folder.
#: ``--resume-from <folder>`` looks for this file there.
JOURNAL_FILENAME = "llm_journal.jsonl"

#: Settings a resumed run may change without being a different experiment.
#: ``workers`` changes only how many agents are asked at once; the journal
#: matches a call by agent type and prompt hash within a step, not by order.
DEFAULT_ALLOWED_TO_DIFFER: Tuple[str, ...] = ("workers",)


class ResumeError(ValueError):
    """A resume request that must be refused before the run starts."""


def journal_path(output_dir) -> Path:
    """Where a run writes its journal: ``<output_dir>/llm_journal.jsonl``."""
    return Path(output_dir) / JOURNAL_FILENAME


def resolve_resume_source(raw, *, flag: str = "--resume-from") -> Path:
    """The source journal file for ``--resume-from <raw>``.

    ``raw`` is either the crashed run's journal file or its output folder;
    for a folder, the file is ``JOURNAL_FILENAME`` inside it (the one name a
    runner writes it under, for a fresh journaled run and for a resumed
    run's own new journal alike).
    """
    path = Path(raw)
    if path.is_dir():
        path = path / JOURNAL_FILENAME
    if not path.exists():
        raise ResumeError(f"{flag} {raw}: no journal file found at {path}")
    return path


def read_resume_header(path, *, raw=None, flag: str = "--resume-from") -> Dict[str, Any]:
    """The source journal's header (see ``llm_journal.read_journal_header``).

    ``raw`` is the value the user passed, used in the error message; it
    defaults to ``path``.
    """
    try:
        return read_journal_header(Path(path))
    except (OSError, ValueError) as exc:
        raise ResumeError(f"{flag} {raw if raw is not None else path}: {exc}") from exc


def refuse_same_output_dir(source_path, output_dir, *, flag: str = "--output") -> None:
    """Refuse when the new run's output folder is the source journal's folder.

    Call it before anything is written into ``output_dir``.
    ``LLMJournalManager`` refuses the same journal FILE too, but only when it
    opens the journal, deep inside the run's setup; by then other files may
    already be in the folder.
    """
    source_dir = Path(source_path).parent
    if source_dir.resolve() == Path(output_dir).resolve():
        raise ResumeError(
            f"{flag} {output_dir} is the SAME directory as the "
            f"source run being resumed from "
            f"({source_dir}). A resumed run must write "
            f"to a NEW directory; pass a different {flag}."
        )


def file_sha256(path) -> str:
    """sha256 of a file's bytes, so an in-place edit under an unchanged path
    counts as a different input."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def text_sha256(text: str) -> str:
    """sha256 of a text's UTF-8 bytes."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def git_state_at_launch(cwd: Optional[str] = None) -> Tuple[str, Optional[bool], Optional[str]]:
    """``(commit, dirty, diff_sha256)`` of the git checkout at ``cwd``
    (default: the current directory).

    ``dirty`` uses ``git status --porcelain --untracked-files=no``: an
    UNTRACKED file (such as the crashed run's own output, when the output
    folder sits inside the checkout) must never flip it; otherwise a run
    from a clean tree could never be resumed once its own crash output
    exists. ``diff_sha256`` is the sha256 of ``git diff HEAD`` (tracked,
    uncommitted changes only; the empty string's hash when the tree is
    clean): ``dirty`` alone cannot tell two DIFFERENT sets of uncommitted
    edits apart, so a resume compares ``diff_sha256``; ``dirty`` is kept for
    a person reading the header.

    Returns ``("unavailable", None, None)`` when git cannot answer (not a
    checkout, no git binary); never raises.
    """
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], stderr=subprocess.DEVNULL, cwd=cwd,
        ).decode().strip()
        dirty = len(subprocess.check_output(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            stderr=subprocess.DEVNULL, cwd=cwd,
        ).decode().strip()) > 0
        diff_bytes = subprocess.check_output(
            ["git", "diff", "HEAD"], stderr=subprocess.DEVNULL, cwd=cwd,
        )
        return commit, dirty, hashlib.sha256(diff_bytes).hexdigest()
    except Exception:
        return "unavailable", None, None


def add_git_identity(config: Dict[str, Any], *, git_state=None) -> Dict[str, Any]:
    """Add ``git_commit`` / ``git_dirty`` / ``git_diff_sha256`` to ``config``
    (in place) and return it. ``git_state`` is a ``git_state_at_launch()``
    result; it is computed when not given."""
    commit, dirty, diff_sha256 = git_state if git_state is not None else git_state_at_launch()
    config["git_commit"] = commit
    config["git_dirty"] = dirty
    config["git_diff_sha256"] = diff_sha256
    return config


def model_state_at_launch(model: Any) -> Tuple[Optional[str], Optional[str]]:
    """``(model digest, Ollama server version)`` for ``model`` now.

    The same readings the finished run's manifest records
    (``broker/utils/run_environment.py (model_identity, ollama_server_version)``).
    A crashed run leaves no manifest, so its journal header is the only place
    they are kept. Both are None for a mock or cloud model, and either is None
    when Ollama cannot answer, which a resume then refuses as a difference
    (start the Ollama server before resuming). A missing reading is tried
    once more after a short wait, so a busy server is not taken for an
    absent one. Never raises.
    """
    try:
        from .llm_utils import get_ollama_base_url, is_cloud_provider_model, is_mock_model
        from .run_environment import model_identity, ollama_server_version
        if not isinstance(model, str) or is_mock_model(model) or is_cloud_provider_model(model):
            return None, None
    except Exception:  # noqa: BLE001 - a missing reading is refused by the comparison
        return None, None
    digest = version = None
    for attempt in range(2):
        if attempt:
            time.sleep(_MODEL_STATE_RETRY_SECONDS)
        try:
            if digest is None:
                digest = model_identity(model, refresh=True).get("digest")
            if version is None:
                version = ollama_server_version(get_ollama_base_url()).get("version")
        except Exception:  # noqa: BLE001 - a missing reading is refused by the comparison
            pass
        if digest is not None and version is not None:
            break
    if digest is None or version is None:
        logger.warning(
            "Could not read the model digest / Ollama server version for %r "
            "(digest=%r, version=%r); a resume of this run will be refused "
            "unless the same reading is missing then.", model, digest, version)
    return digest, version


def add_agent_model_identity(config: Dict[str, Any], effective_models: Dict[str, Any],
                             default_model: Any, *, read_state=None) -> Dict[str, Any]:
    """Add ``agent_model_identity`` to ``config`` (in place) and return it.

    ``effective_models`` maps each active agent type to the model its calls
    go to: an ``llm_params.model`` override, or the run's own model. For each
    type whose model is not ``default_model`` it records that model and its
    digest, so a re-pulled override model is refused like the run's own
    model (:func:`add_model_identity`). None when no type overrides it.
    ``read_state`` (default :func:`model_state_at_launch`) is asked once per
    model.
    """
    read = read_state or model_state_at_launch
    digests: Dict[Any, Any] = {}
    entries: Dict[str, Any] = {}
    for agent_type in sorted(effective_models):
        model = effective_models[agent_type]
        if model == default_model:
            continue
        if model not in digests:
            digests[model] = read(model)[0]
        entries[agent_type] = {"model": model, "model_digest": digests[model]}
    config["agent_model_identity"] = entries or None
    return config


def add_model_identity(config: Dict[str, Any], model: Any, *, model_state=None) -> Dict[str, Any]:
    """Add ``model_digest`` / ``ollama_server_version`` to ``config`` (in place)
    and return it. ``model_state`` is a ``model_state_at_launch()`` result; it
    is read when not given. A re-pulled model under the same tag, or an
    updated Ollama, between the crash and the resume is then refused, so a
    run is never made by two models."""
    digest, version = model_state if model_state is not None else model_state_at_launch(model)
    config["model_digest"] = digest
    config["ollama_server_version"] = version
    return config


def check_resume_identity(
    source_header: Dict[str, Any],
    current_identifying: Dict[str, Any],
    *,
    allowed_to_differ: Iterable[str] = DEFAULT_ALLOWED_TO_DIFFER,
) -> None:
    """Refuse the resume when an identifying setting differs.

    Compares every key of the source header against the current identifying
    dict, except :data:`~broker.utils.llm_journal.RESUME_PROVENANCE_KEY`
    (always allowed: it says how the source journal itself came to exist, so
    a once-resumed run can be resumed again) and ``allowed_to_differ``. A key
    the header has and the current dict lacks counts as a difference, so the
    current dict must cover every key the runner records in the header.
    """
    allowed = (RESUME_PROVENANCE_KEY, *allowed_to_differ)
    try:
        check_identifying_config(source_header, current_identifying, allowed_to_differ=allowed)
    except ValueError as exc:
        raise ResumeError(str(exc)) from exc
