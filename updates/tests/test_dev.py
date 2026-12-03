import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import common  # noqa: E402
import dev_batch as dev  # noqa: E402

OLD = time.time() - 400 * dev.DAY


def sh(cwd, *args):
    return subprocess.run(["git"] + list(args), cwd=str(cwd), check=True,
                          capture_output=True, text=True).stdout


class FakeRegistry:
    def __init__(self, releases=None, vulnerable=None):
        self.data = releases or {}
        self.vulnerable = vulnerable or {}

    def releases(self, ecosystem, name):
        return self.data.get(name)

    def advisories(self, ecosystem, resolved):
        return {n: [("high", lambda v, r=r: dev.satisfies(v, r))]
                for n, r in self.vulnerable.items()}


class GitCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        patcher = mock.patch.dict(os.environ, {
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"})
        patcher.start()
        self.addCleanup(patcher.stop)
        state = mock.patch.object(common, "STATE_DIR", self.tmp / "state")
        state.start()
        self.addCleanup(state.stop)
        self.root = self.tmp / "dev"
        self.root.mkdir()

    def make_repo(self, name, files=None):
        remote = self.tmp / (name.replace("/", "_") + ".git")
        sh(self.tmp, "init", "-q", "--bare", "-b", "main", str(remote))
        repo = self.root / name
        repo.mkdir(parents=True)
        sh(repo, "init", "-q", "-b", "main")
        for path, text in (files or {"a.txt": "a"}).items():
            (repo / path).parent.mkdir(parents=True, exist_ok=True)
            (repo / path).write_text(text)
        sh(repo, "add", "-A")
        sh(repo, "commit", "-qm", "init")
        sh(repo, "remote", "add", "origin", str(remote))
        sh(repo, "push", "-q", "origin", "main")
        return repo, remote

    def clone_info(self, path):
        clones, _ = dev.discover_clones(self.root)
        return next(c for c in clones if c["path"] == path)


class RuleTests(unittest.TestCase):
    now = 1000 * dev.DAY

    def choose(self, current, releases, bad=()):
        return dev.choose_update(current, releases, lambda v: v in bad, self.now)

    def test_patch_needs_age(self):
        releases = {"1.2.0": 0, "1.2.1": 0, "1.2.2": self.now, "1.3.0": 0}
        self.assertEqual(self.choose("1.2.0", releases), ("1.2.1", False, "1.3.0"))
        self.assertEqual(self.choose("1.2.0", {"1.2.1": None})[0], None)

    def test_security_ignores_age_but_not_major(self):
        releases = {"1.2.1": self.now, "2.0.0": 0}
        self.assertEqual(self.choose("1.2.0", releases, {"1.2.0"})[:2], ("1.2.1", True))
        self.assertEqual(self.choose("1.2.0", {"2.0.0": 0}, {"1.2.0"})[:2], (None, True))

    def test_zero_minor_is_breaking(self):
        self.assertIsNone(self.choose("0.2.0", {"0.3.0": 0}, {"0.2.0"})[0])

    def test_ranges(self):
        self.assertTrue(dev.satisfies("1.2.0", ">=1.0.0 <1.2.3 || >=3"))
        self.assertFalse(dev.satisfies("2.0.0", ">=1.0.0 <1.2.3 || >=3"))

    def test_remote_forms(self):
        for url in ("git@github.com:o/r.git", "https://x@github.com/o/r",
                    "ssh://git@github.com/o/r.git"):
            self.assertEqual(dev.normalize_remote(url), "github.com/o/r")


class LockTests(unittest.TestCase):
    def test_pnpm(self):
        lock = ("importers:\n\n  apps/web:\n    dependencies:\n      '@s/a':\n"
                "        specifier: ^1.0.0\n        version: 1.0.1(react@18.0.0)\n"
                "packages:\n\n  '@s/a@1.0.1':\n    resolution: {}\n")
        resolved, lookup = dev.parse_lock("pnpm", lock)
        self.assertEqual(resolved, {"@s/a": {"1.0.1"}})
        self.assertEqual(lookup("apps/web", "@s/a", "^1.0.0"), "1.0.1")

    def test_yarn_and_bun_and_uv(self):
        _, lookup = dev.parse_lock("yarn", 'a@^1.0.0, a@~1.0.0:\n  version "1.0.4"\n')
        self.assertEqual(lookup("", "a", "~1.0.0"), "1.0.4")
        resolved, _ = dev.parse_lock("bun", '  "packages": {\n    "a": ["a@1.0.0", ""],\n')
        self.assertEqual(resolved["a"], {"1.0.0"})
        resolved, direct = dev.parse_uv_lock(
            '[[package]]\nname = "app"\nversion = "0.1.0"\nsource = { virtual = "." }\n'
            '[package.metadata]\nrequires-dist = [{ name = "x", specifier = ">=1" }]\n'
            '[[package]]\nname = "x"\nversion = "1.0.0"\nsource = { registry = "r" }\n')
        self.assertEqual((resolved, direct), ({"x": {"1.0.0"}}, [("x", ">=1")]))


NPM_FILES = {
    "web/package.json": '{"name":"w","version":"1.0.0","dependencies":'
                        '{"a":"^1.0.0","b":"2.0.0"},"peerDependencies":{"a":"^1.0.0"}}',
    "web/package-lock.json": '{"packages":{"node_modules/a":{"version":"1.0.0"},'
                             '"node_modules/b":{"version":"2.0.0"}}}',
    "svc/go.mod": "module x\n",
}
RELEASES = {"a": {"1.0.0": 0, "1.0.1": 0}, "b": {"2.0.0": 0, "2.0.1": 0}}


class BatchTests(GitCase):
    def test_analyze_subfolder(self):
        repo, _ = self.make_repo("p", NPM_FILES)
        plan = dev.analyze(repo, "refs/remotes/origin/main", FakeRegistry(RELEASES))
        self.assertEqual([(c["name"], c["to"]) for c in plan["changes"]], [("a", "1.0.1")])
        self.assertIn("versión fijada", plan["notes"][0][3])
        self.assertIn("svc: Go no soportado", plan["skipped"])
        dev.edit_manifests(repo, plan["changes"])
        text = (repo / "web/package.json").read_text()
        self.assertIn('"dependencies":{"a":"^1.0.1"', text)
        self.assertIn('"peerDependencies":{"a":"^1.0.0"}', text)

    def test_dry_run_groups_clones_and_modifies_nothing(self):
        repo, remote = self.make_repo("p", NPM_FILES)
        sh(self.root, "clone", "-q", str(remote), "copy")
        sh(repo, "worktree", "add", "-q", str(self.tmp / "wt"), "-b", "side")
        before = sorted((str(p), p.stat().st_mtime_ns)
                        for p in self.tmp.rglob("*") if "state" not in p.parts)
        report = dev.run_batch(self.root, False, FakeRegistry(RELEASES), lambda: {})
        after = sorted((str(p), p.stat().st_mtime_ns)
                       for p in self.tmp.rglob("*") if "state" not in p.parts)
        self.assertEqual(before, after)
        updates = [i for i in report.data["items"] if i["status"] == common.WOULD_UPDATE]
        self.assertEqual(len(updates), 1)

    def test_busy_and_excluded(self):
        repo, _ = self.make_repo("p", NPM_FILES)
        for busy in (lambda: {repo / "web": "node"}, lambda: None):
            report = dev.run_batch(self.root, False, FakeRegistry(RELEASES), busy)
            self.assertEqual([i["status"] for i in report.data["items"]], [common.SKIPPED])
        (common.STATE_DIR / "config.json").write_text('{"exclude": ["p"]}')
        report = dev.run_batch(self.root, False, FakeRegistry(RELEASES), lambda: {})
        self.assertEqual(report.data["items"], [])

    def apply(self, fail=None):
        repo, remote = self.make_repo("p", NPM_FILES)
        clone = self.clone_info(repo)
        clone["key"] = "github.com/o/r"
        calls = []

        def fake_update(clone_dir, project, changes, home):
            if fail:
                raise dev.Problem(fail)
            dev.edit_manifests(clone_dir, changes)
            (Path(clone_dir) / "junk.log").write_text("build output")
            return ["test"]

        def fake_gh(*args, **kwargs):
            calls.append(args)
            return "https://example.invalid/pr/1\n"

        with mock.patch.object(dev, "check_github", return_value=("main", None)), \
                mock.patch.object(dev, "update_project", fake_update), \
                mock.patch.object(dev, "gh", fake_gh):
            result = dev.apply_updates(clone, FakeRegistry(RELEASES), "2030-01-06")
        self.assertEqual(list((common.STATE_DIR / "worktrees").iterdir()), [])
        self.assertEqual(sh(repo, "status", "--porcelain"), "")
        return repo, remote, result, calls

    def test_apply_pushes_own_branch_only(self):
        repo, remote, (_, url, problem), calls = self.apply()
        self.assertIsNone(problem)
        self.assertTrue(url.endswith("/1"))
        branch = "deps/weekly-2030-01-06"
        self.assertEqual(sh(remote, "rev-parse", "main"), sh(repo, "rev-parse", "main"))
        self.assertEqual(sh(remote, "diff", "--name-only", "main", branch).split(),
                         ["web/package.json"])
        self.assertEqual(calls[0][:2], ("pr", "create"))

    def test_apply_failure_pushes_nothing(self):
        _, remote, (_, url, problem), calls = self.apply("tests fallaron")
        self.assertEqual((url, str(problem), calls), (None, "tests fallaron", []))
        self.assertEqual(sh(remote, "for-each-ref", "--format=%(refname)").split(),
                         ["refs/heads/main"])

    def test_clean_env_drops_secrets(self):
        with mock.patch.dict(os.environ, {"MY_TOKEN": "x", "SSH_AUTH_SOCK": "y"}):
            env = dev.clean_env(None, self.tmp)
            out = common.run(["/usr/bin/env"], env=env, inherit_env=False).stdout
        self.assertNotIn("MY_TOKEN", out)
        self.assertNotIn("SSH_AUTH_SOCK", out)
        self.assertEqual(env["HOME"], str(self.tmp))


class ArchiveTests(GitCase):
    def age(self, path):
        for item in [path] + list(path.rglob("*")):
            os.utime(str(item), (OLD, OLD), follow_symlinks=False)

    def old_repo(self):
        with mock.patch.dict(os.environ, {"GIT_COMMITTER_DATE": "%d +0000" % OLD}):
            repo, remote = self.make_repo("old", {"a.txt": "a", ".gitignore": ".env\n"})
        (repo / ".env").write_text("SECRET=1")
        self.age(repo)
        return repo, remote

    def propose(self):
        report = common.Report("dev", False)
        dev.propose_archives(dev.discover_clones(self.root)[0], report, self.root)
        return report.data["archive_candidates"]

    def archive(self, path, answer=None, busy=None):
        self.output = []
        return dev.archive(path, ask=lambda _: answer or path.name,
                           say=self.output.append, trash=self.tmp / "trash",
                           busy_fn=lambda: busy or {})

    def test_proposal_safety(self):
        repo, _ = self.old_repo()
        [candidate] = self.propose()
        self.assertTrue(candidate["safe"])
        self.assertIn(".env", candidate["notes"])
        (repo / "new.txt").write_text("x")
        self.age(repo)
        self.assertFalse(self.propose()[0]["safe"])

    def test_deleted_remote_branch_is_not_safe(self):
        repo, remote = self.old_repo()
        with mock.patch.dict(os.environ, {"GIT_COMMITTER_DATE": "%d +0000" % OLD}):
            sh(repo, "checkout", "-qb", "b")
            sh(repo, "commit", "-qm", "x", "--allow-empty")
        sh(repo, "push", "-q", "origin", "b")
        sh(remote, "update-ref", "-d", "refs/heads/b")
        self.assertFalse(self.propose()[0]["safe"])
        self.assertTrue(self.archive(repo), self.output)
        self.assertIn("refs/heads/b", sh(remote, "for-each-ref"))

    def test_recent_file_is_activity(self):
        repo, _ = self.old_repo()
        (repo / ".env").write_text("SECRET=2")
        self.assertEqual(self.propose(), [])

    def test_blockers_and_cancel_keep_folder(self):
        repo, _ = self.old_repo()
        self.assertFalse(self.archive(repo, answer="no"))
        self.assertFalse(self.archive(repo, busy={repo: "node"}))
        (repo / "a.txt").write_text("changed")
        self.assertFalse(self.archive(repo))
        sh(repo, "stash")
        self.assertFalse(self.archive(repo))
        self.assertTrue(repo.is_dir())

    def test_pushes_without_touching_default_then_trashes_all(self):
        repo, remote = self.old_repo()
        main_before = sh(remote, "rev-parse", "main")
        sh(repo, "commit", "-qm", "local", "--allow-empty")
        local_main = sh(repo, "rev-parse", "main")
        tree = self.tmp / "wt"
        sh(repo, "worktree", "add", "-q", str(tree), "-b", "feature")
        sh(tree, "commit", "-qm", "f", "--allow-empty")
        sh(repo, "tag", "v1")
        self.assertTrue(self.archive(repo), self.output)
        self.assertFalse(repo.exists())
        self.assertFalse(tree.exists())
        self.assertTrue((self.tmp / "trash/old/.env").exists())
        self.assertTrue((self.tmp / "trash/wt").is_dir())
        self.assertEqual(sh(remote, "rev-parse", "main"), main_before)
        refs = sh(remote, "for-each-ref", "--format=%(objectname) %(refname)")
        self.assertIn(local_main.strip() + " refs/heads/archive/main-", refs)
        self.assertIn("refs/heads/feature", refs)
        self.assertIn("refs/tags/v1", refs)

    def test_linked_worktree_alone(self):
        repo, _ = self.old_repo()
        tree = self.root / "wt"
        sh(repo, "worktree", "add", "-q", str(tree), "-b", "side")
        self.assertTrue(self.archive(tree), self.output)
        self.assertTrue(repo.is_dir())
        self.assertFalse(tree.exists())
        self.assertNotIn(str(tree), sh(repo, "worktree", "list"))
        self.assertIn("side", sh(repo, "branch"))

    def test_rejected_push_keeps_folder(self):
        repo, remote = self.old_repo()
        hook = remote / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        sh(repo, "checkout", "-qb", "b")
        sh(repo, "commit", "-qm", "x", "--allow-empty")
        self.assertFalse(self.archive(repo))
        self.assertTrue(repo.is_dir())


if __name__ == "__main__":
    unittest.main()
