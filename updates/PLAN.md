# Weekly updates window — plan

Tracking issue: #2. Everything lives in `updates/`. Python 3.9 stdlib only
(`/usr/bin/python3`, so a brew or mise upgrade cannot break the updater).

## Safety rules (all code must hold these)
- **Dry run is the default.** Nothing changes without `--apply`. During
  development nobody runs `--apply` against the real machine or real repos.
- Never push to a default branch of a project. Projects: separate worktree from
  the freshly fetched remote default branch, own branch, PR.
- Never touch a user's working copy. Never delete anything unpushed.
- The dotfiles repo is **public**: no private repo/org names, no reports, no
  vulnerability data committed. State goes to `~/.local/state/dotfiles-updates/`.
- Unattended steps never prompt (no sudo, no auth prompts): they become manual actions.
- UI and messages in Spanish; code, comments and commits in English.

## Update rule
Automatic: security fix without a major version change, and patch releases at
least 7 days old. Notify only: major versions, pinned packages, desktop tools
(aerospace, sketchybar, borders), anything whose age or severity is unknown
unless it is a security fix.

## Pieces and owners
| Files | Piece |
|---|---|
| `common.py` | Shared contract (already written; extend, do not break) |
| `env_batch.py`, `tests/test_env.py` | Batch 1: Homebrew and tools; commit + push dotfiles |
| `dev_batch.py`, `tests/test_dev.py` | Batch 2: every repo under `~/dev`; archive proposals |
| `window.py`, `run.py`, `schedule.py`, `install.sh`, `README.md`, `tests/test_window.py` | Window, manual actions, agent help, issues, scheduling |

## Batch interface
`python3 updates/<batch>.py [--apply]` writes `report-<env|dev>.json` through
`common.Report`. Exit code 0 even when items fail (the report says so).

## Schedule
Sunday 03:00, only when no agents or dev processes are active; otherwise 5
minutes after the next login, same check. At most one successful run per week.
The window opens with the results. **Not installed until the user reviews.**
