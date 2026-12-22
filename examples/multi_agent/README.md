# multi_agent/

Container directory for multi-agent WAGF experiments. Today it holds one
domain:

- **[flood/](flood/)** — the primary multi-agent water-sector reference
  implementation (institutional agents + households, Passaic River Basin
  study). Start with `flood/README.md` (Chinese: `flood/README_zh.md`).
  Run with `python examples/multi_agent/flood/run_unified_experiment.py --model gemma3:4b --mode random`.
  The survey-based inputs of this example are not distributed, so `--mode random`
  (synthetic households) is the way to run it here.

If a second multi-agent domain is added later, index it here the same
way rather than nesting it inside `flood/`.
