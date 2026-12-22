# `.githooks/` — repo-tracked git hooks

This directory holds **shared git hooks** that live in the repo (so they
follow the code) rather than under `.git/hooks/` (which is per-clone
local-only and disappears on re-clone).

## Active hooks

| Hook | What it does | Severity |
|---|---|---|
| `pre-commit` | Secret-scan: rejects commits whose **staged content** contains hardcoded API keys (Zotero / OpenAI / Anthropic / GitHub PAT / AWS / generic). | BLOCK |
| `pre-commit` (second step) | Review gate: if this computer has `~/.claude/git-hooks/pre-commit-review-gate`, it runs after a clean secret scan and blocks a commit of 50+ lines, 3+ files or a governance file until a reviewer ack exists (`bash ~/.claude/scripts/claude-ack-review.sh <repo>`). Computers without `~/.claude` skip it. | BLOCK |

## One-time installation (per clone)

After cloning the repo, point git at this directory:

```bash
# from the repo root
git config core.hooksPath .githooks
```

That writes a single line into `.git/config`. The hook fires on every
subsequent `git commit` in this clone. No `pip install` needed — the
scanner uses only Python stdlib.

To **verify** the hook is wired up correctly:

```bash
echo 'ZOTERO_API_KEY = "AAAABBBBCCCCDDDDEEEEFFFF"' > _smoke.txt
git add _smoke.txt
git hook run pre-commit      # git 2.36+; runs the installed hook, makes no commit
#  → expect "SECRET-SCAN HOOK — commit BLOCKED" + exit non-zero
#  → "cannot find a hook named pre-commit" means it is not installed
git rm --cached -q _smoke.txt
rm _smoke.txt
```

## What's scanned

Only the **staged diff content** of files in the index (added /
modified / renamed / copied; not deletions). The hook does NOT scan
the working tree, does NOT scan git history, does NOT scan remote, and
does NOT make any network calls.

Patterns checked (all BLOCK on match):

| Class | Pattern (simplified) |
|---|---|
| Zotero API key (quoted) | `ZOTERO_API_KEY = "<20+ alphanumeric>"` |
| Unquoted credential (`.env`-style) | `(ZOTERO\|OPENAI\|ANTHROPIC\|API\|SECRET\|PASSWORD\|TOKEN\|ACCESS)_KEY = <20+ alnum>` at line start |
| OpenAI `sk-proj-` (modern) | `sk-proj-[A-Za-z0-9_-]{20,}` |
| OpenAI legacy | `sk-[A-Za-z0-9]{20,}` |
| Anthropic | `sk-ant-[A-Za-z0-9_-]{20,}` |
| GitHub PAT | `ghp_[A-Za-z0-9]{30,}` |
| GitHub OAuth | `gho_[A-Za-z0-9]{30,}` |
| AWS access key | `AKIA[A-Z0-9]{16}` |
| Generic quoted credential | `(api_key\|secret\|password\|token\|access_key) = "<20+ alnum>"` |

False-positive handling has **two tiers** (see `_line_excepted` in the hook):

1. **Env-var lookup markers** (`os.environ`, `os.getenv`, `process.env.`,
   `ENV[`, `getenv(`) — substring match anywhere on the line. Safe
   because these strings cannot appear inside a real secret value.
2. **Placeholder-value tokens** (`REDACTED`, `EXAMPLE_KEY`, `REPLACE_ME`,
   `PLACEHOLDER`, `<your-`, `your-api-key`, `fake_key`, `dummy_key`)
   — checked **only inside quoted strings on the line**. A line like
   `KEY = "real-secret"  # was REDACTED, now set` will still trigger
   the hook because `REDACTED` lives in the comment, not in the value.

Path-level skip rules (`_SKIP_PATH_PATTERNS`):
- `.githooks/` itself (so this README + the hook source don't trip on
  their own examples).
- `CHANGELOG.md` (anchored to root only — historical incident notes
  are intentional documentation).
- `tests/fixtures/` and `test/fixture/` subdirectories specifically —
  not every test file with "fixture" in its name.

## Handling a legitimate false positive

If the hook blocks a commit that's genuinely fine (e.g. a doc example
showing what a key *looks like*):

1. **Preferred** — defang the literal in-file: replace the example with
   `<your-key>` / `REDACTED` / `EXAMPLE_KEY`, or use `os.environ.get(...)`.
2. **If the example must stay literal** — put one of the
   `_PLACEHOLDER_TOKENS` inside the quoted value, or add a per-path
   entry to `_SKIP_PATH_PATTERNS` in the hook source.

## Bypass (last resort)

```bash
git commit --no-verify   # skips the pre-commit and commit-msg hooks
```

`--no-verify` should be **rare and intentional**. Git does not record
that it was used, so state the reason in the commit body: reviewers
have no other way to see it.

## Why this hook exists

An API key was once committed in plain text to an earlier version of this
project. Once a key has been committed, the only true mitigation is
**rotation** at the account level.

This hook prevents the same pattern from happening again by catching
hardcoded credentials at commit-time, before they reach the remote.

## Not a substitute for

- **Key rotation when leaks happen** — the hook can only prevent
  future leaks, not undo past ones.
- **Repository-wide secret scanning** — for that, install
  [gitleaks](https://github.com/gitleaks/gitleaks) or
  [detect-secrets](https://github.com/Yelp/detect-secrets) which scan
  full history with a much larger pattern catalogue. The pre-commit
  hook here is a fast, dependency-free first line of defence; a
  CI-side scanner is the canonical second line.
- **Reviewing `--no-verify` commits in PR review** — bypasses are
  intentional; reviewers must confirm they're justified.
