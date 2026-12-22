# Resuming a crashed run

A long run against a real model can stop partway: a closed console window, a
reboot, a power cut. Without a checkpoint every finished year is lost. WAGF's
crash-resume does not save the simulation's state. It records every model
answer in a journal (`llm_journal.jsonl` in the run's output folder). To
resume, WAGF runs the experiment again from year 1: the years that finished
are answered from the journal, with no model calls, so the world, memory and
governance state are rebuilt by the same code that built them the first time.
At the first unfinished year the run goes live against the model again.

The journal itself is `broker/utils/llm_journal.py (LLMJournalManager)`; the
checks a runner makes around it are `broker/utils/run_resume.py`.

## With `python -m broker.run`

Every case run through `python -m broker.run`, including every domain made by
`python -m broker.tools.scaffold_domain`, has two flags:

- `--llm-journal` records the journal. A scaffolded domain turns it on in its
  YAML (`global_config.run.llm_journal: true`); `--no-llm-journal` turns it
  off for one run.
- `--resume-from <crashed output folder>` resumes. It also accepts the
  journal file itself, and keeps journaling on, so a resumed run can be
  resumed again.

```bash
# The run, journaled:
python -m broker.run <case>/config/agent_types.yaml --model gemma3:4b --years 15 --output results/run1

# It stopped in year 11. The same command, a NEW --output, and --resume-from:
python -m broker.run <case>/config/agent_types.yaml --model gemma3:4b --years 15 \
    --output results/run1_resumed --resume-from results/run1
```

The resumed run's `reproducibility_manifest.json` records `replayed_steps`
(the years answered from the journal), `replayed_calls` and
`source_journal_sha256`; `broker_run.json` records `resume_from`. Its
`llm_calls.jsonl` holds every call of the run: the replayed calls' lines are
copied from the journal, marked `"replayed": true`, and counted in
`llm_call_log.calls_replayed`. So the resumed folder's records are complete
on their own.

## What is refused before the run starts

`broker.run` stops with exit 2, before anything is written to the new output
folder, when:

- there is no journal at the `--resume-from` path, or its first line is not a
  journal header of the current format;
- `--output` is the crashed run's own folder (a resumed run always writes to a
  new folder and never changes the crashed run's files);
- any identifying setting differs from the crashed run's: the model, seed,
  years, governance profile, agent count or population, thinking mode, or slot
  specs; the content (sha256) of the agent-types YAML, the skill registry,
  each prompt template, each loaded slot file or each population table; the
  model digest (of `--model`, and of each agent type whose
  `llm_params.model` overrides it) or the Ollama server version (a model pulled again under the
  same tag, or an updated Ollama, would make one run with two models; start
  the Ollama server before resuming, since a reading it cannot give counts
  as a difference); the git commit, or the uncommitted changes
  (`git diff HEAD`, hashed). An untracked file, such as the crashed run's
  own output, never counts.

`--workers` may differ: within a year the journal matches a call by agent type
and prompt, not by order.

Not compared: code that a slot file imports is covered only through the git
diff, so a case kept outside the git checkout should keep its code in the
slot files.

A resumed run whose `llm_calls.jsonl` lacks some replayed calls (resumed
from a journal written before WAGF kept their lines) is not
`submission_ready`: the manifest's `replayed_calls_without_call_log` says
how many, and their lines are only in the crashed run's folder.

## What a divergence means

During the replayed years every model call must match a recorded one (same
agent type, same prompt). If the rebuilt run asks something the journal has
no record of, or asks more or fewer times than the crashed run did, the run
stops with `JournalReplayDivergence` rather than ask the model. The resume can
then no longer be shown to rebuild the same state; start a fresh run instead.

## In a case's own runner script

A case with its own runner script calls the same checks. In order: resolve
and read the source before any setup, refuse the same output folder before
writing into it, compare the identifying settings, then turn the journal on.

```python
from broker.utils.run_resume import (
    ResumeError, add_git_identity, add_model_identity, check_resume_identity, file_sha256,
    journal_path, read_resume_header, refuse_same_output_dir, resolve_resume_source,
)

try:
    source = resolve_resume_source(args.resume_from)
    header = read_resume_header(source, raw=args.resume_from)
    refuse_same_output_dir(source, output_dir)
    identifying = add_git_identity(add_model_identity({
        # the keys ExperimentRunner records in every journal header:
        "model": args.model, "seed": args.seed, "memory_seed": memory_seed,
        "governance_profile": args.governance, "num_years": args.years, "num_steps": None,
        # plus every setting or file that changes what an agent is asked:
        "config_sha256": file_sha256(config_path),
    }, args.model))
    check_resume_identity(header, identifying)
except ResumeError as exc:
    raise SystemExit(str(exc))

builder.with_llm_journal(str(journal_path(output_dir)))
builder.with_resume_journal(str(source))
runner = builder.build()
runner._llm_journal_identifying_extra = identifying  # recorded in the new journal's header
```

A runner whose agent types may set `llm_params.model` also calls
`add_agent_model_identity(identifying, {t: effective_agent_model(config, t, args.model) for t in agent_types}, args.model)`
(`broker/core/experiment_runner.py (effective_agent_model)`), so each
override model's digest is compared too; `python -m broker.run` does this.

The identifying dict must hold every key `ExperimentRunner` records in the
header (`broker/core/experiment_runner.py (ExperimentRunner._build_llm_journal_manager)`),
except `workers`; a key the header has and the dict lacks is refused as a
difference. The irrigation runner is a worked example:
`examples/irrigation_abm/run_experiment.py (_irrigation_identifying_config)`,
and its README section "Resuming a crashed run" describes its flags.

Not wired yet: the flood runner (`examples/single_agent/run_flood.py`) and the
multi-agent flood runner (`examples/multi_agent/flood/run_unified_experiment.py`)
have no `--resume-from`.
