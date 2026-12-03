#!/usr/bin/python3
"""Entry point of the LaunchAgents.

    schedule.py weekly --apply   every day at 03:00; only does something on
                                 Sunday or while a Sunday run is still pending
                                 (launchd runs it on wake if the Mac was
                                 asleep; the same idle check applies)
    schedule.py login --apply    at login: if a Sunday run is still pending,
                                 wait 5 minutes and try, with the same check
    schedule.py plists DIR       write the LaunchAgent plists (install.sh)
    schedule.py status           print what would happen now

A week starts Sunday 03:00; at most one successful run in each. After two whole
weeks pending because the machine is busy, a dry run is shown instead, saying
why (at most once a week).
"""

import datetime
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import common
import run

LOGIN_DELAY = 5 * 60
OVERDUE_WEEKS = 2
LABELS = {"weekly": "com.dotfiles.updates.weekly",
          "login": "com.dotfiles.updates.login"}
ORCA_CLI = "/Applications/Orca.app/Contents/Resources/bin/orca"

IDLE_WORKTREE = {"inactive", "active", "done", "idle"}
IDLE_AGENT = {"done", "idle"}

AGENTS = re.compile(
    r"(^|/)(claude|codex|aider|opencode|gemini|cursor-agent|amp|goose)(\s|$)")
DEV_COMMANDS = re.compile(
    r"(^|/)("
    r"(npm|pnpm|yarn|bun)(\.c?js)?\s+(run\s+)?"
    r"(dev|start|build|test|watch|serve|install|add|i|ci|exec|dlx)"
    r"|(vite|next|nuxt|astro|webpack|rollup|esbuild|tsc|tsx|ts-node|nodemon|jest"
    r"|vitest|playwright|turbo|expo|metro|wrangler|uvicorn|gunicorn|pytest"
    r"|xcodebuild|gradle|gradlew|mvn|make|cmake|ninja|rustc|clang|swiftc)"
    r"|cargo\s+(build|run|test|check|watch|install)"
    r"|go\s+(build|run|test|install)"
    r"|docker(-compose)?\s+(build|compose|run|buildx|pull|push)"
    r"|git\s+(clone|fetch|pull|push|rebase|merge|commit)"
    r"|brew(\.sh|\.rb)?\s+(install|upgrade|update|bundle)"
    r")(\s|$)")
INTERPRETERS = re.compile(
    r"^(\S*/)?(node|deno|bun|python[\d.]*|Python|ruby|java|php)(\s|$)")


# --- Weekly bookkeeping (pure) ----------------------------------------------

def period_start(now):
    """Timestamp of the latest Sunday 03:00 (local time) not after `now`."""
    moment = datetime.datetime.fromtimestamp(now)
    sunday = moment - datetime.timedelta(days=(moment.weekday() + 1) % 7)
    start = sunday.replace(hour=3, minute=0, second=0, microsecond=0)
    if start > moment:
        start -= datetime.timedelta(days=7)
    return start.timestamp()


def next_slot(slot):
    # 7.5 days, then back to Sunday 03:00: safe across DST changes.
    return period_start(slot + 7.5 * 86400)


def first_pending_slot(state):
    """Oldest Sunday slot not yet satisfied, or None if never installed."""
    installed = state.get("installed_at")
    if installed is None:
        return None
    slot = period_start(installed)
    if slot < installed:
        slot = next_slot(slot)
    if "last_success" in state:
        slot = max(slot, next_slot(period_start(state["last_success"])))
    return slot


def should_try(state, now):
    slot = first_pending_slot(state)
    return slot is not None and period_start(now) >= slot


def weeks_pending(state, now):
    """Whole weeks that went by without the pending run succeeding."""
    if not should_try(state, now):
        return 0
    return round((period_start(now) - first_pending_slot(state)) / (7 * 86400))


# --- Idle check -------------------------------------------------------------

def parse_ps(output):
    """`ps -axo pid=,ppid=,tty=,command=` as {pid: (ppid, tty, command)}."""
    processes = {}
    for line in output.splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4 and parts[0].isdigit() and parts[1].isdigit():
            processes[int(parts[0])] = (int(parts[1]), parts[2], parts[3])
    return processes


def under_orca(processes, pid):
    seen = set()
    while pid in processes and pid not in seen:
        seen.add(pid)
        command = processes[pid][2]
        if "/Orca.app/" in command or "/Orca Agents.app/" in command:
            return True
        pid = processes[pid][0]
    return False


def busy_process(processes, own_pid, orca_checked):
    """Reason the machine looks busy, or None.

    Agent processes under Orca stay alive while idle, so when Orca has already
    reported all of them idle they are not counted.
    """
    mine = set()
    pid = own_pid
    while pid in processes and pid not in mine:
        mine.add(pid)
        pid = processes[pid][0]
    for pid, (_, terminal, command) in processes.items():
        if pid in mine:
            continue
        # The program and its first arguments; ignore long argument tails.
        head = command[:300]
        words = head.split()
        program = words[0] if words else ""
        script = words[1] if len(words) > 1 else ""
        is_agent = AGENTS.search(program) or (
            INTERPRETERS.match(head) and AGENTS.search(script))
        if is_agent:
            if not (orca_checked and under_orca(processes, pid)):
                return "agente activo: pid %d (%s)" % (
                    pid, os.path.basename(program))
            continue
        # Only match tool names where a command can be, not inside prompts.
        if DEV_COMMANDS.search(" ".join(words[:4])):
            return "proceso de desarrollo: pid %d (%s)" % (
                pid, " ".join(os.path.basename(w) for w in words[:3]))
        if terminal not in ("??", "?") and INTERPRETERS.match(head):
            return "intérprete en una terminal: pid %d (%s)" % (
                pid, os.path.basename(program))
    return None


def busy_orca(payload):
    """Reason from `orca worktree ps --json`, or None. Unknown means busy."""
    try:
        if not payload["ok"]:
            return "Orca respondió con error"
        result = payload["result"]
        if result.get("truncated"):
            return "Orca devolvió una lista incompleta"
        if (result.get("hostScope") or {}).get("omittedHostIds"):
            return "Orca no informó de todos los equipos"
        for tree in result["worktrees"]:
            name = os.path.basename(str(tree.get("path")))
            if tree["status"] not in IDLE_WORKTREE:
                return "Orca: %s está «%s»" % (name, tree["status"])
            pending = list(tree["agents"])
            while pending:
                agent = pending.pop()
                states = [agent["state"]]
                if agent.get("mainAgent"):
                    states.append(agent["mainAgent"]["state"])
                if any(s not in IDLE_AGENT for s in states):
                    return "Orca: agente sin terminar en %s" % name
                pending.extend(agent.get("children") or [])
    except (KeyError, TypeError, AttributeError):
        return "no se entiende la respuesta de Orca"
    return None


def busy_reason(run_command=common.run, own_pid=None):
    """Why updates must not run now, or None when the machine is idle."""
    listed = run_command(["/bin/ps", "-axww", "-o", "pid=,ppid=,tty=,command="],
                         timeout=30)
    processes = parse_ps(listed.stdout or "")
    if listed.returncode != 0 or not processes:
        return "no se pudo listar los procesos"
    commands = [p[2] for p in processes.values()]

    orca_checked = False
    if any("/Orca.app/" in c or "/Orca Agents.app/" in c for c in commands):
        cli = ORCA_CLI if os.path.exists(ORCA_CLI) else shutil.which("orca")
        if not cli:
            return "Orca está abierto y no se encuentra su CLI"
        answer = run_command([cli, "worktree", "ps", "--limit", "1000",
                              "--json"], timeout=60)
        try:
            payload = json.loads(answer.stdout) if answer.returncode == 0 \
                else None
        except ValueError:
            payload = None
        if payload is None:
            return "no se pudo consultar Orca"
        reason = busy_orca(payload)
        if reason:
            return reason
        orca_checked = True

    reason = busy_process(processes, own_pid or os.getpid(), orca_checked)
    if reason:
        return reason

    if any("com.docker.backend" in c for c in commands):
        docker = run_command(
            ["docker", "ps", "--format", "{{.Names}} ({{.Image}})"], timeout=30)
        if docker.returncode != 0:
            return "no se pudo consultar Docker"
        if docker.stdout.strip():
            return "contenedores de Docker en marcha: %s" % ", ".join(
                docker.stdout.strip().splitlines())
    return None


# --- Entry points -----------------------------------------------------------

def trigger(name, apply, sleep=time.sleep, busy=busy_reason,
            run_all=run.run_all, open_window=run.open_window, clock=time.time):
    """One scheduled attempt. Returns what happened (for the log and tests)."""
    if not should_try(run.read_state("schedule.json"), clock()):
        return "nothing pending"
    if name == "login":
        sleep(LOGIN_DELAY)
        if not should_try(run.read_state("schedule.json"), clock()):
            return "nothing pending"
    reason = busy()
    if reason:
        run.log("schedule: %s postponed, %s" % (name, reason))
        return show_overdue(reason, run_all, open_window, clock())
    if run_all(apply) is None:
        return "locked"
    open_window()
    return "ran"


def show_overdue(reason, run_all, open_window, now):
    """Long blocked: show a dry run and why, without updating anything."""
    state = run.read_state("schedule.json")
    weeks = weeks_pending(state, now)
    if weeks < OVERDUE_WEEKS or state.get("overdue_shown") == period_start(now):
        return "busy"
    notice = [
        "No se pudo actualizar en %d semanas: el equipo estaba ocupado al "
        "intentarlo. Esto es solo una simulación." % weeks,
        "Ocupado ahora: %s" % reason,
        "Ciérralo para que corra a las 03:00, o ejecuta: "
        "/usr/bin/python3 %s --apply" % (common.DOTFILES_DIR / "updates/run.py"),
    ]
    if run_all(False, notice=notice) is None:
        return "locked"
    state = run.read_state("schedule.json")
    state["overdue_shown"] = period_start(now)
    run.write_state("schedule.json", state)
    open_window()
    return "overdue"


def plists(checkout, home=None):
    """LaunchAgent definitions pointing at this checkout, by file name."""
    home = str(home or Path.home())
    path = ":".join([
        "/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin",
        home + "/.local/bin", home + "/.local/share/mise/shims",
        home + "/Library/pnpm", "/usr/bin", "/bin", "/usr/sbin", "/sbin"])
    result = {}
    for name, label in LABELS.items():
        log_file = str(common.STATE_DIR / ("launchd-%s.log" % name))
        plist = {
            "Label": label,
            "ProgramArguments": [
                "/usr/bin/caffeinate", "-i", "/usr/bin/python3",
                str(Path(checkout) / "updates" / "schedule.py"),
                name, "--apply"],
            # launchd gives a bare environment; without LANG Python 3.9 is ASCII.
            "EnvironmentVariables": {"PATH": path, "LANG": "en_US.UTF-8",
                                     "LC_ALL": "en_US.UTF-8"},
            "StandardOutPath": log_file,
            "StandardErrorPath": log_file,
        }
        if name == "weekly":
            # Daily; trigger() exits at once unless a run is pending.
            plist["StartCalendarInterval"] = {"Hour": 3, "Minute": 0}
        else:
            plist["RunAtLoad"] = True
        result[label + ".plist"] = plist
    return result


def main(argv):
    command = argv[0] if argv else ""
    if command in LABELS:
        # Without --apply this is a dry run, like everything else.
        run.log("schedule: %s" % command)
        run.log("schedule: %s -> %s"
                % (command, trigger(command, "--apply" in argv[1:])))
    elif command == "plists" and len(argv) == 2:
        for filename, content in plists(common.DOTFILES_DIR).items():
            with open(os.path.join(argv[1], filename), "wb") as out:
                plistlib.dump(content, out)
        common.STATE_DIR.mkdir(parents=True, exist_ok=True)
        state = run.read_state("schedule.json")
        state["installed_at"] = time.time()
        run.write_state("schedule.json", state)
    elif command == "status":
        state = run.read_state("schedule.json")
        now = time.time()
        print("Actualización pendiente: %s (semanas atrasadas: %d)"
              % ("sí" if should_try(state, now) else "no",
                 weeks_pending(state, now)))
        print("Ocupado: %s" % (busy_reason() or "no"))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
