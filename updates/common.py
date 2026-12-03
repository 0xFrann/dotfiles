"""Shared contract between the update batches and the window."""

import json
import os
import subprocess
import time
from pathlib import Path

STATE_DIR = Path(
    os.environ.get("DOTFILES_UPDATES_STATE")
    or Path.home() / ".local/state/dotfiles-updates"
)
DOTFILES_DIR = Path(__file__).resolve().parent.parent
MIN_AGE_DAYS = 7

# Item statuses
UPDATED = "updated"
WOULD_UPDATE = "would_update"  # dry run
FAILED = "failed"
MANUAL = "manual"  # needs the user; usually has a matching action
NOTIFY = "notify"  # deliberately not updated automatically
SKIPPED = "skipped"


def run(argv, cwd=None, timeout=600, env=None, inherit_env=True):
    """Run without a shell or stdin. Never raises: returns CompletedProcess."""
    base = os.environ if inherit_env else {}
    full_env = dict(base, GIT_TERMINAL_PROMPT="0", CI="1")
    full_env.update(env or {})
    full_env["PATH"] = full_env.get("PATH", "") + ":/opt/homebrew/bin:/usr/local/bin"
    try:
        return subprocess.run(
            argv, cwd=cwd, env=full_env, timeout=timeout,
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return subprocess.CompletedProcess(argv, 127, "", str(error))


class Report:
    """Results of one batch, saved after every change so a crash keeps them."""

    def __init__(self, batch, apply):
        self.path = STATE_DIR / ("report-%s.json" % batch)
        self.data = {
            "batch": batch,
            "mode": "apply" if apply else "dry-run",
            "started": time.time(),
            "finished": None,
            "items": [],
            "actions": [],
            "archive_candidates": [],
        }
        self.save()

    def item(self, name, status, reason="", repo=None, old=None, new=None,
             security=False):
        self.data["items"].append({
            "name": name, "status": status, "reason": reason, "repo": repo,
            "from": old, "to": new, "security": security,
        })
        self.save()

    def action(self, id, title, argv, why="", cwd=None):
        """A manual step, run later by the user from the window (interactive)."""
        self.data["actions"].append(
            {"id": id, "title": title, "argv": argv, "why": why, "cwd": cwd})
        self.save()

    def archive(self, path, last_activity, safe, notes):
        """Propose removing a local project nobody has worked on for a while."""
        self.data["archive_candidates"].append({
            "path": path, "last_activity": last_activity, "safe": safe,
            "notes": notes,
        })
        self.save()

    def finish(self):
        self.data["finished"] = time.time()
        self.save()

    def save(self):
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, self.path)


def load_report(batch):
    try:
        return json.loads(
            (STATE_DIR / ("report-%s.json" % batch)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
