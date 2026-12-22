"""
WAGF Quickstart Tier 2 — Governance in Action
===============================================
Demonstrates how governance rules validate LLM decisions:
  1. Agent proposes "take_action" -> APPROVED (first time)
  2. State changes: protected = True
  3. Agent proposes "take_action" again -> BLOCKED by "already_protected" rule
  4. Governance retry: LLM retries and picks "do_nothing" -> APPROVED

No Ollama required (uses mock LLM with state-aware responses).

Usage:
  python examples/quickstart/02_governance.py --output .tmp/quickstart-gov
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from broker.utils.retry_prompt import PLAIN_RETRY_HEADER
from broker.core.experiment import ExperimentBuilder
from broker.components.memory.engine import WindowMemoryEngine
from broker.interfaces.skill_types import ExecutionResult
from broker.agents import BaseAgent, AgentConfig
from broker.agents.base import StateParam, Skill

# --- 0. CLI args ---
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument(
    "--output",
    default=None,
    help="Results directory (default: examples/quickstart/results). Pass a fresh "
         "directory (e.g. .tmp/quickstart-gov) to re-run without removing old outputs.",
)
args = parser.parse_args()

# --- 1. Agent with "protected" and "wealth" state ---
agent_cfg = AgentConfig(
    name="Agent_1",
    agent_type="simple_agent",
    state_params=[
        StateParam("protected", (0, 1), 0.0, "Whether agent is protected"),
        StateParam("wealth", (0, 200), 100.0, "Agent wealth"),
    ],
    objectives=[],
    constraints=[],
    skills=[
        Skill("take_action", "Take protective action", "protected", "increase"),
        Skill("do_nothing", "Wait and observe", None, "none"),
    ],
)
agents = {"Agent_1": BaseAgent(agent_cfg)}

# --- 2. Simulation that applies state changes ---
class GovernanceDemo:
    def __init__(self, agents):
        self.year = 0
        self.agents = agents

    def advance_year(self):
        self.year += 1
        return {
            "current_year": self.year,
            "situation": f"Year {self.year}: hazard warning active!",
            "hazard_warning": True,
        }

    def execute_skill(self, approved_skill):
        agent = self.agents.get(approved_skill.agent_id)
        if not agent:
            return ExecutionResult(success=False, error="Agent not found")
        if approved_skill.skill_name == "take_action":
            agent.dynamic_state["protected"] = True
            agent.dynamic_state["wealth"] -= 20
            return ExecutionResult(success=True, state_changes={"protected": True, "wealth": -20})
        return ExecutionResult(success=True, state_changes={})

# --- 3. Mock LLM: always proposes take_action (governance will block if invalid) ---
# NOTE: Responses MUST be valid JSON — the adapter parses with json.loads()
TAKE_ACTION = '{"decision": "take_action"}'
DO_NOTHING = '{"decision": "do_nothing"}'

call_count = 0
def mock_llm(prompt: str) -> str:
    global call_count
    call_count += 1
    # After a governance block, the prompt contains "BLOCKED" — switch to do_nothing
    if prompt.startswith(PLAIN_RETRY_HEADER):
        return DO_NOTHING
    return TAKE_ACTION

# --- 4. Build and run ---
script_dir = Path(__file__).resolve().parent
if args.output:
    output_dir = Path(args.output)
    if not output_dir.is_absolute():
        output_dir = (Path.cwd() / output_dir).resolve()
else:
    output_dir = script_dir / "results"

sim = GovernanceDemo(agents)
runner = (
    ExperimentBuilder()
    .with_model("mock")
    .with_years(4)
    .with_agents(agents)
    .with_simulation(sim)
    .with_skill_registry(str(script_dir / "skill_registry.yaml"))
    .with_memory_engine(WindowMemoryEngine(window_size=3))
    .with_governance("strict", str(script_dir / "agent_types.yaml"))
    .with_exact_output(str(output_dir))
    .with_workers(1)
    .with_seed(42)
).build()

# Use the custom mock LLM for this agent type. install_invoke keeps its calls in
# llm_calls.jsonl and model_roles; "mock" is the model this run was built with.
runner.install_invoke("simple_agent", mock_llm, model="mock")

def on_pre_year(year, env, agents):
    a = agents.get("Agent_1")
    protected = a.dynamic_state.get("protected", False) if a else "?"
    print(f"\n--- Year {year} --- (protected={protected})")

def on_post_step(agent, result):
    skill = getattr(result, "approved_skill", None)
    name = skill.skill_name if skill else "unknown"
    status = skill.approval_status if skill else "N/A"
    retries = getattr(result, "retry_count", 0)
    marker = f" [retried {retries}x]" if retries > 0 else ""
    print(f"  {agent.name}: {name} ({status}){marker}")

runner.hooks = {"pre_year": on_pre_year, "post_step": on_post_step}

# --- 5. Run ---
print("WAGF Quickstart — Governance in Action")
print("=" * 40)
print("Watch: Year 1 approves take_action. Year 2+ blocks it (already protected).")
print()
runner.run()
# Mandatory run records: exit non-zero when they are incomplete.
from broker.utils.provenance_requirements import enforce_complete
enforce_complete(runner.config.output_dir, entry=__name__ == "__main__")
print(f"\nTotal LLM calls: {call_count} (includes retries after governance blocks)")
print("Done! The governance system prevented redundant protection.")
