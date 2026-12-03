import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import common  # noqa: E402
import env_batch as env  # noqa: E402

DRY_RUN = """==> Would install 1 dependency:
openssl@4    4.1.1
==> Would upgrade 1 dependency:
readline         8.3.3      -> 8.3.6
==> Would upgrade 1 requested outdated package
sqlite 3.53.4 -> 3.54.1 (2.5MB)
==> Would upgrade 1 dependents
python@3.14  3.14.7          -> 3.14.10        (19.2MB)
==> 1 Deprecated or disabled package
icu4c@78 (deprecated)
"""


def done(stdout="", code=0, stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def entry(name, old, new, decision=env.AUTO, pinned=False, vulns=0):
    return {"name": name, "old": old, "new": new, "pinned": pinned,
            "decision": decision, "reason": "r", "vulns": vulns,
            "kind": env.classify(old, new)}


class VersionTests(unittest.TestCase):
    def test_classify(self):
        cases = [
            ("3.6.3", "3.5.10", "downgrade"),
            ("1.92.0", "1.92.0_1", "patch"),
            ("1.5.4", "1.5.5", "patch"),
            ("9.0.1_1", "9.1", "minor"),
            ("11.24.0", "12.26.0", "major"),
            ("0.12.7", "0.13.12", "major"),
            ("0.40.7", "0.41.0", "major"),
            ("0.2.89", "0.2.99", "patch"),
            ("0.12", "1.0", "major"),
            ("2026-08-13", "2026-12-03", "minor"),
            ("r3222", "r3300", "unknown"),
            ("3.18.9,aaa", "3.18.9,bbb", "unknown"),
        ]
        for old, new, expected in cases:
            self.assertEqual(env.classify(old, new), expected, (old, new))

    def test_rule(self):
        def go(name="x", old="1.0.0", new="1.0.1", pinned=False, age=30, sec=False):
            return env.decide(name, old, new, pinned, age, sec)[0]

        self.assertEqual(go(), env.AUTO)
        self.assertEqual(go(age=6.9), env.HOLD)
        self.assertEqual(go(age=None), env.HOLD)
        self.assertEqual(go(age=None, sec=True), env.AUTO)
        self.assertEqual(go(new="1.1.0"), env.HOLD)
        self.assertEqual(go(new="1.1.0", sec=True), env.AUTO)
        self.assertEqual(go(new="2.0.0", sec=True), env.HOLD)
        self.assertEqual(go(pinned=True, sec=True), env.HOLD)
        self.assertEqual(go(name="felixkratz/formulae/sketchybar", sec=True), env.HOLD)
        self.assertEqual(go(old="3.6.3", new="3.5.10", sec=True), env.HOLD)


    def test_zero_major_minor_bump_is_held_and_flags_security(self):
        decision, reason = env.decide("uv", "0.12.7", "0.13.12", False, 30, True)
        self.assertEqual(decision, env.HOLD)
        self.assertIn("mayor", reason)
        self.assertIn("corrige vulnerabilidades", reason)


class ParseTests(unittest.TestCase):
    def test_outdated(self):
        formulae, casks = env.parse_outdated(json.dumps({"formulae": [{
            "name": "gh", "installed_versions": ["1.0", "1.1"],
            "current_version": "1.2", "pinned": False}], "casks": []}))
        self.assertEqual((formulae[0]["old"], formulae[0]["new"], casks), ("1.1", "1.2", []))

    def test_vulns(self):
        findings, skipped = env.parse_vulns(json.dumps({
            "findings": [{"formula": "act", "vulnerabilities": [{"id": "A"}]}],
            "skipped_formulae": ["lame"], "unscanned_formulae": {}}))
        self.assertEqual((list(findings), skipped), (["act"], ["lame"]))

    def test_dry_run(self):
        self.assertEqual(env.parse_dry_run(DRY_RUN), [
            ("openssl@4", "4.1.1", True), ("readline", "8.3.6", False),
            ("sqlite", "3.54.1", False), ("python@3.14", "3.14.10", False)])
        self.assertIsNone(env.parse_dry_run("nothing useful"))
        self.assertIsNone(env.parse_dry_run("==> Would remove 1 package\nx"))

    def test_companions(self):
        changes = [("a", "1.0.1", False), ("b", "2.0", False)]
        auto = (env.AUTO, "r", "patch", False)
        self.assertTrue(env.check_companions("a", changes, {"b": auto})[0])
        ok, forbidden, _ = env.check_companions(
            "a", changes, {"b": (env.HOLD, "r", "major", False)})
        self.assertEqual((ok, forbidden), (False, False))
        for verdict in [(env.HOLD, "r", "downgrade", False), (env.HOLD, "r", "patch", True)]:
            self.assertTrue(env.check_companions("a", changes, {"b": verdict})[1])
        self.assertFalse(env.check_companions("a", None, {})[0])
        self.assertFalse(env.check_companions("a", [("new", "1", True)], {})[0])

    def test_release_date(self):
        commits = [("2026-11-28T05:00:00Z", "act: update 0.2.99 bottle."),
                   ("2026-11-20T02:00:00Z", "act 0.2.99"),
                   ("2026-11-01T02:00:00Z", "act 0.2.98")]
        self.assertEqual(env.release_date("act", "0.2.99", commits),
                         env.release_date("act", "0.2.99", commits[1:2]))
        # A revision with no matching subject falls back to the newest commit.
        self.assertEqual(env.release_date("act", "0.2.99_1", commits),
                         env.release_date("act", "0.2.99", commits[:1]))
        self.assertIsNone(env.release_date("act", "1", []))


class ReachableTests(unittest.TestCase):
    auto = (env.AUTO, "r", "patch", False)
    down = (env.HOLD, "r", "downgrade", False)

    def walk(self, graph, verdicts, **kwargs):
        def simulate(name):
            changes = graph.get(name, [])
            return None if changes is None else [(n, "2", False) for n in changes]

        return env.check_reachable("a", simulate, verdicts, **kwargs)

    def test_second_level_downgrade_is_forbidden_and_named(self):
        ok, forbidden, problems = self.walk(
            {"a": ["ca"], "ca": ["openssl@3"]},
            {"ca": self.auto, "openssl@3": self.down})
        self.assertEqual((ok, forbidden), (False, True))
        self.assertTrue(problems[0].startswith("openssl@3"))
        self.assertIn("vía ca", problems[0])

    def test_forbidden_behind_a_held_companion(self):
        held = (env.HOLD, "r", "minor", False)
        _, forbidden, problems = self.walk(
            {"a": ["b"], "b": ["borders"]},
            {"b": held, "borders": (env.HOLD, "r", "patch", False)})
        self.assertTrue(forbidden)
        self.assertTrue(problems[0].startswith("borders"))

    def test_cycles_terminate(self):
        self.assertTrue(self.walk({"a": ["b"], "b": ["a"]}, {"b": self.auto})[0])

    def test_unverifiable_is_forbidden(self):
        verdicts = {"b": self.auto, "c": self.auto}
        self.assertTrue(self.walk({"a": ["b"], "b": None}, verdicts)[1])
        self.assertTrue(self.walk({"a": ["b"], "b": ["c"]}, verdicts, limit=2)[1])

    def test_simulator_caches(self):
        with mock.patch.object(env, "brew", return_value=done(DRY_RUN)) as fake:
            simulate = env.simulator()
            simulate("a")
            simulate("a")
        self.assertEqual(fake.call_count, 1)

    def test_deliberate_downgrade(self):
        commits = [("2026-12-02T00:00:00Z", "openssl@3 3.5.10"),
                   ("2026-10-12T06:04:12Z", "openssl@3 3.5.9 (downgrade to LTS)")]
        self.assertIn("2026-10-12", env.deliberate_downgrade("openssl@3", "3.5.10", commits))
        self.assertIsNone(env.deliberate_downgrade("openssl@3", "3.4.1", commits))
        self.assertIsNone(env.deliberate_downgrade("openssl@3", "3.5.10", commits[:1]))


class SecurityTests(unittest.TestCase):
    finding = {"version": "1.0.0", "tag": "v1.0.0",
               "repo_url": "https://github.com/o/r",
               "vulnerabilities": [{"id": "SHA", "fixed_versions": ["a" * 40]},
                                   {"id": "NONE", "fixed_versions": []},
                                   {"id": "VER", "fixed_versions": ["1.0.1"]}]}

    def test_only_demonstrated_fixes_count(self):
        seen = []

        def contains(url, commit, tag):
            seen.append(tag)
            return True

        self.assertEqual(env.resolved_vulns(self.finding, "1.0.1", contains), ["SHA", "VER"])
        self.assertEqual(seen, ["v1.0.1"])
        self.assertEqual(env.resolved_vulns(self.finding, "1.0.0_1", contains), [])

    def test_compare_failure_is_not_a_fix(self):
        with mock.patch.object(common, "run", return_value=done(code=1)):
            self.assertFalse(env.tag_contains("https://github.com/o/r", "a" * 40, "v1"))


class TempState(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(common, "STATE_DIR", Path(tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)


class BatchTests(TempState):
    def run_formulae(self, formulae, apply, dry_run, listing=""):
        calls = []
        state = {"listing": listing}

        def fake(*args, **kwargs):
            calls.append(args)
            if args[:2] == ("upgrade", "--dry-run"):
                if isinstance(dry_run, dict):
                    return done(dry_run[args[-1]])
                return done(dry_run)
            if args[0] == "upgrade":
                state["listing"] = "a 1.0.0 1.0.1\n"
                return done()
            return done(state["listing"])

        report = common.Report("env", apply)
        with mock.patch.object(env, "brew", fake):
            env.process_formulae(report, formulae, apply)
        return report.data, calls

    def test_dry_run_never_upgrades(self):
        data, calls = self.run_formulae(
            [entry("a", "1.0.0", "1.0.1")], False,
            "==> Would upgrade 1 requested outdated package\na 1.0.0 -> 1.0.1\n")
        self.assertEqual(data["items"][0]["status"], common.WOULD_UPDATE)
        self.assertEqual([c for c in calls if c[0] == "upgrade" and "--dry-run" not in c], [])

    def test_apply(self):
        data, calls = self.run_formulae(
            [entry("a", "1.0.0", "1.0.1")], True,
            "==> Would upgrade 1 requested outdated package\na 1.0.0 -> 1.0.1\n")
        self.assertEqual(data["items"][0]["status"], common.UPDATED)
        self.assertIn(("upgrade", "--formula", "a"), calls)

    def test_downgrade_companion_blocks_without_action(self):
        data, calls = self.run_formulae(
            [entry("a", "1.0.0", "1.0.1"),
             entry("openssl@3", "3.6.3", "3.5.10", env.HOLD)], True,
            "==> Would upgrade 1 requested outdated package\na 1.0.0 -> 1.0.1\n"
            "==> Would upgrade 1 dependents\nopenssl@3 3.6.3 -> 3.5.10\n")
        self.assertEqual({i["status"] for i in data["items"]}, {common.NOTIFY})
        self.assertEqual(data["actions"], [])
        self.assertNotIn(("upgrade", "--formula", "a"), calls)

    def test_transitive_downgrade_offers_nothing(self):
        head = "==> Would upgrade 1 requested outdated package\n"
        deps = "==> Would upgrade 1 dependents\n"
        data, calls = self.run_formulae(
            [entry("a", "1.0.0", "1.0.1"), entry("ca", "1.0.0", "1.0.1", env.HOLD),
             entry("openssl@3", "3.6.3", "3.5.10", env.HOLD)], True,
            {"a": head + "a 1.0.0 -> 1.0.1\n" + deps + "ca 1.0.0 -> 1.0.1\n",
             "ca": head + "ca 1.0.0 -> 1.0.1\n" + deps + "openssl@3 3.6.3 -> 3.5.10\n"})
        self.assertEqual(data["actions"], [])
        self.assertIn("openssl@3", data["items"][0]["reason"])
        self.assertEqual([c for c in calls if c[0] == "upgrade" and "--dry-run" not in c], [])

    def test_casks(self):
        report = common.Report("env", False)
        env.process_casks(report, [
            {"name": "iterm2", "old": "3.6.1", "new": "3.7.0", "pinned": False},
            {"name": "nikitabobko/tap/aerospace", "old": "0.1", "new": "0.2", "pinned": False},
            {"name": "firefox", "old": "154.0", "new": "161.0", "pinned": False}])
        self.assertEqual([i["status"] for i in report.data["items"]],
                         [common.MANUAL, common.NOTIFY, common.NOTIFY])
        self.assertEqual([a["argv"] for a in report.data["actions"]],
                         [["brew", "upgrade", "--cask", "iterm2"]])


class DotfilesTests(TempState):
    def commit(self, branch="main", staged=0, before=frozenset()):
        calls = []

        def fake(repo, *args):
            calls.append(args)
            if args[0] == "status":
                return done(" M Brewfile\n")
            if args[0] == "symbolic-ref":
                return done("origin/main\n")
            if args[0] == "branch":
                return done(branch + "\n")
            if args[0] == "diff":
                return done(code=staged)
            return done("abc\n")

        with mock.patch.object(env, "git", fake):
            env.commit_dotfiles(common.Report("env", True), "/repo", set(before))
        return [c for c in calls if c[0] in ("commit", "push")]

    def test_guards(self):
        self.assertEqual([c[0] for c in self.commit()], ["commit", "push"])
        self.assertEqual(self.commit()[0][-2:], ("--", "Brewfile"))
        self.assertEqual(self.commit(branch="feature"), [])
        self.assertEqual(self.commit(staged=1), [])
        self.assertEqual(self.commit(before={"Brewfile"}), [])


if __name__ == "__main__":
    unittest.main()
