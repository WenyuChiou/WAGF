# Does the group of agents look like people?

A rule checks one decision at a time. Every decision can pass and the group can still be
unlike people: all agents act the same, or nearly all of them take an action that few
people take. `broker.tools.population_report` looks at the group. It reads finished runs,
calls no language model and blocks nothing.

## Run it

```bash
python -m broker.tools.population_report RUN_DIR [RUN_DIR ...] --patterns patterns.yaml
```

It reads the folder's `*_governance_audit.csv`, with one row per agent and `year`. Name
other columns with `--agent`, `--step` and `--action`. If a column you need is in another
table, name both; the first gives the rows and the later ones add columns:

```bash
python -m broker.tools.population_report RUN_DIR \
    --table farmer_governance_audit.csv --table simulation_log.csv
```

The report goes to standard output as CSV, and notes go to standard error. The audit has
`executed_skill` when the run set `audit.executed_skill_columns: true`.

## Read the lines

Every line has a `value`. Where there is something to compare it with, `low` and `high`
give the range, `position` says `below`, `inside`, `above` or `unknown`, and `basis` says
where the range comes from.

| `measure` | What it is | Range |
|---|---|---|
| `same_action` | Chance that two agents take the same action in the same step | none |
| `paths` | Number of different action sequences | dealt out again |
| `top_path_share` | Share of the agents on the commonest sequence | dealt out again |
| `spread` | How much agents differ in how often they take an action | dealt out again |
| `ever_share` | Share of the agents that took the action at least once | none |
| `ever_share_in_group` | The same within each group of `--group COLUMN`, read at the agent's first step | groups dealt out again |
| `pattern:...` | A pattern from your file | yours |

*Dealt out again* means: keep how many agents took each action in each step, but hand those
actions to agents at random, 200 times. The range holds the middle 95 percent of the
results. It shows what you would get with the same yearly totals and no agent behind them.

- `spread` **above** the range: agents differ from each other in a lasting way.
- `spread` **inside** the range: agents could be swapped with each other.
- `spread` **below** the range: agents are more alike than chance.

Dealing ignores what an agent could still do. An action that can be taken only once is
dealt to some agents twice, so its `spread` falls below the range by itself, and `paths`
shifts too. In a long run every sequence is different and `paths` says nothing; read
`spread`.

## Write your patterns

A pattern is something known about real people, with a source and a range. The numbers here
are made up:

```yaml
patterns:
  - name: Farmers who ever switch to drip irrigation
    source: "Example only: author, year, table"
    measure: ever_share
    column: executed_skill
    value: adopt_drip
    range: [0.1, 0.3]
  - name: Seasons a new contract is kept
    source: "Example only: author, year, table"
    measure: median_spell
    column: has_contract
    value: "True"
    range: [2, 5]
  - name: Worry falls after switching
    source: "Example only: author, year (direction only)"
    measure: change_after
    column: worry
    order: [low, medium, high]
    event: {column: executed_skill, value: adopt_drip}
    range: [-2, -0.01]
  - name: Link between worry and acting
    source: "Example only: author, year, table"
    measure: correlation
    column: worry
    order: [low, medium, high]
    with: {column: executed_skill, value: [adopt_drip, buy_contract]}
    range: [0.0, 0.4]
```

| `measure` | What it computes |
|---|---|
| `ever_share` | Share of the agents with the value in at least one step |
| `median_spell` | Median number of steps the value lasts once it starts. Only starts seen in the run count. `>9` means more than 9 steps; the run is too short to say how many more |
| `change_after` | Mean change of a rating from the step of the agent's first event to its next step |
| `correlation` | Correlation of a rating with having the value or not, over all rows |

`order` turns labels into 1, 2, 3 and so on. Leave it out when the column holds numbers.

An agent's steps are its rows in order; a step with no row is skipped, not counted as a
gap. An empty cell counts as not having the value, and an empty rating is left out. A note
says so when a `value` never appears in its column: check the spelling, because the result
is then 0.

## What the report can and cannot say

- Write the ranges before you look at the runs. The last line of the report gives the
  file's SHA-256, so a reader can check which version was used.
- A pattern you used to tune a prompt cannot also test it.
- `inside` on one pattern is weak evidence: a random draw with the right totals can match
  it too. Use several patterns of different kinds, and read them next to `spread`.
- A range from another place, period or survey question may not fit your case. Then
  `above` is a question to look into, not an error to correct.
- Runs differ at the same settings. Report several seeds.
