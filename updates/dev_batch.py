#!/usr/bin/python3
"""Batch 2: dependency updates and archive proposals for projects under ~/dev.

Dry run (default) only reads: manifests and lockfiles come from the clone's
remote-tracking ref (`git show`), so nothing is fetched or checked out.
With --apply every update happens in a throwaway clone under STATE_DIR; the
user's own copies are never written to.

--archive PATH is interactive and only ever started by the user.
"""

import argparse
import concurrent.futures
import fnmatch
import json
import os
import posixpath
import re
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

DEV_ROOT = Path.home() / "dev"
TRASH_DIR = Path.home() / ".Trash"
MAX_DEPTH = 4
IDLE_DAYS = 90
BRANCH_PREFIX = "deps/weekly-"
DAY = 86400

LOCKFILES = {
    "pnpm-lock.yaml": "pnpm",
    "package-lock.json": "npm",
    "npm-shrinkwrap.json": "npm",
    "yarn.lock": "yarn",
    "bun.lock": "bun",
    "bun.lockb": "bun-binary",
    "uv.lock": "uv",
}
UNSUPPORTED = {
    "go.mod": "Go", "Cargo.toml": "Rust", "Gemfile": "Ruby",
    "composer.json": "PHP", "poetry.lock": "Poetry", "Pipfile": "Pipenv",
    "requirements.txt": "pip (requirements.txt)",
}
VENDORED = {"node_modules", "vendor", ".venv", "venv"}
# Ignored paths that can be regenerated, so losing them is fine.
REGENERABLE = {
    "node_modules", "dist", "build", "out", ".next", ".nuxt", ".turbo",
    ".venv", "venv", "__pycache__", ".pytest_cache", ".ruff_cache",
    ".mypy_cache", "target", ".cache", "coverage", ".DS_Store",
    ".svelte-kit", ".expo", ".astro",
}
# A shell sitting at its prompt is not work; whatever it runs shows up itself.
IDLE_SHELLS = {"zsh", "-zsh", "bash", "-bash", "fish", "sh", "login"}


class Problem(Exception):
    """An expected failure with a user-facing (Spanish) message."""

    def __init__(self, message, status=common.FAILED):
        super().__init__(message)
        self.status = status


# --- git helpers -----------------------------------------------------------

def git(cwd, *args, hooks=False, timeout=600):
    argv = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false"]
    if not hooks:
        argv += ["-c", "core.hooksPath=/dev/null"]
    return common.run(argv + list(args), cwd=str(cwd), timeout=timeout)


def git_out(cwd, *args):
    """Output of a git command that must succeed."""
    result = git(cwd, *args)
    if result.returncode != 0:
        raise Problem("git %s falló: %s" % (args[0], tail(result)))
    return result.stdout


def tail(result, lines=4, width=400):
    text = (result.stderr or "").strip() or (result.stdout or "").strip()
    if result.stderr and result.stdout:
        text = (result.stdout.strip() + "\n" + result.stderr.strip()).strip()
    picked = [l.strip() for l in text.splitlines() if l.strip()][-lines:]
    # Never keep credentials that a tool may echo inside URLs.
    return re.sub(r"//[^/@\s]+@", "//***@", " | ".join(picked))[-width:]


def is_auth_error(text):
    return bool(re.search(
        r"permission denied \(publickey|authentication failed|could not read "
        r"username|E401|401 Unauthorized|gh auth login|not logged in", text, re.I))


def normalize_remote(url):
    """Same key for the ssh, https and scp forms of one remote."""
    url = url.strip()
    match = re.match(r"^[a-z+]+://(?:[^@/]+@)?([^/]+)/(.+)$", url, re.I)
    if not match or url.startswith("file:"):
        match = re.match(r"^(?:[^@/]+@)?([^/:]+):(?!//)(.+)$", url)
    if not match:
        return url.rstrip("/")
    host, path = match.group(1).lower(), match.group(2).rstrip("/")
    return "%s/%s" % (host, path[:-4] if path.endswith(".git") else path)


def github_slug(key):
    match = re.match(r"^[^/]*github[^/]*/([^/]+/[^/]+)$", key)
    return match.group(1) if match else None


# --- discovery --------------------------------------------------------------

def find_checkouts(root, max_depth=MAX_DEPTH):
    found = []

    def walk(path, depth):
        if (path / ".git").exists():
            found.append(path)
        if depth >= max_depth:
            return
        try:
            children = sorted(os.scandir(str(path)), key=lambda e: e.name)
        except OSError:
            return
        for entry in children:
            if (entry.name != ".git" and entry.name not in VENDORED
                    and entry.is_dir(follow_symlinks=False)):
                walk(Path(entry.path), depth + 1)

    walk(Path(root), 0)
    return [p for p in found if p != Path(root)]


def real(path):
    return Path(os.path.realpath(str(path)))


def inside(path, parent):
    path, parent = str(path), str(parent)
    return path == parent or path.startswith(parent.rstrip("/") + "/")


def worktree_list(checkout):
    """All worktrees of a clone; the first one is the main checkout."""
    entries = []
    for line in git_out(checkout, "worktree", "list", "--porcelain").splitlines():
        key, _, value = line.partition(" ")
        if key == "worktree":
            entries.append({"path": real(value), "head": None, "branch": None,
                            "locked": False})
        elif entries and key == "HEAD":
            entries[-1]["head"] = value
        elif entries and key == "branch":
            entries[-1]["branch"] = value
        elif entries and key in ("locked", "bare"):
            entries[-1][key] = True
    return entries


def discover_clones(root):
    """One dict per clone (shared git dir), with its origin and worktrees."""
    clones, broken = {}, []
    for checkout in find_checkouts(root):
        result = git(checkout, "rev-parse", "--git-common-dir")
        if result.returncode != 0:
            broken.append(checkout)
            continue
        common_dir = real(checkout / result.stdout.strip())
        if common_dir in clones:
            continue
        try:
            worktrees = worktree_list(checkout)
        except Problem:
            broken.append(checkout)
            continue
        url = git(checkout, "remote", "get-url", "origin")
        url = url.stdout.strip() if url.returncode == 0 else None
        clones[common_dir] = {
            "path": real(checkout), "common_dir": common_dir, "url": url,
            "key": normalize_remote(url) if url else None,
            "worktrees": worktrees,
        }
    return list(clones.values()), broken


def checkout_paths(clone):
    return sorted({clone["path"]} | {w["path"] for w in clone["worktrees"]})


def load_excludes():
    path = common.STATE_DIR / "config.json"
    if not path.exists():
        return []
    try:
        excludes = json.loads(path.read_text(encoding="utf-8")).get("exclude", [])
        if not all(isinstance(e, str) for e in excludes):
            raise ValueError
    except (OSError, ValueError, AttributeError, TypeError):
        # Ignoring a broken exclude list could touch an excluded repo.
        raise Problem("config.json no es válido; no se procesa ningún proyecto")
    return excludes


def is_excluded(clone, root, patterns):
    names = [str(p) for p in checkout_paths(clone)]
    names += [os.path.relpath(n, str(real(root))) for n in list(names)]
    if clone["key"]:
        names += [clone["key"], github_slug(clone["key"]) or clone["key"]]
    return any(fnmatch.fnmatch(n, os.path.expanduser(p))
               for n in names for p in patterns)


# --- activity of agents and processes ---------------------------------------

def parse_lsof(text):
    processes, pid, name = [], None, ""
    for line in text.splitlines():
        if line.startswith("p"):
            pid, name = int(line[1:]), ""
        elif line.startswith("c"):
            name = line[1:]
        elif line.startswith("n") and pid is not None:
            processes.append((pid, name, line[1:]))
    return processes


def busy_directories():
    """Directories with work going on, or None when that cannot be known."""
    result = common.run(["/usr/sbin/lsof", "-w", "-a", "-d", "cwd", "-u",
                         str(os.getuid()), "-Fpcn"], timeout=60)
    processes = parse_lsof(result.stdout or "")
    if not processes:
        return None
    ps = common.run(["/bin/ps", "-axo", "pid=,ppid="])
    parents = dict(tuple(map(int, l.split())) for l in ps.stdout.splitlines()
                   if len(l.split()) == 2)
    own, pid = set(), os.getpid()
    while pid > 1 and pid not in own:
        own.add(pid)
        pid = parents.get(pid, 0)
    busy = {real(cwd): name for pid, name, cwd in processes
            if pid not in own and name not in IDLE_SHELLS and cwd != "/"}
    orca = shutil.which("orca")
    if orca:
        status = common.run([orca, "worktree", "ps", "--json", "--limit", "1000"],
                            timeout=60)
        try:
            rows = json.loads(status.stdout)["result"]["worktrees"]
            for row in rows:
                working = row.get("status") == "working" or any(
                    a.get("state") != "done" for a in row.get("agents") or [])
                if working and row.get("path"):
                    busy[real(row["path"])] = "agente de Orca"
        except (ValueError, KeyError, TypeError):
            if any(name.startswith("Orca") for _, name, _ in processes):
                return None
    return busy


def busy_reason(paths, busy):
    if busy is None:
        return "no se pudo comprobar si hay agentes o procesos activos"
    for cwd, name in sorted(busy.items()):
        if any(inside(cwd, p) for p in paths):
            return "en uso (%s en %s)" % (name, cwd)
    return None


# --- versions ---------------------------------------------------------------

def parse_version(text):
    """(major, minor, patch) of a stable release, else None."""
    match = re.match(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:\.post\d+|\+[\w.]+)?$",
                     text or "")
    return tuple(int(g or 0) for g in match.groups()) if match else None


def breaking_line(v):
    """Versions sharing this are compatible (0.x minors are breaking)."""
    return v[:1] if v[0] else v[:2]


def satisfies(version, ranges):
    """npm advisory ranges: space/comma separated comparators joined by ||."""
    v = parse_version(version) or parse_version(re.split(r"[-+]", version)[0])
    if v is None:
        return False
    ops = {"<": lambda a, b: a < b, "<=": lambda a, b: a <= b,
           ">": lambda a, b: a > b, ">=": lambda a, b: a >= b,
           "=": lambda a, b: a == b, "": lambda a, b: a == b}
    for alternative in ranges.split("||"):
        comparators = re.findall(r"(<=|>=|<|>|=)?\s*v?(\d[\w.+-]*|\*)", alternative)
        ok = bool(comparators) or alternative.strip() in ("", "*")
        for op, bound in comparators:
            if bound == "*":
                continue
            parsed = parse_version(re.split(r"[-+]", bound)[0])
            if parsed is None or not ops[op](v, parsed):
                ok = False
        if ok:
            return True
    return False


def choose_update(current, releases, vulnerable, now):
    """Apply the update rule.

    releases: {version: publish timestamp or None}; vulnerable: callable.
    Returns (target or None, is_security, newest version left to notify).
    """
    cur = parse_version(current)
    if cur is None:
        return None, False, None
    newer = sorted((parse_version(v), v) for v in releases
                   if parse_version(v) and parse_version(v) > cur)
    compatible = [(p, v) for p, v in newer
                  if breaking_line(p) == breaking_line(cur) and not vulnerable(v)]
    aged = [(p, v) for p, v in compatible
            if p[:2] == cur[:2] and releases[v] is not None
            and now - releases[v] >= common.MIN_AGE_DAYS * DAY]
    security = vulnerable(current)
    target = aged[-1] if aged else None
    if security:
        if not target:
            same_minor = [c for c in compatible if c[0][:2] == cur[:2]]
            target = (same_minor or compatible or [None])[0]
    newest = newer[-1][1] if newer else None
    if newest and target and newer[-1][0][:2] <= target[0][:2]:
        newest = None
    elif newest and not target and newer[-1][0][:2] == cur[:2]:
        newest = None  # only a patch that is still too young
    return (target[1] if target else None), security, newest


class Registry:
    """Publish times and advisories from the public registries."""

    def __init__(self):
        self.cache = {}

    def releases(self, ecosystem, name):
        key = (ecosystem, name)
        if key not in self.cache:
            self.cache[key] = (self._pypi if ecosystem == "uv" else self._npm)(name)
        return self.cache[key]

    def _npm(self, name):
        # Through npm so private registries and tokens in ~/.npmrc work.
        result = common.run(["npm", "view", name, "time", "versions", "--json"],
                            cwd=tempfile.gettempdir(), timeout=90)
        try:
            data = json.loads(result.stdout)
            times = data.get("time") or {}
            versions = data["versions"]
            versions = [versions] if isinstance(versions, str) else versions
            return {v: iso_time(times.get(v)) for v in versions}
        except (ValueError, KeyError, TypeError, AttributeError):
            return None

    def _pypi(self, name):
        data = fetch_json("https://pypi.org/pypi/%s/json" % name)
        if data is None:
            return None
        out = {}
        for version, files in data.get("releases", {}).items():
            live = [f for f in files if not f.get("yanked")]
            if live:
                out[version] = min(filter(None, (iso_time(
                    f.get("upload_time_iso_8601")) for f in live)), default=None)
        return out

    def advisories(self, ecosystem, resolved):
        """{name: [(severity, predicate(version))]} or None if unavailable."""
        if ecosystem == "uv":
            return self._pypi_advisories(resolved)
        out, names = {}, sorted(resolved)
        for start in range(0, len(names), 400):
            payload = {n: sorted(resolved[n]) for n in names[start:start + 400]}
            data = fetch_json(
                "https://registry.npmjs.org/-/npm/v1/security/advisories/bulk",
                payload)
            if data is None:
                return None
            for name, entries in data.items():
                out[name] = [
                    (e.get("severity", "?"),
                     lambda v, r=e.get("vulnerable_versions", "*"): satisfies(v, r))
                    for e in entries]
        return out

    def _pypi_advisories(self, resolved):
        pairs = [(n, v) for n in sorted(resolved) for v in sorted(resolved[n])]

        def one(pair):
            return pair, fetch_json("https://pypi.org/pypi/%s/%s/json" % pair)

        out = {}
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            for (name, version), data in pool.map(one, pairs):
                for vuln in (data or {}).get("vulnerabilities") or []:
                    if vuln.get("withdrawn"):
                        continue
                    fixed = [parse_version(f) for f in vuln.get("fixed_in") or []]
                    fixed = [f for f in fixed if f]

                    def affected(v, bad=version, fixed=fixed):
                        p, b = parse_version(v), parse_version(bad)
                        if p is None or b is None:
                            return v == bad
                        later = [f for f in fixed if f > b]
                        return p == b or (p > b and (not later or p < min(later)))

                    out.setdefault(name, []).append(("?", affected))
        return out


def iso_time(text):
    match = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)", text or "")
    if not match:
        return None
    import calendar
    return calendar.timegm(time.strptime(match.group(1), "%Y-%m-%dT%H:%M:%S"))


def fetch_json(url, payload=None):
    body = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json", "User-Agent": "dotfiles-updates"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read().decode())
    except (OSError, ValueError, urllib.error.URLError):
        return None


# --- manifests and lockfiles ------------------------------------------------

def read_files(repo, ref):
    """(list of tracked paths, reader) for a commit, without a checkout."""
    paths = git_out(repo, "ls-tree", "-r", "-z", "--name-only", ref).split("\0")
    paths = [p for p in paths if p and not VENDORED & set(p.split("/")[:-1])]
    known = set(paths)

    def read(path):
        return git_out(repo, "show", "%s:%s" % (ref, path)) if path in known else None

    return paths, read


def load_json(text):
    try:
        data = json.loads(text or "")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def find_projects(paths, read):
    """Lockfile roots as dicts, plus reasons for what is not supported."""
    by_dir = {}
    for path in paths:
        by_dir.setdefault(posixpath.dirname(path), set()).add(posixpath.basename(path))
    projects, skipped = [], []
    for directory, names in sorted(by_dir.items()):
        label = directory or "."
        locks = [n for n in LOCKFILES if n in names]
        if len({LOCKFILES[n] for n in locks}) > 1:
            declared = str(load_json(read(posixpath.join(directory, "package.json")))
                           .get("packageManager", "")).split("@")[0]
            locks = [n for n in locks if LOCKFILES[n] == declared]
            if not locks:
                skipped.append("%s: varios lockfiles y sin packageManager" % label)
        if locks and LOCKFILES[locks[0]] == "bun-binary":
            skipped.append("%s: bun.lockb binario no soportado" % label)
        elif locks:
            projects.append({"dir": directory, "manager": LOCKFILES[locks[0]],
                             "lock": posixpath.join(directory, locks[0]),
                             "manifests": []})
        for name, language in UNSUPPORTED.items():
            if name in names:
                skipped.append("%s: %s no soportado" % (label, language))
    roots = sorted((p["dir"] for p in projects), key=len, reverse=True)
    for path in paths:
        if posixpath.basename(path) not in ("package.json", "pyproject.toml"):
            continue
        directory = posixpath.dirname(path)
        owner = next((r for r in roots if not r or inside(directory, r)), None)
        for project in projects:
            if project["dir"] == owner and path.endswith("package.json") \
                    and project["manager"] != "uv":
                project["manifests"].append(path)
        if owner is None:
            manifest = load_json(read(path)) if path.endswith(".json") else {}
            if manifest.get("dependencies") or manifest.get("devDependencies"):
                skipped.append("%s: package.json sin lockfile" % (directory or "."))
    return projects, skipped


def parse_lock(manager, text, directory_manifests=()):
    """(resolved {name: {versions}}, lookup(importer, name, spec) -> version)."""
    resolved, direct = {}, {}

    def add(name, version):
        if name and parse_version(re.split(r"[-+(]", version)[0]):
            resolved.setdefault(name, set()).add(version)

    if manager == "npm":
        data = load_json(text)
        packages = data.get("packages")
        if packages:
            for key, info in packages.items():
                if "node_modules/" in key and info.get("version") and not info.get("link"):
                    add(info.get("name") or key.rsplit("node_modules/", 1)[1],
                        info["version"])

            def lookup(importer, name, spec):
                for base in ([importer + "/"] if importer else []) + [""]:
                    info = packages.get("%snode_modules/%s" % (base, name))
                    if info:
                        return info.get("version")
            return resolved, lookup
        top = data.get("dependencies") or {}

        def walk(deps):
            for name, info in deps.items():
                add(name, info.get("version", ""))
                walk(info.get("dependencies") or {})
        walk(top)
        return resolved, lambda i, n, s: (top.get(n) or {}).get("version")

    if manager == "pnpm":
        section = importer = name = None
        for line in text.splitlines():
            indent = len(line) - len(line.lstrip(" "))
            body = line.strip()
            if not body:
                continue
            key = body.split(": ")[0].rstrip(":").strip("'\"")
            if indent == 0:
                section = key
                importer = "" if section in (
                    "dependencies", "devDependencies", "optionalDependencies") else None
            elif section == "importers":
                if indent == 2:
                    importer = "" if key == "." else key
                elif indent == 6:
                    name = key
                elif indent == 8 and key == "version":
                    version = body.split(": ", 1)[1].strip("'\"").split("(")[0]
                    direct[(importer, name)] = version
            elif section in ("packages", "snapshots") and indent == 2:
                match = re.match(r"^/?((?:@[^/]+/)?[^@/(]+)[@/](\d[^(:_]*)", key)
                if match:
                    add(match.group(1), match.group(2))
        return resolved, lambda i, n, s: direct.get((i, n))

    if manager == "yarn":
        specs = []
        for line in text.splitlines():
            if line and not line.startswith((" ", "#")) and line.endswith(":"):
                specs = [s.strip().strip('"') for s in line[:-1].strip('"').split(",")]
                continue
            match = re.match(r'^  version:? "?([^"\s]+)"?$', line)
            if match:
                for entry in specs:
                    at = entry.find("@", 1)
                    if at > 0:
                        spec = entry[at + 1:]
                        spec = spec[4:] if spec.startswith("npm:") else spec
                        direct[(entry[:at], spec)] = match.group(1)
                        add(entry[:at], match.group(1))
        return resolved, lambda i, n, s: direct.get((n, s))

    if manager == "bun":
        for key, entry in re.findall(r'^\s+"([^"]+)": \["([^"]+)"', text, re.M):
            at = entry.rfind("@")
            if at > 0:
                add(entry[:at], entry[at + 1:])
                direct[key] = entry[at + 1:]
        return resolved, lambda i, n, s: direct.get(n)

    raise Problem("gestor desconocido: %s" % manager)


def parse_uv_lock(text):
    """(resolved, [(name, specifier)] of the direct dependencies)."""
    resolved, direct = {}, []
    for block in re.split(r"^\[\[package\]\]\s*$", text, flags=re.M)[1:]:
        name = re.search(r'^name = "([^"]+)"', block, re.M)
        version = re.search(r'^version = "([^"]+)"', block, re.M)
        local = re.search(r"^source = \{ (editable|virtual|directory|git|path)",
                          block, re.M)
        if name and version and not local:
            resolved.setdefault(name.group(1), set()).add(version.group(1))
        if local and local.group(1) in ("editable", "virtual"):
            metadata = block.partition("[package.metadata]")[2]
            direct += re.findall(
                r'\{ name = "([^"]+)"[^}]*?specifier = "([^"]*)"', metadata)
    return resolved, direct


SPEC_RE = re.compile(r"^(\^|~|>=|=|v)?\s*(\d+(?:\.\d+){0,2}(?:[-+][\w.]+)?)$")
SECTIONS = ("dependencies", "devDependencies", "optionalDependencies")


def catalog_entries(text):
    """(line index, name, spec) for pnpm-workspace.yaml catalog(s) entries."""
    inside_catalog = False
    for index, line in enumerate((text or "").splitlines()):
        if line and not line.startswith((" ", "#")):
            inside_catalog = line.split(":")[0] in ("catalog", "catalogs")
        elif inside_catalog:
            match = re.match(r"""^\s+['"]?([^'":#\s]+)['"]?:\s+['"]?([^'"#]+?)['"]?\s*(#.*)?$""",
                             line)
            if match:
                yield index, match.group(1), match.group(2)


def direct_dependencies(project, read):
    """[{name, spec, current, file, pinned}] plus the lock's resolved map."""
    lock = read(project["lock"]) or ""
    manager = project["manager"]
    if manager == "uv":
        resolved, declared = parse_uv_lock(lock)
        deps = []
        for name, spec in sorted(set(declared)):
            versions = [v for v in resolved.get(name, ()) if parse_version(v)]
            if versions:
                deps.append({"name": name, "spec": spec, "file": None,
                             "current": max(versions, key=parse_version),
                             "pinned": spec.startswith("==")})
        return deps, resolved

    resolved, lookup = parse_lock(manager, lock)
    deps = []

    def consider(name, spec, path, importer, current=None):
        match = SPEC_RE.match(str(spec).strip())
        if not match or not re.match(r"^(@[\w.-]+/)?[\w][\w.-]*$", name):
            return  # workspace:, file:, git, aliases, complex ranges
        current = current or lookup(importer, name, spec) or match.group(2)
        deps.append({"name": name, "spec": spec, "file": path,
                     "current": current.split("(")[0],
                     "pinned": match.group(1) in (None, "=", "v")})

    for path in project["manifests"]:
        manifest = load_json(read(path))
        importer = posixpath.relpath(posixpath.dirname(path) or ".",
                                     project["dir"] or ".")
        importer = "" if importer == "." else importer
        for section in SECTIONS:
            for name, spec in (manifest.get(section) or {}).items():
                consider(name, spec, path, importer)
    if manager == "pnpm":
        path = posixpath.join(project["dir"], "pnpm-workspace.yaml")
        for _, name, spec in catalog_entries(read(path)):
            known = resolved.get(name) or set()
            floor = SPEC_RE.match(spec)
            same = [v for v in known if floor and parse_version(v)
                    and breaking_line(parse_version(v)) ==
                    breaking_line(parse_version(floor.group(2)) or (0, 0, 0))]
            consider(name, spec, path, "",
                     max(same, key=parse_version) if same else None)
    return deps, resolved


def analyze(repo, ref, registry, now=None):
    """Decide what to update in one commit of a repo. Reads only."""
    now = now or time.time()
    paths, read = read_files(repo, ref)
    projects, skipped = find_projects(paths, read)
    plan = {"projects": [], "changes": [], "notes": [], "skipped": skipped}
    for project in projects:
        label = project["dir"] or "."
        deps, resolved = direct_dependencies(project, read)
        advisories = registry.advisories(project["manager"], resolved)
        if advisories is None:
            plan["notes"].append((common.FAILED, "auditoría", label,
                                  "no se pudo consultar avisos de seguridad", False))
            advisories = {}

        def vulnerable(name, version):
            return any(test(version) for _, test in advisories.get(name, []))

        names = sorted({d["name"] for d in deps})
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            releases = dict(zip(names, pool.map(
                lambda n: registry.releases(project["manager"], n), names)))
        majors, unknown, handled = [], [], set()
        for dep in deps:
            name, current = dep["name"], dep["current"]
            bad = vulnerable(name, current)
            if bad:
                handled.add((name, current))
            if releases[name] is None:
                if bad:
                    plan["notes"].append((common.NOTIFY, name, label,
                                          "vulnerable y sin datos del registro", True))
                else:
                    unknown.append(name)
                continue
            target, security, newest = choose_update(
                current, releases[name], lambda v: vulnerable(name, v), now)
            if target and dep["pinned"]:
                plan["notes"].append((common.NOTIFY, name, label,
                                      "versión fijada; disponible %s" % target, security))
            elif target:
                change = dict(dep, to=target, security=security, project=project["dir"])
                if change not in plan["changes"]:
                    plan["changes"].append(change)
            elif security:
                plan["notes"].append((
                    common.NOTIFY, name, label,
                    "%s vulnerable; sin arreglo compatible (última %s)"
                    % (current, newest or "ninguna"), True))
            if newest and not (security and not target):
                majors.append("%s %s → %s" % (name, current, newest))
        transitive = sorted({
            "%s@%s" % (n, v) for n in advisories for v in resolved.get(n, ())
            if (n, v) not in handled and vulnerable(n, v)})
        if transitive:
            plan["notes"].append((
                common.NOTIFY, "avisos transitivos", label,
                "%d paquetes indirectos vulnerables: %s"
                % (len(transitive), summarize(transitive)), True))
        if majors:
            plan["notes"].append((
                common.NOTIFY, "versiones minor/major", label,
                "%d: %s" % (len(set(majors)), summarize(sorted(set(majors)))), False))
        if unknown:
            plan["notes"].append((
                common.NOTIFY, "sin datos del registro", label,
                summarize(unknown), False))
        plan["projects"].append(project)
    plan["notes"] = list(dict.fromkeys(plan["notes"]))
    return plan


def summarize(items, limit=6):
    more = len(items) - limit
    return ", ".join(items[:limit]) + (" y %d más" % more if more > 0 else "")


# --- applying ----------------------------------------------------------------

def node_bin_dir(directory, root):
    """bin of the Node version the repo asks for; None if it asks for none."""
    wanted, current = None, Path(directory)
    while wanted is None and inside(current, root):
        for name in (".nvmrc", ".node-version", ".tool-versions"):
            path = current / name
            if path.is_file():
                text = path.read_text(encoding="utf-8").strip()
                if name == ".tool-versions":
                    match = re.search(r"^node(?:js)?\s+(\S+)", text, re.M)
                    text = match.group(1) if match else ""
                if text:
                    wanted = text
                    break
        current = current.parent
    if wanted is None:
        return None
    match = re.match(r"^v?(\d+(?:\.\d+){0,2})$", wanted)
    installed = []
    for base in (Path.home() / ".nvm/versions/node",
                 Path.home() / ".local/share/mise/installs/node"):
        for path in base.glob("*"):
            version = parse_version(path.name)
            if version and path.name.count(".") == 2 and (path / "bin/node").exists():
                installed.append((version, path / "bin"))
    if match:
        prefix = tuple(int(x) for x in match.group(1).split("."))
        fits = [i for i in installed if i[0][:len(prefix)] == prefix]
        if fits:
            return max(fits)[1]
    raise Problem("falta Node %s (nvm install %s)" % (wanted[:30], wanted[:30]),
                  common.MANUAL)


def clean_env(bin_dir, sandbox_home=None):
    """Allowlisted environment: no tokens, agent sockets or shell secrets."""
    keep = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "TMPDIR")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    if bin_dir:
        env["PATH"] = "%s:%s" % (bin_dir, env.get("PATH", ""))
    env.update({
        "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0",
        "YARN_ENABLE_SCRIPTS": "0",
        "YARN_ENABLE_IMMUTABLE_INSTALLS": "false",
        "npm_config_verify_deps_before_run": "false",
        "pnpm_config_verify_deps_before_run": "false",
    })
    if sandbox_home:
        # Repository code runs here: hide ~/.npmrc, ~/.ssh and friends from
        # tools that look them up through HOME.
        real_home = Path.home()
        env["COREPACK_HOME"] = os.environ.get(
            "COREPACK_HOME", str(real_home / ".cache/node/corepack"))
        env["UV_CACHE_DIR"] = str(real_home / ".cache/uv")
        env["HOME"] = str(sandbox_home)
    return env


def manager_argv(project_dir, manager):
    declared = str(load_json(read_text(Path(project_dir) / "package.json"))
                   .get("packageManager", "")).split("@")[0]
    if manager in ("pnpm", "yarn") and declared == manager and shutil.which("corepack"):
        return ["corepack", manager]
    return [manager]


def read_text(path):
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def install_argv(directory, manager):
    base = manager_argv(directory, manager)
    if manager == "pnpm":
        return base + ["install", "--ignore-scripts", "--ignore-pnpmfile",
                       "--no-frozen-lockfile"]
    if manager == "npm":
        return base + ["install", "--ignore-scripts", "--no-audit", "--no-fund"]
    if manager == "yarn":
        if (Path(directory) / ".yarnrc.yml").exists():
            return base + ["install", "--mode=skip-build"]
        return base + ["install", "--ignore-scripts", "--non-interactive"]
    return base + ["install", "--ignore-scripts"]


def edit_manifests(clone_dir, changes):
    """Rewrite only the version specifiers, keeping file formatting."""
    for change in changes:
        path = Path(clone_dir) / change["file"]
        if path.is_symlink() or not inside(real(path), real(clone_dir)):
            raise Problem("%s apunta fuera del repo" % change["file"])
        text = path.read_text(encoding="utf-8")
        prefix = SPEC_RE.match(change["spec"].strip()).group(1) or ""
        new_spec = prefix + change["to"]
        if path.name == "pnpm-workspace.yaml":
            lines = text.split("\n")
            for index, name, spec in list(catalog_entries(text)):
                if name == change["name"] and spec == change["spec"]:
                    lines[index] = lines[index].replace(spec, new_spec, 1)
            updated = "\n".join(lines)
        else:
            entry = re.compile(r'("%s"\s*:\s*)"%s"' % (
                re.escape(change["name"]), re.escape(change["spec"])))
            updated = re.sub(
                r'"(?:%s)"\s*:\s*\{[^{}]*\}' % "|".join(SECTIONS),
                lambda block: entry.sub(
                    lambda m: '%s"%s"' % (m.group(1), new_spec), block.group(0)),
                text)
        if updated == text and new_spec != change["spec"]:
            raise Problem("no se pudo editar %s en %s" % (change["name"], change["file"]))
        path.write_text(updated, encoding="utf-8")


def check_scripts(directory, project):
    """[(cwd, script name)] of build and test scripts, root first."""
    directory = Path(directory)

    def scripts_of(manifest_dir):
        scripts = load_json(read_text(manifest_dir / "package.json")).get("scripts") or {}
        return [(manifest_dir, n) for n in ("build", "test")
                if scripts.get(n) and "no test specified" not in scripts[n]]

    root = directory / project["dir"]
    found = scripts_of(root)
    if found:
        return found
    for manifest in project["manifests"]:
        found += scripts_of((directory / manifest).parent)
    return found


def run_step(argv, cwd, env, what, timeout=1800):
    result = common.run(argv, cwd=str(cwd), env=env, inherit_env=False,
                        timeout=timeout)
    if result.returncode != 0:
        output = (result.stdout or "") + (result.stderr or "")
        if is_auth_error(output):
            raise Problem("%s: falta autenticación en el registro" % what, common.MANUAL)
        if re.search(r"ERESOLVE|peer dep", output, re.I):
            raise Problem("%s: conflicto de peer dependencies: %s" % (what, tail(result)))
        raise Problem("%s falló: %s" % (what, tail(result)))
    return (result.stdout or "") + (result.stderr or "")


def update_project(clone_dir, project, changes, sandbox_home):
    """Edit, install and verify one lockfile root. Returns the checks run."""
    directory = Path(clone_dir) / project["dir"]
    manager = project["manager"]
    bin_dir = node_bin_dir(directory, clone_dir) if manager != "uv" else None
    env, test_env = clean_env(bin_dir), clean_env(bin_dir, sandbox_home)
    checks = []
    if manager == "uv":
        argv = ["uv", "lock"]
        for change in changes:
            argv += ["--upgrade-package", "%s==%s" % (change["name"], change["to"])]
        run_step(argv, directory, env, "uv lock")
        run_step(["uv", "sync", "--locked", "--no-build", "--no-install-project"],
                 directory, env, "uv sync")
        if "pytest" in parse_uv_lock(read_text(directory / "uv.lock"))[0]:
            run_step(["uv", "run", "--locked", "pytest", "-q"], directory,
                     test_env, "pytest")
            checks.append("pytest")
        return checks

    edit_manifests(clone_dir, changes)
    output = run_step(install_argv(directory, manager), directory, env,
                      "%s install" % manager)
    unmet = output[output.lower().find("unmet peer"):] if "unmet peer" in output.lower() else ""
    broken = [c["name"] for c in changes if c["name"] in unmet]
    if broken:
        raise Problem("conflicto de peer dependencies: %s" % summarize(broken))
    lock = read_text(Path(clone_dir) / project["lock"])
    resolved = parse_lock(manager, lock)[0]
    for change in changes:
        if change["to"] not in resolved.get(change["name"], ()):
            raise Problem("el lockfile no quedó en %s@%s" % (change["name"], change["to"]))
    for cwd, script in check_scripts(clone_dir, project):
        run_step(manager_argv(directory, manager) + ["run", script], cwd,
                 test_env, "%s run %s" % (manager, script))
        checks.append("%s (%s)" % (script, os.path.relpath(str(cwd), str(clone_dir))))
    return checks


def gh(*args, cwd=None):
    result = common.run(["gh"] + list(args), cwd=cwd, timeout=120)
    if result.returncode != 0:
        if is_auth_error(result.stderr) or result.returncode == 4:
            raise Problem("gh sin autenticación", common.MANUAL)
        raise Problem("gh %s %s falló: %s" % (args[0], args[1], tail(result)))
    return result.stdout


def check_github(slug):
    """(default branch, url of an open weekly PR or None); raises if no push."""
    info = json.loads(gh("repo", "view", slug, "--json",
                         "viewerPermission,defaultBranchRef,isArchived"))
    if info.get("isArchived"):
        raise Problem("repositorio archivado en GitHub", common.NOTIFY)
    if info.get("viewerPermission") not in ("ADMIN", "MAINTAIN", "WRITE"):
        raise Problem("sin permiso de push; solo aviso", common.NOTIFY)
    prs = json.loads(gh("pr", "list", "-R", slug, "--state", "open", "--limit",
                        "200", "--json", "headRefName,url,isCrossRepository"))
    existing = next((p["url"] for p in prs if p["headRefName"].startswith(
        BRANCH_PREFIX) and not p.get("isCrossRepository")), None)
    return info["defaultBranchRef"]["name"], existing


def prepare_clone(clone, destination, default_branch):
    """Fresh clone of the remote, borrowing objects from the user's copy."""
    result = git(clone["path"].parent, "clone", "--quiet", "--reference-if-able",
                 str(clone["common_dir"]), "--dissociate", "--branch",
                 default_branch, "--single-branch", "--", clone["url"],
                 str(destination), timeout=900)
    if result.returncode != 0:
        status = common.MANUAL if is_auth_error(result.stderr) else common.FAILED
        raise Problem("no se pudo clonar: %s" % tail(result), status)
    # Per-directory identity (includeIf) does not apply under STATE_DIR.
    for key in ("user.name", "user.email", "user.signingkey", "core.sshCommand"):
        value = git(clone["path"], "config", "--get", key).stdout.strip()
        if value:
            git_out(destination, "config", key, value)


def pr_body(changes, checks):
    lines = ["Weekly dependency update (security fixes and patch releases at least "
             "%d days old)." % common.MIN_AGE_DAYS, ""]
    lines += ["- `%s` %s → %s%s" % (c["name"], c["current"], c["to"],
                                    " (security)" if c["security"] else "")
              for c in changes]
    lines += ["", "Verified: %s" % (", ".join(checks) if checks else
                                    "install only (no build or test scripts)")]
    return "\n".join(lines)


def apply_updates(clone, registry, today=None):
    """Clone, analyze, update, verify, push and open the PR.

    Returns (plan, pr url, reason it was not applied or None).
    """
    slug = github_slug(clone["key"])
    if not slug:
        raise Problem("remoto fuera de GitHub; solo aviso", common.NOTIFY)
    default_branch, existing = check_github(slug)
    branch = BRANCH_PREFIX + (today or time.strftime("%Y-%m-%d"))
    work_root = common.STATE_DIR / "worktrees"
    work_root.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix="dev-", dir=str(work_root)))
    try:
        destination, home = temp / "repo", temp / "home"
        home.mkdir()
        prepare_clone(clone, destination, default_branch)
        plan = analyze(destination, "HEAD", registry)
        if existing:
            return plan, existing, Problem("ya hay un PR semanal abierto: %s" % existing,
                                           common.SKIPPED)
        if not plan["changes"]:
            return plan, None, None
        try:
            if git_out(destination, "ls-remote", "--heads", "origin", branch).strip():
                raise Problem("la rama %s ya existe sin PR abierto" % branch, common.MANUAL)
            git_out(destination, "switch", "-q", "-c", branch)
            checks, files = [], []
            for project in plan["projects"]:
                changes = [c for c in plan["changes"] if c["project"] == project["dir"]]
                if not changes:
                    continue
                checks += update_project(destination, project, changes, home)
                files += [project["lock"]] + [c["file"] for c in changes if c["file"]]
            # Only manifests and lockfile: build output never gets committed.
            git_out(destination, "add", "--", *sorted(set(files)))
            if not git_out(destination, "diff", "--cached", "--name-only").strip():
                raise Problem("la actualización no produjo cambios")
            title = "chore(deps): weekly security and patch updates"
            git_out(destination, "commit", "-q", "-m", title)
            # Explicit refspec to our own branch: never the default branch.
            push = git(destination, "push", "origin",
                       "HEAD:refs/heads/%s" % branch)
            if push.returncode != 0:
                status = common.MANUAL if is_auth_error(push.stderr) else common.FAILED
                if re.search(r"403|permission to .* denied", push.stderr, re.I):
                    status = common.NOTIFY
                raise Problem("push falló: %s" % tail(push), status)
            url = gh("pr", "create", "-R", slug, "--base", default_branch,
                     "--head", branch, "--title", title, "--body",
                     pr_body(plan["changes"], checks), cwd=str(destination)).strip()
            return plan, url, None
        except Problem as problem:
            return plan, None, problem
    finally:
        shutil.rmtree(str(temp), ignore_errors=True)


def default_ref(repo):
    """Best local knowledge of the remote default branch (may be stale)."""
    head = git(repo, "symbolic-ref", "-q", "refs/remotes/origin/HEAD").stdout.strip()
    for ref in (head, "refs/remotes/origin/main", "refs/remotes/origin/master"):
        if ref and git(repo, "rev-parse", "-q", "--verify", ref + "^{commit}").returncode == 0:
            return ref
    return None


def report_plan(report, repo_name, plan, status, reason=""):
    for change in plan["changes"]:
        place = change["project"] or "."
        report.item(change["name"], status,
                    "; ".join(filter(None, [place if place != "." else "", reason])),
                    repo=repo_name, old=change["current"], new=change["to"],
                    security=change["security"])
    for status_, name, place, text, security in plan["notes"]:
        report.item(name, status_, text if place == "." else "%s: %s" % (place, text),
                    repo=repo_name, security=security)
    for text in plan["skipped"]:
        report.item(repo_name, common.SKIPPED, text, repo=repo_name)


def add_auth_action(report):
    if not any(a["id"] == "gh-auth" for a in report.data["actions"]):
        report.action("gh-auth", "Iniciar sesión en GitHub", ["gh", "auth", "login"],
                      "Falló la autenticación (si usas varias cuentas: gh auth switch)")


def process_group(group, report, registry, apply, busy_fn):
    """One remote, however many local clones it has."""
    clone = group[0]
    slug = clone["key"] and (github_slug(clone["key"]) or clone["key"])
    name = slug or clone["path"].name
    if not clone["url"]:
        report.item(name, common.SKIPPED, "sin remoto origin", repo=name)
        return
    paths = [p for c in group for p in checkout_paths(c)]
    reason = busy_reason(paths, busy_fn())
    if reason:
        report.item(name, common.SKIPPED, reason, repo=name)
        return
    ref = default_ref(clone["path"])
    if not apply:
        if not ref:
            report.item(name, common.SKIPPED, "sin referencia local de origin", repo=name)
            return
        report_plan(report, name, analyze(clone["path"], ref, registry),
                    common.WOULD_UPDATE)
        return
    # Cheap look at the local ref first, so untouched repos are not cloned.
    if ref:
        stale = analyze(clone["path"], ref, registry)
        if not stale["projects"]:
            report_plan(report, name, stale, common.SKIPPED)
            return
    try:
        plan, url, problem = apply_updates(clone, registry)
    except Problem as error:
        if error.status == common.MANUAL:
            add_auth_action(report)
        if error.status == common.NOTIFY and ref:
            report_plan(report, name, stale, common.NOTIFY, str(error))
        report.item(name, error.status, str(error), repo=name)
        return
    if problem:
        report_plan(report, name, plan, problem.status, str(problem))
        if not plan["changes"]:
            report.item(name, problem.status, str(problem), repo=name)
        if problem.status == common.MANUAL and re.search("autentic|publickey", str(problem)):
            add_auth_action(report)
    else:
        report_plan(report, name, plan, common.UPDATED, "PR: %s" % url if url else "")


# --- archive ----------------------------------------------------------------

def ignored_losses(worktree):
    out = git_out(worktree, "ls-files", "-z", "--others", "--ignored",
                  "--exclude-standard", "--directory").split("\0")
    return [p for p in out if p and not REGENERABLE & set(p.rstrip("/").split("/"))]


def last_activity(clone, worktrees):
    result = git(clone["path"], "log", "--all", "-1", "--format=%ct")
    newest = float(result.stdout.strip() or 0)
    for worktree in worktrees:
        names = git_out(worktree, "ls-files", "-z", "--cached", "--others",
                        "--exclude-standard").split("\0")
        for name in names + ignored_losses(worktree):
            if not name or name.endswith(".DS_Store"):
                continue
            try:
                newest = max(newest, os.lstat(str(worktree / name)).st_mtime)
            except OSError:
                pass
    return newest


def unit_of(clone, path=None):
    """Worktrees that archiving `path` removes: all of them for the main one."""
    main = clone["worktrees"][0]["path"]
    if path is None or path == main:
        return clone["worktrees"]
    return [w for w in clone["worktrees"] if w["path"] == path]


def inspect_unit(clone, path=None):
    """What would be lost or must be pushed before removing a checkout."""
    entries = unit_of(clone, path)
    whole = path is None or path == clone["worktrees"][0]["path"]
    state = {"blockers": [], "branches": [], "tags": [], "ignored": [],
             "worktrees": [w["path"] for w in entries if w["path"].is_dir()]}
    blockers = state["blockers"]
    repo = clone["path"] if path is None else path
    if not clone["url"]:
        blockers.append("sin remoto origin")
    for entry in entries:
        where = entry["path"]
        if entry["locked"]:
            blockers.append("worktree bloqueado o bare: %s" % where)
        if not where.is_dir():
            blockers.append("worktree desaparecido: %s (git worktree prune)" % where)
            continue
        if git_out(where, "status", "--porcelain", "--untracked-files=all",
                   "--ignore-submodules=none").strip():
            blockers.append("cambios sin commit o archivos sin seguimiento en %s" % where)
        if any(l[:1].islower() or l[:1] == "S"
               for l in git_out(where, "ls-files", "-v").splitlines()):
            blockers.append("archivos marcados assume-unchanged/skip-worktree en %s" % where)
        if any(l.startswith("160000") for l in
               git_out(where, "ls-files", "--stage").splitlines()):
            blockers.append("tiene submódulos; revisar a mano: %s" % where)
        if not entry["branch"] and entry["head"]:
            if git_out(where, "rev-list", "-1", "HEAD", "--not",
                       "--remotes=origin").strip():
                blockers.append("HEAD suelto con commits sin subir en %s" % where)
        state["ignored"] += [str(where / p) for p in ignored_losses(where)]
        # A repository nested inside would be carried away unchecked.
        for nested in find_checkouts(where):
            if real(nested) not in state["worktrees"]:
                blockers.append("contiene otro repositorio: %s" % nested)
    if not whole:
        return state
    if git_out(repo, "stash", "list").strip():
        blockers.append("hay stashes")
    branches = git_out(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads")
    for branch in branches.split():
        count = int(git_out(repo, "rev-list", "--count", "refs/heads/" + branch,
                            "--not", "--remotes=origin").strip())
        if count:
            state["branches"].append((branch, count))
    other = git_out(repo, "for-each-ref", "--format=%(refname)").split()
    other = [r for r in other if not r.startswith(
        ("refs/heads/", "refs/remotes/", "refs/tags/", "refs/stash"))]
    for ref in other:
        if git_out(repo, "rev-list", "-1", ref, "--not", "--remotes=origin",
                   "--branches", "--tags").strip():
            blockers.append("commits solo en %s" % ref)
    for tag in git_out(repo, "tag", "--list").split():
        if git_out(repo, "rev-list", "-1", "refs/tags/" + tag, "--not",
                   "--remotes=origin").strip():
            state["tags"].append(tag)
    return state


def live_unpushed(clone):
    """Tracking refs may be stale: compare with what the remote has right now."""
    shas = set(remote_refs(clone["path"]).values())
    known = [s for s in sorted(shas) if git(
        clone["path"], "cat-file", "-e", s + "^{commit}").returncode == 0]
    return bool(git_out(clone["path"], "rev-list", "-1", "--branches", "--tags",
                        "--not", *known).strip())


def propose_archives(clones, report, root, busy=None, now=None,
                     idle_days=IDLE_DAYS):
    now = now or time.time()
    for clone in clones:
        try:
            main = clone["worktrees"][0]["path"]
            # Never propose a folder outside the dev root, or one in use.
            if not inside(main, real(root)) or (
                    busy and busy_reason(checkout_paths(clone), busy)):
                continue
            present = [w["path"] for w in clone["worktrees"] if w["path"].is_dir()]
            newest = last_activity(clone, present)
            # A clone nested in this one counts as its activity too.
            for other in clones:
                if other is not clone and any(inside(other["path"], p) for p in present):
                    newest = max(newest, last_activity(other, [other["path"]]))
            if now - newest < idle_days * DAY:
                continue
            state = inspect_unit(clone)
        except (Problem, ValueError) as error:
            report.item(clone["path"].name, common.FAILED,
                        "no se pudo revisar para archivar: %s" % error)
            continue
        notes = list(state["blockers"])
        notes += ["rama %s: %d commits sin subir" % b for b in state["branches"]]
        notes += ["etiqueta sin subir: %s" % t for t in state["tags"]]
        if len(present) > 1:
            notes.append("incluye worktrees: %s" % ", ".join(map(str, present[1:])))
        safe = not (state["blockers"] or state["branches"] or state["tags"])
        if safe:
            try:
                if live_unpushed(clone):
                    safe = False
                    notes.append("el remoto actual ya no contiene todos los commits")
            except Problem as error:
                safe = False
                notes.append(str(error))
        if state["ignored"]:
            notes.append("se perderían archivos ignorados: %s"
                         % summarize(state["ignored"], 10))
        report.archive(str(main), newest, safe, "; ".join(notes))


def remote_refs(repo):
    result = git(repo, "ls-remote", "origin", hooks=True)
    if result.returncode != 0:
        raise Problem("no se puede leer el remoto: %s" % tail(result))
    return dict(reversed(l.split("\t", 1)) for l in result.stdout.splitlines())


def refresh_tracking(repo):
    """Explicit refspec, so single-branch clones see every remote branch."""
    result = git(repo, "fetch", "--prune", "--no-tags", "origin",
                 "+refs/heads/*:refs/remotes/origin/*", hooks=True, timeout=1800)
    if result.returncode != 0:
        raise Problem("fetch falló: %s" % tail(result))


def trash_destination(path, trash):
    destination, n = trash / path.name, 1
    while os.path.lexists(str(destination)):
        n += 1
        destination = trash / ("%s %d-%d" % (path.name, int(time.time()), n))
    return destination


def archive(path, ask=input, say=print, trash=None, busy_fn=busy_directories):
    """Interactive: push what is missing, verify, move the folder to the Trash."""
    trash = Path(trash or TRASH_DIR)
    path = real(os.path.expanduser(str(path)))
    top = git(path, "rev-parse", "--show-toplevel") if path.is_dir() else None
    if not top or top.returncode != 0 or real(top.stdout.strip()) != path:
        say("No es la carpeta raíz de un repositorio: %s" % path)
        return False
    try:
        common_dir = real(path / git_out(path, "rev-parse", "--git-common-dir").strip())
        url = git(path, "remote", "get-url", "origin")
        clone = {"path": path, "common_dir": common_dir,
                 "url": url.stdout.strip() if url.returncode == 0 else None,
                 "worktrees": worktree_list(path)}
        main = clone["worktrees"][0]["path"]
        linked = path != main
        if clone["url"]:
            refresh_tracking(path)
        state = inspect_unit(clone, path)
        folders = state["worktrees"]
        if clone["url"] and any(inside(real(path / clone["url"]), f) for f in folders):
            state["blockers"].append("el remoto origin está dentro de la carpeta")
        reason = busy_reason(folders, busy_fn())
        if reason:
            state["blockers"].append(reason)
        # With the main checkout gone, an external git dir would be orphaned.
        if not linked and not inside(common_dir, path):
            state["blockers"].append("el directorio git está fuera de la carpeta")

        say("Se moverán a la Papelera:")
        for folder in folders:
            say("  %s" % folder)
        if state["blockers"]:
            say("No se puede archivar. Resuelve antes:")
            for blocker in state["blockers"]:
                say("  - %s" % blocker)
            return False

        pushes = []  # (source ref, destination ref)
        if not linked:
            refs = remote_refs(path)
            head = git(path, "ls-remote", "--symref", "origin", "HEAD", hooks=True).stdout
            match = re.search(r"^ref: refs/heads/(\S+)\s+HEAD", head, re.M)
            default = match.group(1) if match else None
            for branch, count in state["branches"]:
                target = "refs/heads/" + branch
                tip = refs.get(target)
                forward = tip is None or git(
                    path, "merge-base", "--is-ancestor", tip, target).returncode == 0
                # Never write to the default branch, never force.
                if branch in (default, "main", "master") or not forward:
                    target = "refs/heads/archive/%s-%s" % (branch, time.strftime("%Y%m%d-%H%M%S"))
                pushes.append(("refs/heads/" + branch, target))
            for tag in git_out(path, "tag", "--list").split():
                ref = "refs/tags/" + tag
                sha = git_out(path, "rev-parse", ref).strip()
                if ref not in refs:
                    pushes.append((ref, ref))
                elif refs[ref] != sha:
                    say("No se puede archivar: la etiqueta %s difiere del remoto" % tag)
                    return False
        if pushes:
            say("Se subirá a origin:")
            for source, target in pushes:
                say("  %s -> %s" % (source, target))
        if state["ignored"]:
            say("SE PERDERÁN (ignorados por git, quedan solo en la Papelera):")
            for item in state["ignored"]:
                say("  %s" % item)
        if ask('Escribe "%s" para confirmar: ' % path.name).strip() != path.name:
            say("Cancelado.")
            return False

        for source, target in pushes:
            result = git(path, "push", "origin", "%s:%s" % (source, target),
                         hooks=True, timeout=1800)
            if result.returncode != 0:
                say("Push falló, no se ha movido nada: %s" % tail(result))
                return False

        # Verify against the live remote, not against stale tracking refs.
        refresh_tracking(path)
        after = inspect_unit(clone, path)
        refs = remote_refs(path)
        missing_tags = [] if linked else [
            t for t in git_out(path, "tag", "--list").split()
            if refs.get("refs/tags/" + t) != git_out(path, "rev-parse", "refs/tags/" + t).strip()]
        # Branches pushed to archive/* are covered by --remotes=origin.
        left = after["blockers"] + [b for b, _ in after["branches"]] + missing_tags
        if set(after["ignored"]) - set(state["ignored"]):
            left.append("aparecieron archivos nuevos")
        reason = busy_reason(folders, busy_fn())
        if left or reason:
            say("La verificación falló, no se ha movido nada: %s"
                % "; ".join(map(str, left + [reason] if reason else left)))
            return False

        trash.mkdir(parents=True, exist_ok=True)
        # Linked worktrees first: their metadata lives in the main checkout.
        for folder in sorted(folders, key=lambda f: (f == main, -len(str(f)))):
            if not folder.exists():
                continue  # was nested inside a folder already moved
            destination = trash_destination(folder, trash)
            os.rename(str(folder), str(destination))
            say("Movido: %s -> %s" % (folder, destination))
            if folder != main and main.is_dir():
                # Drops only this worktree's metadata; the folder is gone.
                git(main, "worktree", "remove", "--force", str(folder))
        return True
    except (Problem, OSError, ValueError) as error:
        say("Error: %s" % error)
        return False


# --- entry point ------------------------------------------------------------

def run_batch(root, apply, registry=None, busy_fn=busy_directories):
    registry = registry or Registry()
    report = common.Report("dev", apply)
    try:
        excludes = load_excludes()
    except Problem as error:
        report.item("config.json", common.FAILED, str(error))
        report.finish()
        return report
    clones, broken = discover_clones(root)
    for path in broken:
        report.item(path.name, common.SKIPPED, "repositorio ilegible: %s" % path)
    clones = [c for c in clones if not is_excluded(c, root, excludes)]
    groups = {}
    for clone in clones:
        groups.setdefault(clone["key"] or str(clone["path"]), []).append(clone)
    for key, group in sorted(groups.items()):
        # Prefer the most recently fetched clone for the dry run.
        group.sort(key=fetched_at, reverse=True)
        print("..", group[0]["path"], flush=True)
        try:
            process_group(group, report, registry, apply, busy_fn)
        except Exception as error:  # one bad repo must not stop the batch
            report.item(group[0]["path"].name, common.FAILED,
                        "%s: %s" % (type(error).__name__, str(error)[:300]))
    propose_archives(clones, report, root, busy_fn())
    report.finish()
    return report


def fetched_at(clone):
    try:
        return (clone["common_dir"] / "FETCH_HEAD").stat().st_mtime
    except OSError:
        return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--archive", metavar="PATH")
    args = parser.parse_args(argv)
    if args.archive:
        if not sys.stdin.isatty():
            print("--archive requiere una terminal interactiva.")
            return 1
        return 0 if archive(args.archive) else 1
    report = run_batch(DEV_ROOT, args.apply)
    print("Informe: %s" % report.path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
