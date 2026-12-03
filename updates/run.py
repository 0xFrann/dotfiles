#!/usr/bin/python3
"""Run both update batches and open the window with the results.

    run.py                  dry run, then open the window
    run.py --apply          update for real
    run.py --show           only open the window with the last results
    run.py --no-window      run without opening anything
"""

import argparse
import contextlib
import fcntl
import json
import os
import shlex
import subprocess
import sys
import time

import common

UPDATES_DIR = common.DOTFILES_DIR / "updates"
BATCH_TIMEOUT = 3 * 3600


def log(message):
    common.STATE_DIR.mkdir(parents=True, exist_ok=True)
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), message)
    with open(common.STATE_DIR / "updates.log", "a", encoding="utf-8") as out:
        out.write(line + "\n")


def write_state(name, data):
    common.STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = common.STATE_DIR / (name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, common.STATE_DIR / name)


def read_state(name):
    try:
        return json.loads(
            (common.STATE_DIR / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


@contextlib.contextmanager
def lock():
    """Yield True if this process holds the only run lock."""
    common.STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(common.STATE_DIR / "run.lock", "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


def run_batch(batch, apply, directory=UPDATES_DIR, timeout=BATCH_TIMEOUT):
    """Run one batch. Never raises. Returns {"ok", "error"}."""
    argv = [sys.executable, str(directory / ("%s_batch.py" % batch))]
    if apply:
        argv.append("--apply")
    started = time.time()
    common.STATE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        with open(common.STATE_DIR / ("%s.log" % batch), "wb") as out:
            code = subprocess.run(
                argv, stdin=subprocess.DEVNULL, stdout=out,
                stderr=subprocess.STDOUT, timeout=timeout,
                env=dict(os.environ, GIT_TERMINAL_PROMPT="0",
                         PYTHONIOENCODING="utf-8"),
            ).returncode
    except (OSError, subprocess.SubprocessError) as error:
        return {"ok": False, "error": "no se completó: %s" % error}
    if code != 0:
        return {"ok": False, "error": "se cerró con código %d (ver %s.log)"
                                      % (code, batch)}
    report = common.load_report(batch)
    if not report or not report.get("finished") \
            or report.get("started", 0) < started:
        return {"ok": False, "error": "no dejó un informe completo"}
    if report.get("crashed"):
        return {"ok": False, "error": "error interno inesperado (ver %s.log)"
                                      % batch}
    return {"ok": True, "error": None}


def run_all(apply, runner=run_batch, notice=None):
    """Run both batches under the lock. Returns None if a run is in progress."""
    with lock() as held:
        if not held:
            log("run: another run is in progress")
            return None
        data = {"mode": "apply" if apply else "dry-run",
                "started": time.time(), "finished": None, "batches": {},
                "notice": notice or []}
        write_state("run.json", data)
        for batch in ("env", "dev"):
            try:
                data["batches"][batch] = runner(batch, apply)
            except Exception as error:  # one batch must not stop the other
                data["batches"][batch] = {"ok": False, "error": str(error)}
            log("run: %s %s" % (batch, data["batches"][batch]))
            write_state("run.json", data)
        data["finished"] = time.time()
        write_state("run.json", data)
        if apply and all(b["ok"] for b in data["batches"].values()):
            state = read_state("schedule.json")
            state["last_success"] = data["finished"]
            write_state("schedule.json", state)
        return data


def window_command():
    command = "/usr/bin/python3 " + shlex.quote(str(UPDATES_DIR / "window.py"))
    state = os.environ.get("DOTFILES_UPDATES_STATE")
    if state:
        command = "DOTFILES_UPDATES_STATE=%s %s" % (shlex.quote(state), command)
    return "exec env " + command


def open_window(run=common.run, iterm_installed=None):
    """Open the window in iTerm2, else Terminal. Returns what worked or None.

    A .command file opened with `open` needs no Automation permission, which
    AppleScript does and which nobody is there to grant at night.
    """
    if iterm_installed is None:
        iterm_installed = any(os.path.isdir(os.path.expanduser(p)) for p in (
            "/Applications/iTerm.app", "~/Applications/iTerm.app"))
    script = common.STATE_DIR / "open-window.command"
    common.STATE_DIR.mkdir(parents=True, exist_ok=True)
    script.write_text("#!/bin/sh\n%s\n" % window_command(), encoding="utf-8")
    script.chmod(0o700)
    for app in (["iTerm"] if iterm_installed else []) + ["Terminal"]:
        result = run(["/usr/bin/open", "-a", app, str(script)], timeout=60)
        if result.returncode == 0:
            return app
        log("window: %s failed: %s" % (app, (result.stderr or "").strip()))
    log("window: could not open any terminal")
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description="Actualizaciones semanales")
    parser.add_argument("--apply", action="store_true",
                        help="actualizar de verdad (sin esto, simulación)")
    parser.add_argument("--show", action="store_true",
                        help="solo abrir la ventana con los últimos resultados")
    parser.add_argument("--no-window", action="store_true",
                        help="no abrir la ventana")
    args = parser.parse_args(argv)
    if not args.show:
        print("Ejecutando (%s)…" % ("aplicando cambios" if args.apply
                                     else "SIMULACIÓN"), flush=True)
        if run_all(args.apply) is None:
            print("Ya hay una actualización en curso.")
            return 1
    if not args.no_window and open_window() is None:
        print("No se pudo abrir la ventana. Prueba: /usr/bin/python3 %s"
              % (UPDATES_DIR / "window.py"))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
