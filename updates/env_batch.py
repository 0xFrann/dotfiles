#!/usr/bin/python3
"""Batch 1: Homebrew and environment tools. Dry run unless --apply."""

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import common

DESKTOP_TOOLS = {"aerospace", "sketchybar", "borders"}
# Dotfiles the batch may commit, and only if the batch itself modified them.
DOTFILES_OWNED = ["Brewfile"]

# NO_ASK: brew asks for confirmation by default. NO_INSTALL_CLEANUP keeps the
# old kegs around for a manual rollback.
BREW_ENV = {
    "HOMEBREW_NO_AUTO_UPDATE": "1",
    "HOMEBREW_NO_ASK": "1",
    "HOMEBREW_NO_ENV_HINTS": "1",
    "HOMEBREW_NO_INSTALL_CLEANUP": "1",
}

# Most dry runs spent verifying what one upgrade can reach.
MAX_SIMULATIONS = 80

AUTO = "auto"
HOLD = "hold"


def brew(*args, **kwargs):
    return common.run(["brew"] + list(args), env=BREW_ENV, **kwargs)


def short_name(name):
    return name.rsplit("/", 1)[-1]


def last_line(result):
    lines = (result.stderr or result.stdout or "").strip().splitlines()
    return lines[-1] if lines else "código %s" % result.returncode


# --- Versions -----------------------------------------------------------------

def parse_version(text):
    """'9.0.1_1' -> ((9, 0, 1), 1). None if it is not purely numeric."""
    match = re.match(r"^v?(\d+(?:[.-]\d+)*)(?:_(\d+))?$", text.split(",")[0])
    if not match:
        return None
    parts = tuple(int(p) for p in re.split(r"[.-]", match.group(1)))
    return parts, int(match.group(2) or 0)


def _padded(version, size=6):
    parts, revision = version
    return parts + (0,) * (size - len(parts)), revision


def classify(old, new):
    """One of: downgrade, same, major, minor, patch, unknown."""
    a, b = parse_version(old), parse_version(new)
    if a is None or b is None:
        return "unknown"
    pa, pb = _padded(a), _padded(b)
    if pb < pa:
        return "downgrade"
    if pb == pa:
        # Casks may differ only after the comma (build hash).
        return "same" if old == new else "unknown"
    # Semver 0.x: the second component is the breaking one.
    if pa[0][0] != pb[0][0] or (pa[0][0] == 0 and pa[0][1] != pb[0][1]):
        return "major"
    if pa[0][1] != pb[0][1]:
        return "minor"
    return "patch"


def decide(name, old, new, pinned, age_days, security):
    """The update rule of PLAN.md. Returns (AUTO or HOLD, Spanish reason)."""
    kind = classify(old, new)
    note = " (corrige vulnerabilidades: revisar pronto)" if security else ""
    if kind == "downgrade":
        return HOLD, ("Homebrew ofrece una versión anterior a la instalada; "
                      "no se aplica un downgrade, revísalo a mano")
    if pinned:
        return HOLD, "Paquete fijado (pinned)" + note
    if short_name(name) in DESKTOP_TOOLS:
        return HOLD, "Herramienta de escritorio: solo aviso" + note
    if kind in ("unknown", "same"):
        return HOLD, "No se puede comparar las versiones" + note
    if kind == "major":
        return HOLD, "Cambio de versión mayor" + note
    if security:
        return AUTO, "Corrección de seguridad sin cambio de versión mayor"
    if kind != "patch":
        return HOLD, "Versión menor sin corrección de seguridad confirmada"
    if age_days is None:
        return HOLD, "Antigüedad de la versión desconocida"
    if age_days < common.MIN_AGE_DAYS:
        return HOLD, "Parche con menos de %d días" % common.MIN_AGE_DAYS
    return AUTO, "Parche publicado hace %d días" % int(age_days)


# --- Homebrew output ----------------------------------------------------------

def parse_outdated(text):
    """`brew outdated --json=v2` -> (formulae, casks)."""
    data = json.loads(text)

    def entries(key):
        return [{
            "name": e["name"],
            "old": e["installed_versions"][-1],
            "new": e["current_version"],
            "pinned": bool(e.get("pinned")),
        } for e in data.get(key, [])]

    return entries("formulae"), entries("casks")


def parse_vulns(text):
    """`brew vulns --json` -> ({formula: finding}, [skipped formulae])."""
    data = json.loads(text)
    findings = {short_name(f["formula"]): f for f in data["findings"]
                if f.get("vulnerabilities")}
    skipped = list(data.get("skipped_formulae") or [])
    skipped += list(data.get("unscanned_formulae") or [])
    return findings, skipped


def parse_dry_run(text):
    """`brew upgrade --dry-run` -> [(name, new, is_new_install)] or None.

    None means the output has a section we do not understand.
    """
    changes, section, understood = [], None, False
    for line in text.splitlines():
        if line.startswith("==>"):
            section = None
            if re.match(r"==> Would install \d+ (dependenc|dependent|package|formula)", line):
                section = "install"
            elif re.match(r"==> Would upgrade \d+ (dependenc|dependent|requested|outdated)", line):
                section = "upgrade"
            elif line.startswith("==> Would"):
                return None
            understood = understood or section is not None
            continue
        if section == "upgrade":
            match = re.match(r"^(\S+)\s+\S+\s+->\s+(\S+)", line)
            if match:
                changes.append((match.group(1), match.group(2), False))
        elif section == "install":
            match = re.match(r"^(\S+)\s+(\d\S*)(\s+\(.*\))?\s*$", line)
            if match:
                changes.append((match.group(1), match.group(2), True))
    return changes if understood else None


def check_companions(name, changes, verdicts):
    """Would `brew upgrade name` drag in something the rule does not allow?

    verdicts: {short name: (AUTO/HOLD, reason, kind, pinned)}.
    Returns (ok, forbidden, [Spanish descriptions]). `forbidden` means that not
    even a manual action should be offered.
    """
    if changes is None:
        return False, False, ["no se pudo interpretar la simulación de brew"]
    problems, forbidden = [], False
    for other, new, is_install in changes:
        short = short_name(other)
        if short == short_name(name):
            continue
        if is_install:
            problems.append("instalaría %s %s" % (short, new))
            continue
        verdict = verdicts.get(short)
        if verdict is None:
            problems.append("actualizaría %s, que no figura como pendiente" % short)
            forbidden = True
            continue
        decision, reason, kind, pinned = verdict
        if decision == AUTO:
            continue
        # Keep it short: the package has its own item with the full reason.
        problems.append("%s (%s)" % (
            short, "downgrade" if kind == "downgrade"
            else reason.split("; confirmadas")[0]))
        if pinned or kind == "downgrade" or short in DESKTOP_TOOLS:
            forbidden = True
    return not problems, forbidden, problems


def simulator():
    """Cached `brew upgrade --dry-run`: name -> parsed changes, or None."""
    cache = {}

    def simulate(name):
        key = short_name(name)
        if key not in cache:
            sim = brew("upgrade", "--dry-run", "--formula", name, timeout=900)
            cache[key] = (parse_dry_run(sim.stdout + "\n" + sim.stderr)
                          if sim.returncode == 0 else None)
        return cache[key]

    simulate.reset = cache.clear
    return simulate


def check_reachable(name, simulate, verdicts, limit=MAX_SIMULATIONS):
    """check_companions over everything reachable from upgrading `name`.

    One dry run does not show what its companions would drag in themselves, so
    each upgraded companion is simulated too. Anything that cannot be verified
    counts as forbidden. Forbidden causes come first in the problem list.
    """
    root = short_name(name)
    queue, seen = [(name, [])], {root}
    forbidden, other, simulated = [], [], 0
    while queue:
        node, path = queue.pop(0)
        via = " (vía %s)" % " > ".join(path) if path else ""
        if simulated >= limit:
            forbidden.append("demasiadas dependencias para verificarlas todas")
            break
        changes = simulate(node)
        simulated += 1
        if changes is None:
            forbidden.append("no se pudo interpretar la simulación de %s%s" % (
                short_name(node), via))
            continue
        for change in changes:
            short = short_name(change[0])
            if short in seen:
                continue
            seen.add(short)
            _, bad, problems = check_companions(name, [change], verdicts)
            (forbidden if bad else other).extend(p + via for p in problems)
            # A new install has nothing to simulate as an upgrade.
            if not bad and not change[2]:
                queue.append((change[0], path + [short]))
    return not (forbidden or other), bool(forbidden), forbidden + other


# --- Release age --------------------------------------------------------------

def release_date(name, version, commits):
    """Epoch when `version` reached the formula, from [(iso date, subject)].

    Takes the oldest commit naming that version; if none does, the newest commit
    that touched the file (the age can then only be underestimated).
    """
    def epoch(iso):
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()

    pattern = re.compile(r"(?<![\d._])v?%s(?![\d_]|\.\d)" % re.escape(version))
    named = [epoch(d) for d, subject in commits
             if (subject.startswith(short_name(name)) and pattern.search(subject))]
    if named:
        return min(named)
    return max((epoch(d) for d, _ in commits), default=None)


def parse_log(text):
    return [tuple(line.split("\t", 1)) for line in text.splitlines() if "\t" in line]


def formula_commits(info):
    """Recent history of a formula file, from `brew info --json=v2` data."""
    tap, path = info.get("tap"), info.get("ruby_source_path")
    if not tap or not path:
        return []
    if tap == "homebrew/core":
        result = common.run([
            "gh", "api",
            "repos/Homebrew/homebrew-core/commits?path=%s&per_page=30" % path,
            "--jq", '.[]|[.commit.committer.date,'
                    '(.commit.message|split("\\n")[0])]|@tsv',
        ], timeout=60)
    else:
        repo = brew("--repository", tap).stdout.strip()
        if not repo:
            return []
        result = common.run(["git", "-C", repo, "log", "-30",
                             "--format=%cI%x09%s", "--", path])
    return parse_log(result.stdout) if result.returncode == 0 else []


def deliberate_downgrade(name, new, commits):
    """Subject of the commit where the formula was moved back on purpose.

    Only counts if it names a version in the same release line as `new`.
    """
    target = parse_version(new)
    pattern = re.compile(r"^%s (\d+(?:\.\d+)+).*\bdowngrade\b" % re.escape(short_name(name)),
                         re.IGNORECASE)
    for date, subject in commits:
        match = pattern.match(subject)
        if match and target and parse_version(match.group(1))[0][:2] == target[0][:2]:
            return "%s, %s" % (subject, date[:10])
    return None


def age_days(entry, info):
    if not info:
        return None
    try:
        date = release_date(entry["name"], entry["new"], formula_commits(info))
    except ValueError:
        return None
    return None if date is None else (time.time() - date) / 86400


def formula_info(names):
    result = brew("info", "--json=v2", "--formula", *names)
    try:
        return {f["name"]: f for f in json.loads(result.stdout)["formulae"]}
    except (ValueError, KeyError):
        return {}


# --- Security -----------------------------------------------------------------

def new_tag(finding, new):
    """Guess the upstream tag of the new version from the installed one."""
    tag = finding.get("tag") or ""
    old_upstream = (finding.get("version") or "").split("_")[0]
    new_upstream = new.split("_")[0]
    if not old_upstream or old_upstream not in tag or old_upstream == new_upstream:
        return None
    return tag.replace(old_upstream, new_upstream)


def tag_contains(repo_url, commit, tag):
    """True only on positive evidence from GitHub that `tag` has `commit`."""
    match = re.match(r"https://github\.com/([\w.-]+/[\w.-]+?)(\.git)?/?$", repo_url or "")
    if not match:
        return False
    result = common.run([
        "gh", "api", "repos/%s/compare/%s...%s?per_page=1" % (match.group(1), commit, tag),
        "--jq", ".status",
    ], timeout=60)
    return result.returncode == 0 and result.stdout.strip() in ("ahead", "identical")


def resolved_vulns(finding, new, contains=tag_contains):
    """IDs of the findings that the new version demonstrably fixes."""
    tag = new_tag(finding, new)
    resolved = []
    for vuln in finding["vulnerabilities"]:
        for fix in vuln.get("fixed_versions") or []:
            if re.match(r"^[0-9a-f]{40}$", fix):
                fixed = bool(tag) and contains(finding.get("repo_url"), fix, tag)
            else:
                a, b = parse_version(fix), parse_version(new)
                # Only within the same release line as the fix.
                fixed = bool(a and b) and a[0][:1] == b[0][:1] and _padded(b) >= _padded(a)
            if fixed:
                resolved.append(vuln["id"])
                break
    return resolved


# --- Batch --------------------------------------------------------------------

def evaluate(formulae, findings):
    """Add decision, reason, kind and security data to every outdated formula."""
    info = formula_info([f["name"] for f in formulae]) if formulae else {}
    for entry in formulae:
        short = short_name(entry["name"])
        finding = findings.get(short)
        entry["kind"] = classify(entry["old"], entry["new"])
        entry["vulns"] = len(finding["vulnerabilities"]) if finding else 0
        candidate = (entry["kind"] in ("patch", "minor") and not entry["pinned"]
                     and short not in DESKTOP_TOOLS)
        entry["fixed"] = (resolved_vulns(finding, entry["new"])
                          if finding and entry["kind"] not in ("downgrade", "unknown")
                          else [])
        age = None
        if candidate and entry["kind"] == "patch" and not entry["fixed"]:
            age = age_days(entry, info.get(short))
        entry["decision"], entry["reason"] = decide(
            entry["name"], entry["old"], entry["new"], entry["pinned"], age,
            bool(entry["fixed"]))
        if entry["kind"] == "downgrade" and info.get(short):
            cause = deliberate_downgrade(
                entry["name"], entry["new"], formula_commits(info[short]))
            if cause:
                entry["reason"] += (". El historial de la fórmula indica que el cambio es "
                                    "intencionado (%s)" % cause)
        if finding:
            entry["reason"] += "; confirmadas como corregidas %d de %d vulnerabilidades" % (
                len(entry["fixed"]), entry["vulns"])
    return formulae


def upgrade_argv(name):
    return ["brew", "upgrade", "--formula", name]


def installed_versions():
    result = brew("list", "--versions")
    return result.stdout if result.returncode == 0 else None


def has_version(listing, name, version):
    for line in (listing or "").splitlines():
        words = line.split()
        if words and words[0] == short_name(name):
            return version in words[1:]
    return False


def process_formulae(report, formulae, apply):
    verdicts = {short_name(e["name"]): (e["decision"], e["reason"], e["kind"], e["pinned"])
                for e in formulae}
    simulate = simulator()
    for entry in formulae:
        name = entry["name"]
        fields = {"old": entry["old"], "new": entry["new"],
                  "security": bool(entry["vulns"])}
        if entry["decision"] != AUTO:
            report.item(name, common.NOTIFY, entry["reason"], **fields)
            continue
        if apply and has_version(installed_versions(), name, entry["new"]):
            report.item(name, common.UPDATED,
                        entry["reason"] + " (junto con otro paquete)", **fields)
            continue
        ok, forbidden, problems = check_reachable(name, simulate, verdicts)
        if not ok:
            listed = "; ".join(problems[:4])
            if len(problems) > 4:
                listed += "; y %d más" % (len(problems) - 4)
            why = "%s. Arrastraría cambios no automáticos: %s" % (entry["reason"], listed)
            if forbidden:
                report.item(name, common.NOTIFY,
                            why + ". No se ofrece acción manual", **fields)
            else:
                report.item(name, common.MANUAL, why, **fields)
                report.action("brew-%s" % short_name(name), "Actualizar %s" % name,
                              upgrade_argv(name), why)
            continue
        if not apply:
            report.item(name, common.WOULD_UPDATE, entry["reason"], **fields)
            continue
        result = brew("upgrade", "--formula", name, timeout=3600)
        simulate.reset()  # the installed state changed
        if result.returncode == 0 and has_version(installed_versions(), name, entry["new"]):
            report.item(name, common.UPDATED, entry["reason"], **fields)
        else:
            report.item(name, common.FAILED,
                        "brew upgrade falló: %s" % last_line(result), **fields)
            report.action("brew-%s" % short_name(name), "Reintentar %s" % name,
                          upgrade_argv(name), "La actualización automática falló")


def process_casks(report, casks):
    """Casks are never upgraded unattended: they may quit apps or need sudo."""
    for entry in casks:
        name = entry["name"]
        kind = classify(entry["old"], entry["new"])
        _, reason = decide(name, entry["old"], entry["new"], entry["pinned"], None, False)
        blocked = (entry["pinned"] or short_name(name) in DESKTOP_TOOLS
                   or kind in ("major", "downgrade"))
        if blocked:
            report.item(name, common.NOTIFY, reason, old=entry["old"], new=entry["new"])
            continue
        why = ("Cask: puede cerrar la app o pedir contraseña. "
               "No se analizan vulnerabilidades en casks")
        report.item(name, common.MANUAL, why, old=entry["old"], new=entry["new"])
        report.action("cask-%s" % short_name(name), "Actualizar %s" % name,
                      ["brew", "upgrade", "--cask", name], why)


def report_unfixed(report, findings, formulae, skipped):
    outdated = {short_name(f["name"]) for f in formulae}
    for name, finding in sorted(findings.items()):
        if name not in outdated:
            report.item(name, common.NOTIFY,
                        "%d vulnerabilidades conocidas y sin actualización en Homebrew: %s" % (
                            len(finding["vulnerabilities"]),
                            ", ".join(v["id"] for v in finding["vulnerabilities"][:5])),
                        old=finding.get("version"), security=True)
    if skipped:
        report.item("brew vulns", common.NOTIFY,
                    "Sin analizar (%d): %s" % (len(skipped), ", ".join(sorted(skipped))))


def report_other_tools(report, home=None):
    home = Path(home or Path.home())
    if (home / ".nvm/versions").is_dir():
        report.item("nvm: versiones de Node", common.NOTIFY,
                    "Las versiones de Node no se actualizan automáticamente")
    if common.run(["mise", "--version"], timeout=30).returncode == 0:
        report.item("mise: herramientas", common.NOTIFY,
                    "Las herramientas de mise no se actualizan automáticamente")


def save_snapshot(listing):
    """Local only: a version list of a public repo's owner reveals weak software."""
    if listing is None:
        return
    common.STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = common.STATE_DIR / "installed-versions.txt"
    path.write_text(listing)
    os.chmod(str(path), 0o600)


DESKTOP_CHECKS = {
    "aerospace": ["aerospace", "list-workspaces", "--focused"],
    "sketchybar": ["sketchybar", "--query", "bar"],
}


def desktop_status():
    return {name: common.run(argv, timeout=30).returncode == 0
            for name, argv in DESKTOP_CHECKS.items()}


def post_checks(report, before):
    for name, alive in desktop_status().items():
        if not alive:
            if before.get(name):
                report.item(name, common.FAILED, "Dejó de responder tras las actualizaciones")
            else:
                report.item(name, common.NOTIFY, "No respondía antes ni después de actualizar")


def git(repo, *args):
    return common.run(["git", "-C", str(repo)] + list(args), timeout=120)


def dirty_files(repo):
    """Owned files with uncommitted changes; None if git fails."""
    result = git(repo, "status", "--porcelain", "--", *DOTFILES_OWNED)
    if result.returncode != 0:
        return None
    return {line[3:] for line in result.stdout.splitlines()}


def commit_dotfiles(report, repo, dirty_before):
    """Commit and push owned files that went from clean to modified."""
    dirty_after = dirty_files(repo)
    if dirty_before is None or dirty_after is None:
        return
    changed = sorted(dirty_after - dirty_before)
    if not changed:
        return

    def skip(why):
        report.item("dotfiles", common.MANUAL, "Cambios sin publicar en %s: %s" % (
            ", ".join(changed), why))

    head = git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    default = head.stdout.strip().split("/", 1)[-1] if head.returncode == 0 else "main"
    if git(repo, "branch", "--show-current").stdout.strip() != default:
        return skip("no estás en la rama principal")
    if git(repo, "diff", "--cached", "--quiet").returncode != 0:
        return skip("hay otros cambios preparados (staged)")
    if git(repo, "fetch", "origin", default).returncode != 0:
        return skip("no se pudo consultar el remoto")
    local = git(repo, "rev-parse", "HEAD").stdout.strip()
    if local != git(repo, "rev-parse", "origin/" + default).stdout.strip():
        return skip("la rama difiere del remoto")
    result = git(repo, "commit", "-m", "Record weekly environment updates", "--", *changed)
    if result.returncode != 0:
        return skip("falló el commit: %s" % last_line(result))
    result = git(repo, "push", "origin", "HEAD:" + default)
    if result.returncode != 0:
        return skip("commit hecho, pero falló el push: %s" % last_line(result))
    report.item("dotfiles", common.UPDATED, "Publicado: %s" % ", ".join(changed))


def run_batch(apply):
    report = common.Report("env", apply)
    dirty_before = dirty_files(common.DOTFILES_DIR) if apply else None
    desktop_before = desktop_status() if apply else {}

    result = brew("update", timeout=1800)
    if result.returncode != 0:
        report.item("brew update", common.FAILED,
                    "Datos posiblemente antiguos: %s" % last_line(result))

    result = brew("outdated", "--json=v2")
    try:
        formulae, casks = parse_outdated(result.stdout)
    except (ValueError, KeyError, IndexError):
        report.item("brew outdated", common.FAILED,
                    "No se pudo leer la lista: %s" % last_line(result))
        report.finish()
        return report

    # Exit code 1 only means "there are findings"; trust the JSON instead.
    result = brew("vulns", "--json", "--max-summary=0", timeout=900)
    try:
        findings, skipped = parse_vulns(result.stdout)
    except (ValueError, KeyError):
        findings, skipped = {}, []
        report.item("brew vulns", common.FAILED,
                    "No se pudo analizar vulnerabilidades: %s" % last_line(result))

    save_snapshot(installed_versions())
    process_formulae(report, evaluate(formulae, findings), apply)
    process_casks(report, casks)
    report_unfixed(report, findings, formulae, skipped)
    report_other_tools(report)

    if apply:
        save_snapshot(installed_versions())
        post_checks(report, desktop_before)
        commit_dotfiles(report, common.DOTFILES_DIR, dirty_before)
    report.finish()
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="actually upgrade")
    args = parser.parse_args(argv)
    try:
        report = run_batch(args.apply)
    except Exception as error:  # the report must say so; exit code stays 0
        report = common.load_report("env")
        if report is None:
            raise
        report["items"].append({
            "name": "env_batch", "status": common.FAILED,
            "reason": "Error inesperado: %r" % error, "repo": None,
            "from": None, "to": None, "security": False})
        report["finished"] = time.time()
        report["crashed"] = True  # run.py: not a weekly success
        (common.STATE_DIR / "report-env.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False),
            encoding="utf-8")
        print("Error inesperado: %r" % error, file=sys.stderr)
        return 0
    print(report.path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
