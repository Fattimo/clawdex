"""Isolated CLI/migration checks. Optionally exercise a snapshot of --source DB."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import fcntl
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
import os
from pathlib import Path
from unittest.mock import patch
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest

REPORT = Path(__file__).with_name("report")
REPORT_LOADER = SourceFileLoader("task_report", str(REPORT))
REPORT_MODULE = module_from_spec(spec_from_loader(REPORT_LOADER.name, REPORT_LOADER))
with patch.object(sys, "dont_write_bytecode", True):
    REPORT_LOADER.exec_module(REPORT_MODULE)
SOURCE = None


class ReporterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="task-structure-")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "reports.sqlite3"
        self.hc_fixture = Path(self.temp.name) / "hc.json"
        self.hc_fixture.write_text(json.dumps({"terminals": []}))
        hc = Path(self.temp.name) / "hc"
        hc.write_text("#!" + sys.executable + "\n" + '''import json, os, sys, time
data = json.load(open(os.environ["TEST_HC_FIXTURE"]))
if len(sys.argv) > 1 and sys.argv[1] == "send":
    with open(os.environ["TEST_HC_FIXTURE"] + ".sends", "a") as log: log.write(json.dumps(sys.argv[2:]) + "\\n")
    if data.get("send_timeout"): time.sleep(6)
    if data.get("close_task_on_send"):
        import subprocess
        subprocess.run([sys.executable, os.environ["TEST_REPORT_PATH"], "--db", os.environ["TEST_REPORT_DB"], "close", data["close_task_on_send"]], check=True, capture_output=True)
    sys.exit(1 if data.get("send_fail") else 0)
mode = data.get("mode")
if mode == "fail": sys.exit(5)
if mode == "timeout": time.sleep(5)
if mode == "malformed":
    print("not json")
    sys.exit()
if mode == "bad-shape":
    print('{"terminals": [null]}')
    sys.exit()
if "--label" in sys.argv:
    if mode == "label-fail": sys.exit(5)
    key, value = sys.argv[sys.argv.index("--label") + 1].split("=", 1)
    data["terminals"] = [t for t in data["terminals"] if t.get("labels", {}).get(key) == value]
elif data.get("hide_global_name"):
    data["terminals"] = [t for t in data["terminals"] if t.get("name") != data["hide_global_name"]]
if data.get("omit_labels"):
    for terminal in data["terminals"]: terminal.pop("labels", None)
print(json.dumps(data))
''')
        hc.chmod(0o700)
        self.environment = dict(os.environ, PATH=self.temp.name + os.pathsep + os.environ.get("PATH", ""),
                                TEST_HC_FIXTURE=str(self.hc_fixture))
        self.auto_check = False
        self.gh_fixture = Path(self.temp.name) / "gh.json"
        self.gh_log = Path(self.temp.name) / "gh.log"
        gh = Path(self.temp.name) / "gh"
        gh.write_text("#!" + sys.executable + "\n" + '''import json, os, sys, time
data = json.load(open(os.environ["TEST_GH_FIXTURE"]))
with open(os.environ["TEST_GH_LOG"], "a") as log: log.write(json.dumps(sys.argv[1:]) + "\\n")
time.sleep(data.get("delay", 0))
if data.get("mode") == "fail": sys.exit(1)
if "graphql" in sys.argv and data.get("graphql"):
    query = sys.argv[-1]
    import re
    if 'node(id:' in query:
        print(json.dumps({"data":{"node":{"comments":data["thread_replies"]}}}))
        sys.exit()
    prs = data["graphql_pages"] if 'after:' in query and data.get("graphql_pages") else data["graphql"]
    aliases = re.findall(r'(p[0-9]+):repository.*?pullRequest[(]number:([0-9]+)[)]', query)
    print(json.dumps({"errors": data["errors"]} if data.get("errors") else {"data": dict(viewer={"login":"Owner"}, **{alias:{"pullRequest":prs[number]} for alias,number in aliases})}))
else:
    print("not json" if data.get("mode") == "malformed" else json.dumps(data["snapshot"]))
''')
        gh.chmod(0o700)
        self.environment.update(TEST_GH_FIXTURE=str(self.gh_fixture), TEST_GH_LOG=str(self.gh_log))
        self.gh()

    def gh(self, snapshot=None, **options):
        if snapshot is None:
            snapshot = dict(number=63950, updatedAt="2026-01-01T00:00:00Z", state="OPEN",
                            reviewDecision="REVIEW_REQUIRED", isDraft=False, reviews=[], comments=[], mergedAt=None)
        self.gh_fixture.write_text(json.dumps(dict(snapshot=snapshot, **options)))
        return snapshot

    def listener_pr(self, number=1, **changes):
        def connection(nodes):
            return dict(nodes=nodes, pageInfo=dict(hasNextPage=False, endCursor=None))
        sha = changes.pop("sha", "head1")
        checks = changes.pop("checks", [])
        pr = dict(state="OPEN", isDraft=False, updatedAt="2026-12-01T00:00:00Z", reviewDecision="REVIEW_REQUIRED",
                  headRefOid=sha, headRefName="feature", url=f"https://github.com/owner/repo/pull/{number}",
                  comments=connection(changes.pop("comments", [])), reviews=connection(changes.pop("reviews", [])),
                  reviewThreads=connection(changes.pop("threads", [])),
                  commits=dict(nodes=[dict(commit=dict(oid=sha, statusCheckRollup=dict(contexts=connection(checks))))]))
        return dict(pr, **changes)

    def listener_gh(self, *prs, **options):
        data = dict(snapshot=self.gh(), graphql={pr["url"].rsplit("/", 1)[1]: pr for pr in prs}, **options)
        self.gh_fixture.write_text(json.dumps(data))

    def listener_task(self, task="task", number=1):
        self.cli("create", task, task)
        self.cli("link", "add", task, "pr", f"https://github.com/owner/repo/pull/{number}")

    def listen(self, dry=False):
        return self.cli("listen", "--once", *(["--dry-run"] if dry else []))

    def sends(self):
        path = Path(str(self.hc_fixture) + ".sends")
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def feedback(self, identity, author="indent", body="Please fix this"):
        return dict(id=identity, author=dict(login=author), body=body,
                    url="https://github.com/owner/repo/pull/1#discussion-" + identity)

    def blocker_rows(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT task_id,status,attempts FROM blocker_notifications ORDER BY rowid").fetchall()

    def due_blockers(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE blocker_notifications SET next_attempt_at=0")

    def test_needs_you_immediate_one_line_dedupe_and_new_blocker(self):
        self.cli("create", "task", "Task")
        self.cli("pr-config", "--coordinator", "t99")
        self.cli("pr-watch", "task", "off")  # Attention is independent of PR muting.
        message = "\n  Need the owner's decision\tplease  \nDetails that stay in the task"
        self.cli("blocker", "task", message)
        self.assertEqual(self.sends(), [["t99", "[pasture] task=task needs you: Need the owner's decision please"]])
        self.listen()
        self.cli("blocker", "task", message)
        self.cli("resume", "task", "Continuing")
        self.cli("blocker", "task", message)
        self.assertEqual(len(self.sends()), 1)
        self.cli("blocker", "task", "New decision " + "x" * 300)
        self.assertEqual(len(self.sends()), 2)
        self.assertEqual(len(self.sends()[-1][1].split("needs you: ")[1]), 200)
        self.assertEqual(self.blocker_rows(), [("task", "sent", 1), ("task", "sent", 1)])

    def test_needs_you_v9_migration_baselines_existing_blockers(self):
        self.cli("create", "task", "Task")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE tasks SET state='Needs you',blocker='Old decision'")
            db.execute("DROP TABLE blocker_notifications")
            db.execute("PRAGMA user_version=9")
        self.listen()
        self.assertEqual(self.sends(), [])
        self.assertEqual(self.blocker_rows(), [("task", "baseline", 0)])
        with closing(sqlite3.connect(self.backups()[0])) as backup:
            self.assertEqual(backup.execute("PRAGMA user_version").fetchone()[0], 9)
        self.cli("blocker", "task", "Old decision")
        self.assertEqual(self.sends(), [])
        self.cli("blocker", "task", "New decision")
        self.assertEqual(len(self.sends()), 1)

    def test_needs_you_failed_send_retries_at_most_three(self):
        self.cli("create", "task", "Task")
        self.hc(send_fail=True)
        self.cli("blocker", "task", "Decision")  # Command succeeds despite failed send.
        self.listen()  # Lease prevents immediate duplicates.
        self.assertEqual(len(self.sends()), 1)
        for _ in range(4):
            self.due_blockers()
            self.listen()
        self.assertEqual(len(self.sends()), 3)
        self.assertEqual(self.blocker_rows(), [("task", "failed", 3)])

    def test_needs_you_claim_commits_before_send_and_recovers_expired_lease(self):
        self.cli("create", "task", "Task")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE tasks SET state='Needs you',blocker='Decision'")

        def send(argv, **options):
            self.assertEqual(argv, ["hc", "send", "t19", "[pasture] task=task needs you: Decision"])
            self.assertEqual(options["timeout"], 5)
            with closing(sqlite3.connect(self.path, timeout=0)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                self.assertEqual(db.execute("SELECT status,attempts FROM blocker_notifications").fetchone(), ("attempted", 1))
            raise subprocess.TimeoutExpired(argv, 5)

        with patch.object(REPORT_MODULE.subprocess, "run", side_effect=send):
            REPORT_MODULE.notify_needs_you(self.path)
        self.assertEqual(self.blocker_rows(), [("task", "failed", 1)])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE blocker_notifications SET status='attempted',next_attempt_at=0")
        with patch.dict(os.environ, self.environment):
            REPORT_MODULE.notify_needs_you(self.path)
        self.assertEqual(self.blocker_rows(), [("task", "sent", 2)])
        self.assertEqual(len(self.sends()), 1)

    def test_needs_you_overlapping_sweeps_share_committed_claim(self):
        self.cli("create", "task", "Task")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE tasks SET state='Needs you',blocker='Decision'")
        started, release = threading.Event(), threading.Event()

        def send(*args, **kwargs):
            started.set()
            self.assertTrue(release.wait(5))

        with patch.object(REPORT_MODULE.subprocess, "run", side_effect=send) as stub, ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(REPORT_MODULE.notify_needs_you, self.path)
            try:
                self.assertTrue(started.wait(5))
                self.assertEqual(REPORT_MODULE.notify_needs_you(self.path), [])
            finally:
                release.set()
            first.result(timeout=5)
        self.assertEqual(stub.call_count, 1)
        self.assertEqual(self.blocker_rows(), [("task", "sent", 1)])

    def test_needs_you_dry_run_skips_and_wait_ended_notifies(self):
        self.cli("create", "task", "Task")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE tasks SET state='Needs you',blocker='Decision'")
        self.listen(dry=True)
        self.assertEqual(self.blocker_rows(), [])
        self.assertEqual(self.sends(), [])
        self.listen()
        self.assertEqual(len(self.sends()), 1)
        self.cli("resume", "task", "Continuing")
        self.cli("wait", "task", "Due", "--until", "2000-01-01")
        self.cli("check")
        self.assertEqual(len(self.sends()), 2)
        self.assertIn("needs you: Waiting ended: ", self.sends()[-1][1])
        for state in ("Closed", "Completed"):
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("UPDATE tasks SET state=?,blocker=?", (state, state + " decision"))
            self.listen()
        self.assertEqual(len(self.sends()), 2)

    def test_needs_you_replay_defers_delivery_until_post_sync_sweep(self):
        self.cli("create", "task", "Task")
        helper = REPORT.parents[2] / "bin/report_replay.py"
        if not helper.exists():
            self.skipTest("remote report-sync helper is not part of this setup")
        value = dict(id="a" * 32, timestamp="2026-12-01T00:00:00Z", cwd="/home/user/src", machine="remote",
                     hc_terminal_id="t9", argv=["blocker", "task", "Need a decision\nDetails"])
        command = ["/usr/bin/python3", str(helper), "--report", str(REPORT), "--db", str(self.path)]
        result = subprocess.run(command, input=json.dumps(value), text=True, capture_output=True, env=self.environment, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.sends(), [])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT event_id FROM remote_queue_imported").fetchone()[0], value["id"])
        result = subprocess.run(command + ["--notify-needs-you"], text=True, capture_output=True, env=self.environment, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.sends(), [["t19", "[pasture] task=task needs you: [remote/t9] Need a decision"]])

    def test_listener_ci_head_dedupe_and_baseline(self):
        self.listener_task()
        check = dict(name="lint", conclusion="FAILURE", detailsUrl="https://github.com/check/1")
        pr = self.listener_pr(checks=[check, check, dict(name="skip", conclusion="SKIPPED"),
                                             dict(name="cancel", conclusion="CANCELLED"), dict(name="neutral", conclusion="NEUTRAL")],
                              comments=[self.feedback("old")])
        self.listener_gh(pr)
        dry = self.listen(dry=True)
        self.assertEqual([e["check"] for e in dry["pr_events"]], ["lint"])
        self.assertEqual(self.sends(), [])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM pr_watches").fetchone()[0], 0)
        first = self.listen()
        self.assertEqual(len(first["pr_events"]), 1)
        self.assertEqual(self.cli("show", "task")["bucket"], "needs_you")
        self.assertEqual(len(self.cli("show", "task")["pending_pr_events"]), 1)
        self.assertEqual(self.listen()["pr_events"], [])
        self.assertEqual(len(self.sends()), 1)
        self.listener_gh(self.listener_pr(sha="head2", checks=[check]))
        self.assertEqual(len(self.listen()["pr_events"]), 1)
        self.cli("progress", "task", "Investigating")
        self.assertEqual(self.cli("show", "task")["bucket"], "needs_you")
        self.cli("resume", "task", "Handled")
        self.assertEqual(self.cli("show", "task")["pending_pr_events"], [])
        self.assertEqual(self.listen()["pr_events"], [])

    def test_listener_feedback_bots_own_resolved_boilerplate(self):
        self.listener_task()
        self.listener_gh(self.listener_pr())
        self.listen()
        bot = self.feedback("bot", "chatgpt-codex-connector", "Fix the race")
        threads = [dict(id="thread1", isResolved=False, comments=dict(nodes=[bot])),
                   dict(id="resolved", isResolved=True, comments=dict(nodes=[bot])),
                   dict(id="own-thread", isResolved=False, comments=dict(nodes=[self.feedback("own", "Owner")]))]
        comments = [self.feedback("own-comment", "oWnEr"),
                    self.feedback("sandbox", "github-actions", "<!-- pr-status --> PR Sandbox & Tests"),
                    self.feedback("real-actions", "github-actions", "Actual actionable finding"),
                    self.feedback("indent", "indent", "<!-- indent-pr-review-banner --> Actual bug")]
        reviews = [dict(self.feedback("review1", "devin-ai-integration"), state="CHANGES_REQUESTED"),
                   dict(self.feedback("review2", "greptile-apps"), state="COMMENTED"),
                   dict(self.feedback("approved"), state="APPROVED"),
                   dict(self.feedback("empty", body="  "), state="COMMENTED")]
        self.listener_gh(self.listener_pr(threads=threads, comments=comments, reviews=reviews))
        result = self.listen()
        self.assertEqual([e["type"] for e in result["pr_events"]].count("review_thread"), 1)
        self.assertEqual([e["type"] for e in result["pr_events"]].count("review"), 2)
        self.assertEqual([e["type"] for e in result["pr_events"]].count("comment"), 2)
        self.assertEqual(len(self.sends()), 1)
        self.assertIn("Fix CI / address these comments", self.sends()[0][1])
        self.assertIn("Fix the race", self.sends()[0][1])
        self.assertEqual(self.listen()["pr_events"], [])
        self.assertEqual(sum(e["action"] == "pr-event" for e in self.cli("show", "task")["history"]), 5)

    def test_listener_mute_merge_stop_and_closed_tasks(self):
        self.listener_task()
        self.cli("pr-watch", "task", "off")
        self.listener_gh(self.listener_pr())
        calls = len(self.gh_calls())
        self.assertEqual(self.listen()["baselined"], [])
        self.assertEqual(len(self.gh_calls()), calls)
        self.assertFalse(self.cli("show", "task")["pr_watch"])
        self.cli("pr-watch", "task", "on")
        self.assertEqual(len(self.listen()["baselined"]), 1)
        self.listener_gh(self.listener_pr(state="MERGED"))
        self.assertEqual(self.listen()["pr_events"][0]["type"], "merged")
        calls = len(self.gh_calls())
        self.assertEqual(self.listen()["pr_events"], [])
        self.assertEqual(len(self.gh_calls()), calls)
        self.listener_task("done", 2)
        self.cli("complete", "done", "Done")
        self.listener_task("closed", 3)
        self.cli("close", "closed")
        self.listen()
        self.assertEqual(len(self.gh_calls()), calls)

    def due_deliveries(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE pr_deliveries SET next_attempt_at=0")

    def test_listener_batch_fetch_routing_and_failed_send_retries(self):
        self.listener_task()
        self.cli("link", "add", "task", "pr", "https://github.com/owner/repo/pull/2")
        self.cli("worker", "attach", "task", "task-old", "--address", "t1", "--branch", "other")
        self.cli("worker", "attach", "task", "task-right", "--address", "t2", "--branch", "feature")
        terminals = [dict(address="t1", name="task-old", state="live", status="working", parent="t8"),
                     dict(address="t2", name="task-right", state="live", status="idle", parent="t9")]
        self.hc(terminals, send_fail=True)
        check = dict(context="legacy-ci", state="ERROR", targetUrl="https://github.com/status/1")
        self.listener_gh(self.listener_pr(checks=[check]), self.listener_pr(2, checks=[check]))
        result = self.listen()
        self.assertEqual(len(result["pr_events"]), 2)
        self.assertEqual(len(self.gh_calls()), 1)
        self.assertEqual(len(self.sends()), 1)
        self.assertEqual(self.sends()[0][0], "t2")
        self.hc(terminals)
        retry = self.listen()
        self.assertEqual(retry["pr_events"], [])
        self.assertEqual(retry["notifications"], [])
        self.assertEqual(len(self.sends()), 1)
        self.due_deliveries()
        self.assertTrue(self.listen()["notifications"][0]["delivered"])
        self.assertEqual(len(self.sends()), 2)
        self.due_deliveries()
        self.assertEqual(self.listen()["notifications"], [])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT DISTINCT status,recipient,attempts FROM pr_deliveries").fetchall(), [("sent", "t2", 2)])

    def test_listener_coordinator_fallback_and_single_live_worker(self):
        self.listener_task()
        self.cli("worker", "attach", "task", "task-dead", "--address", "t1")
        self.cli("pr-config", "--coordinator", "t7")
        self.assertEqual(self.cli("pr-config"), dict(default_coordinator="t7"))
        check = dict(name="lint", conclusion="TIMED_OUT", detailsUrl="https://github.com/check/1")
        self.listener_gh(self.listener_pr(checks=[check]))
        self.assertEqual(self.listen(dry=True)["notifications"][0]["recipient"], "t7")
        self.hc([dict(address="t1", name="task-dead", state="live", status="idle", parent="t8")])
        self.assertEqual(self.listen(dry=True)["notifications"][0]["recipient"], "t1")
        self.cli("worker", "attach", "task", "task-other", "--address", "t2", "--branch", "other")
        self.hc([dict(address="t1", name="task-dead", state="live", status="idle", parent="t8"),
                 dict(address="t2", name="task-other", state="live", status="working", parent="t9"),
                 dict(address="t9", state="live")])
        self.assertEqual(self.listen(dry=True)["notifications"][0]["recipient"], "t9")

    def test_listener_live_lead_precedes_branch_matched_worker(self):
        self.listener_task()
        self.cli("worker", "attach", "task", "task-lead", "--address", "t1", "--role", "lead")
        self.cli("worker", "attach", "task", "task-impl", "--address", "t2", "--branch", "feature")
        self.hc([dict(address="t1", name="task-lead", state="live"),
                 dict(address="t2", name="task-impl", state="live")])
        self.listener_gh(self.listener_pr(checks=[dict(name="ci", conclusion="FAILURE")]))
        self.assertEqual(self.listen(dry=True)["notifications"][0]["recipient"], "t1")
        self.assertEqual(self.listen()["notifications"][0]["recipient"], "t1")
        self.assertEqual([send[0] for send in self.sends()], ["t1"])

    def test_listener_dead_lead_uses_branch_matched_worker(self):
        self.listener_task()
        self.cli("worker", "attach", "task", "task-impl", "--address", "t2", "--branch", "feature")
        self.cli("worker", "attach", "task", "task-lead", "--address", "t1", "--role", "lead")
        self.listener_gh(self.listener_pr(checks=[dict(name="ci", conclusion="FAILURE")]))
        for state in ("dead", None):
            with self.subTest(lead_state=state):
                terminals = [dict(address="t2", name="task-impl", state="live")]
                if state:
                    terminals.append(dict(address="t1", name="task-lead", state=state))
                self.hc(terminals)
                self.assertEqual(self.listen(dry=True)["notifications"][0]["recipient"], "t2")

    def test_listener_no_lead_or_live_worker_uses_coordinator(self):
        self.listener_task()
        self.cli("pr-config", "--coordinator", "t7")
        self.hc([dict(address="t7", state="live")])
        self.listener_gh(self.listener_pr(checks=[dict(name="ci", conclusion="FAILURE")]))
        self.assertEqual(self.listen()["notifications"][0]["recipient"], "t7")
        self.assertEqual([send[0] for send in self.sends()], ["t7"])

    def test_listener_label_only_lead_precedes_branch_matched_worker(self):
        self.listener_task()
        self.cli("worker", "attach", "task", "task-impl", "--address", "t2", "--branch", "feature")
        self.hc([dict(address="t3", state="live", labels=dict(role="lead", task="other")),
                 dict(address="t4", state="dead", labels=dict(role="lead", task="task")),
                 dict(address="t5", state="live", labels=dict(role="impl", task="task")),
                 dict(address="t1", state="live", labels=dict(role="lead", task="task")),
                 dict(address="t2", name="task-impl", state="live")])
        self.listener_gh(self.listener_pr(checks=[dict(name="ci", conclusion="FAILURE")]))
        self.assertEqual(self.listen(dry=True)["notifications"][0]["recipient"], "t1")
        self.assertEqual(self.listen()["notifications"][0]["recipient"], "t1")

    def test_listener_most_recently_attached_live_lead(self):
        self.listener_task()
        for name, address in (("old", "t1"), ("new", "t2")):
            self.cli("worker", "attach", "task", name, "--address", address, "--role", "lead")
        self.hc([dict(address="t1", name="old", state="live"),
                 dict(address="t2", name="new", state="live"),
                 dict(address="t3", state="live", labels=dict(role="lead", task="task"))])
        self.listener_gh(self.listener_pr(checks=[dict(name="ci", conclusion="FAILURE")]))
        self.assertEqual(self.listen(dry=True)["notifications"][0]["recipient"], "t2")
        self.cli("worker", "attach", "task", "old", "--branch", "other")
        self.assertEqual(self.listen(dry=True)["notifications"][0]["recipient"], "t1")

    def test_listener_lead_route_wins_shared_pr_delivery(self):
        self.listener_task("owner")
        self.listener_task("aggregate")
        self.cli("link", "add", "aggregate", "pr", "https://github.com/owner/repo/pull/2")
        self.cli("worker", "attach", "owner", "impl", "--address", "t2", "--branch", "feature")
        self.cli("worker", "attach", "aggregate", "lead", "--address", "t1", "--role", "lead")
        self.hc([dict(address="t1", name="lead", state="live"),
                 dict(address="t2", name="impl", state="live")])
        self.listener_gh(self.listener_pr(checks=[dict(name="ci", conclusion="FAILURE")]), self.listener_pr(2))
        result = self.listen()
        self.assertEqual([(n["id"], n["recipient"]) for n in result["notifications"]], [("aggregate", "t1")])
        self.assertEqual([send[0] for send in self.sends()], ["t1"])

    def test_listener_lead_retries_fall_back_to_parent_or_default_coordinator(self):
        for index, (attached, parent_live) in enumerate(((True, True), (True, False),
                                                        (False, True), (False, False)), 1):
            with self.subTest(attached=attached, parent_live=parent_live):
                task_id = f"task-{index}"
                self.listener_task(task_id, index)
                if attached:
                    self.cli("worker", "attach", task_id, "lead", "--address", "t1", "--role", "lead")
                self.cli("worker", "attach", task_id, "impl", "--address", "t2", "--branch", "feature")
                self.cli("pr-config", "--coordinator", "t7")
                terminals = [dict(address="t1", name="lead", state="live", parent="t8",
                                  labels=dict(role="lead", task=task_id)),
                             dict(address="t2", name="impl", state="live", parent="t9"),
                             dict(address="t8", state="live" if parent_live else "dead"),
                             dict(address="t9", state="live"), dict(address="t7", state="live")]
                self.hc(terminals, send_fail=True)
                self.listener_gh(self.listener_pr(index, checks=[dict(name="ci", conclusion="FAILURE")]))
                before = len(self.sends())
                self.assertEqual(self.listen()["notifications"][0]["recipient"], "t1")
                for _ in range(2):
                    self.due_deliveries()
                    self.assertEqual(self.listen()["notifications"][0]["recipient"], "t1")
                self.hc(terminals)
                self.due_deliveries()
                fallback = self.listen()["notifications"][0]
                expected = "t8" if parent_live else "t7"
                self.assertEqual(fallback["recipient"], expected)
                self.assertTrue(fallback["fallback"])
                self.assertTrue(fallback["delivered"])
                self.assertEqual([send[0] for send in self.sends()[before:]], ["t1"] * 3 + [expected])
                self.cli("close", task_id)

    def test_listener_superseded_ci_clears_before_retry_without_resume(self):
        self.listener_task()
        self.cli("worker", "attach", "task", "impl", "--address", "t2")
        self.hc([dict(address="t2", name="impl", state="live", status="working")], send_fail=True)
        checks = [dict(name=name, conclusion="FAILURE") for name in ("test", "lint", "aggregate")]
        self.listener_gh(self.listener_pr(sha="5bd582d", checks=checks))
        self.listen()
        self.assertTrue(self.cli("show", "task")["needs_you"])
        self.due_deliveries()
        self.listener_gh(self.listener_pr(sha="6d2c5bc"))
        preview = self.listen(dry=True)
        self.assertEqual(len(preview["cleared_pr_events"]), 3)
        self.assertEqual(len(self.cli("show", "task")["pending_pr_events"]), 3)
        result = self.listen()
        task = self.cli("show", "task")
        self.assertEqual(len(result["cleared_pr_events"]), 3)
        self.assertEqual(result["notifications"], [])
        self.assertEqual(task["pending_pr_events"], [])
        self.assertFalse(task["needs_you"])
        self.assertEqual(task["bucket"], "in_flight")
        self.assertEqual(len(self.sends()), 1)
        self.assertEqual(len([e for e in task["history"] if e["action"] == "pr-event-cleared" and "6d2c5bc" in e["message"]]), 3)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT DISTINCT status FROM pr_deliveries").fetchall(), [("suppressed",)])
        self.assertEqual(self.listen()["cleared_pr_events"], [])

    def test_listener_current_head_success_only_and_latest_rerun(self):
        self.listener_task()
        check = dict(name="lint", conclusion="FAILURE", startedAt="2026-12-01T01:00:00Z")
        self.listener_gh(self.listener_pr(checks=[check]))
        self.listen()
        for checks in ([], [dict(check, conclusion=None)], [dict(check, conclusion="CANCELLED")]):
            self.listener_gh(self.listener_pr(checks=checks))
            self.assertEqual(self.listen()["cleared_pr_events"], [])
            self.assertEqual(len(self.cli("show", "task")["pending_pr_events"]), 1)
        self.listener_gh(self.listener_pr(checks=[check, dict(check, conclusion="SUCCESS", startedAt="2026-12-01T02:00:00Z")]))
        result = self.listen()
        self.assertEqual(len(result["cleared_pr_events"]), 1)
        self.assertEqual(result["pr_events"], [])
        self.assertEqual(self.cli("show", "task")["pending_pr_events"], [])
        self.assertEqual(len(self.sends()), 1)

    def test_listener_review_clears_on_later_approval_and_explicit_mention(self):
        self.listener_task()
        self.listener_gh(self.listener_pr())
        self.listen()
        review = dict(self.feedback("review"), state="CHANGES_REQUESTED", submittedAt="2026-12-01T01:00:00Z")
        comment = dict(self.feedback("comment", "Other"), createdAt="2026-12-01T01:00:00Z")
        self.listener_gh(self.listener_pr(reviews=[review], comments=[comment]))
        self.listen()
        approval = dict(self.feedback("approved"), state="APPROVED", submittedAt="2026-12-01T03:00:00Z")
        reply = dict(self.feedback("reply", "Owner", "@Other, addressed this."), createdAt="2026-12-01T03:00:00Z")
        self.listener_gh(self.listener_pr(reviews=[review, approval], comments=[comment, reply]))
        self.assertEqual(len(self.listen()["cleared_pr_events"]), 2)
        self.assertEqual(self.cli("show", "task")["pending_pr_events"], [])

    def test_listener_auto_clear_restores_listener_state_preserves_blocker(self):
        self.listener_task()
        self.cli("wait", "task", "Waiting", "--flag", "rollout")
        self.listener_gh(self.listener_pr(checks=[dict(context="ci", state="FAILURE")]))
        self.listen()
        self.assertEqual(self.cli("show", "task")["state"], "Needs you")
        self.listener_gh(self.listener_pr(checks=[dict(context="ci", state="SUCCESS")]))
        self.listen()
        task = self.cli("show", "task")
        self.assertEqual(task["state"], "Working")
        self.assertFalse(task["needs_you"])
        self.cli("blocker", "task", "Need Owner decision")
        self.listener_gh(self.listener_pr(sha="head2", checks=[dict(context="ci", state="ERROR")]))
        self.listen()
        self.listener_gh(self.listener_pr(sha="head3"))
        self.listen()
        task = self.cli("show", "task")
        self.assertEqual(task["pending_pr_events"], [])
        self.assertEqual(task["blocker"], "Need Owner decision")
        self.assertTrue(task["needs_you"])

    def test_listener_feedback_resolved_answered_dismissed_and_unrelated_reply(self):
        self.listener_task()
        self.listener_gh(self.listener_pr())
        self.listen()
        comment = dict(self.feedback("comment"), createdAt="2026-12-01T01:00:00Z")
        review = dict(self.feedback("review"), state="CHANGES_REQUESTED", submittedAt="2026-12-01T01:00:00Z")
        threads = [dict(id=name, isResolved=False, comments=dict(nodes=[self.feedback(name)])) for name in ("resolved", "answered", "outstanding")]
        self.listener_gh(self.listener_pr(comments=[comment], reviews=[review], threads=threads))
        self.listen()
        self.assertEqual(len(self.cli("show", "task")["pending_pr_events"]), 5)
        own = dict(self.feedback("reply", "Owner", "Unrelated progress update"), createdAt="2026-12-01T02:00:00Z")
        self.listener_gh(self.listener_pr(comments=[comment, own], reviews=[review], threads=threads))
        self.assertEqual(self.listen()["cleared_pr_events"], [])
        threads[0]["isResolved"] = True
        threads[1]["comments"]["nodes"].append(self.feedback("reply", "Owner", "Fixed"))
        own["body"] = "Addressed " + comment["url"]
        review["state"] = "DISMISSED"
        self.listener_gh(self.listener_pr(comments=[comment, own], reviews=[review], threads=threads))
        result = self.listen()
        self.assertEqual(len(result["cleared_pr_events"]), 4)
        self.assertEqual([e["key"] for e in self.cli("show", "task")["pending_pr_events"]], ["review_thread:outstanding"])
        self.assertEqual(len(self.sends()), 1)

    def test_listener_review_answer_and_thread_reply_pagination(self):
        self.listener_task()
        self.listener_gh(self.listener_pr())
        self.listen()
        review = dict(self.feedback("review"), state="COMMENTED", submittedAt="2026-12-01T01:00:00Z")
        thread = dict(id="thread", isResolved=False, comments=dict(nodes=[self.feedback("root")]))
        self.listener_gh(self.listener_pr(reviews=[review], threads=[thread]))
        self.listen()
        thread["comments"]["pageInfo"] = dict(hasNextPage=True, endCursor="next-replies")
        reply = dict(self.feedback("answer", "Author", "Fixed " + review["url"]), createdAt="2026-12-01T02:00:00Z")
        self.listener_gh(self.listener_pr(author=dict(login="Author"), reviews=[review], comments=[reply], threads=[thread]),
                         thread_replies=dict(nodes=[self.feedback("thread-answer", "Author")], pageInfo=dict(hasNextPage=False, endCursor=None)))
        self.assertEqual(len(self.listen()["cleared_pr_events"]), 2)
        self.assertEqual(self.cli("show", "task")["pending_pr_events"], [])
        self.assertTrue(any('node(id:' in call for call in self.gh_calls()))

    def test_listener_timeout_crash_lease_retry_and_no_success_replay(self):
        self.listener_task()
        self.hc(send_timeout=True)
        self.listener_gh(self.listener_pr(checks=[dict(name="ci", conclusion="FAILURE")]))
        result = self.listen()
        self.assertFalse(result["notifications"][0]["delivered"])
        with closing(sqlite3.connect(self.path)) as db:
            status, attempts, due = db.execute("SELECT status,attempts,next_attempt_at FROM pr_deliveries").fetchone()
        self.assertEqual((status, attempts), ("failed", 1))
        self.assertGreater(due, time.time())
        self.hc()
        self.assertEqual(self.listen()["notifications"], [])
        # Simulate an interrupted process after committing the attempt lease.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE pr_deliveries SET status='attempted',next_attempt_at=0")
        self.assertTrue(self.listen()["notifications"][0]["delivered"])
        self.due_deliveries()
        self.assertEqual(self.listen()["notifications"], [])
        self.assertEqual(len(self.sends()), 2)
        actions = [e["action"] for e in self.cli("show", "task")["history"]]
        self.assertEqual(actions.count("pr-notify-attempt"), 2)
        self.assertIn("pr-notify-failed", actions)
        self.assertIn("pr-notify-sent", actions)

    def test_listener_bounded_retries_fallback_to_original_worker_coordinator(self):
        self.listener_task()
        self.cli("worker", "attach", "task", "right", "--address", "t2", "--branch", "feature")
        self.cli("worker", "attach", "task", "other", "--address", "t3", "--branch", "other")
        terminals = [dict(address="t2", name="right", state="live", parent="t99"),
                     dict(address="t3", name="other", state="live", parent="t19"),
                     dict(address="t99", state="live"), dict(address="t19", state="live")]
        self.hc(terminals, send_fail=True)
        self.listener_gh(self.listener_pr(checks=[dict(name="ci", conclusion="FAILURE")]))
        self.listen()
        for attempt in range(2, 7):
            self.due_deliveries()
            before = time.time()
            result = self.listen()
            self.assertEqual(result["notifications"][0]["attempt"], (attempt - 1) % 3 + 1)
            with closing(sqlite3.connect(self.path)) as db:
                due = db.execute("SELECT next_attempt_at FROM pr_deliveries").fetchone()[0]
            self.assertGreaterEqual(due - before, 60 * 2 ** ((attempt - 1) % 3))
        self.due_deliveries()
        self.assertEqual(self.listen()["notifications"], [])
        self.due_deliveries()
        self.assertEqual(self.listen()["notifications"], [])
        self.assertEqual([send[0] for send in self.sends()], ["t2"] * 3 + ["t99"] * 3)
        task = self.cli("show", "task")
        self.assertEqual(len(task["pending_pr_events"]), 1)
        actions = [e["action"] for e in task["history"]]
        self.assertEqual(actions.count("pr-notify-attempt"), 6)
        self.assertEqual(actions.count("pr-notify-failed"), 6)
        self.assertEqual(actions.count("pr-notify-fallback"), 1)
        self.assertEqual(actions.count("pr-notify-exhausted"), 1)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT status,recipient,attempts,fallback_used FROM pr_deliveries").fetchall(), [("exhausted", "t99", 3, 1)])

    def test_listener_successful_coordinator_fallback_no_duplicate_task_fanout(self):
        self.listener_task("owner")
        self.listener_task("mirror")
        self.cli("worker", "attach", "owner", "impl", "--address", "t2")
        terminals = [dict(address="t2", name="impl", state="live", parent="t99"), dict(address="t99", state="live")]
        self.hc(terminals, send_fail=True)
        self.listener_gh(self.listener_pr(checks=[dict(name="ci", conclusion="FAILURE")]))
        self.listen()
        for _ in range(2):
            self.due_deliveries()
            self.parallel([("listen", "--once")] * 3)
        self.hc(terminals)
        self.due_deliveries()
        result = self.listen()
        self.assertEqual(result["notifications"][0]["recipient"], "t99")
        self.assertTrue(result["notifications"][0]["delivered"])
        self.cli("pr-config", "--coordinator", "t7")
        self.due_deliveries()
        self.assertEqual(self.listen()["notifications"], [])
        self.assertEqual([s[0] for s in self.sends()], ["t2", "t2", "t2", "t99"])
        self.assertTrue(all("task=owner " in s[1] for s in self.sends()))

    def test_listener_initial_coordinator_has_one_bounded_route(self):
        self.listener_task()
        self.cli("pr-config", "--coordinator", "t99")
        self.hc([dict(address="t99", state="live", parent="t19"), dict(address="t19", state="live")], send_fail=True)
        self.listener_gh(self.listener_pr(checks=[dict(name="ci", conclusion="FAILURE")]))
        self.listen()
        for _ in range(3):
            self.due_deliveries()
            self.listen()
        self.assertEqual([s[0] for s in self.sends()], ["t99"] * 3)
        self.assertIn("pr-notify-exhausted", [e["action"] for e in self.cli("show", "task")["history"]])

    def test_listener_acknowledged_muted_draft_closed_retries_and_fetch_failure(self):
        for mode in ("resume", "mute", "draft", "close", "complete", "fetch"):
            with self.subTest(mode=mode):
                task_id = "task-" + mode
                self.listener_task(task_id)
                self.hc(send_fail=True)
                self.listener_gh(self.listener_pr(checks=[dict(name=mode, conclusion="FAILURE")]))
                self.listen()
                count = len(self.sends())
                self.due_deliveries()
                if mode in ("resume", "close", "complete"):
                    self.cli(mode, task_id, "Handled")
                elif mode == "mute":
                    self.cli("pr-watch", task_id, "off")
                self.listener_gh(self.listener_pr(isDraft=mode == "draft"), **(dict(errors=[dict(message="failed")]) if mode == "fetch" else {}))
                history = self.cli("show", task_id)["history"]
                self.listen()
                self.assertEqual(len(self.sends()), count)
                if mode in ("close", "complete", "fetch"):
                    self.assertEqual(self.cli("show", task_id)["history"], history)
                self.cli("pr-watch", task_id, "off")

    def test_v8_retry_migration_backup_and_failed_delivery_recovery(self):
        self.listener_task()
        self.hc(send_fail=True)
        self.listener_gh(self.listener_pr(checks=[dict(name="ci", conclusion="FAILURE")]))
        self.listen()
        with closing(sqlite3.connect(self.path)) as db, db:
            for name in ("attempts", "next_attempt_at", "fallback_recipient", "fallback_used"):
                db.execute("ALTER TABLE pr_deliveries DROP COLUMN " + name)
            db.execute("PRAGMA user_version=8")
            original = db.execute("SELECT * FROM pr_deliveries").fetchall()
        self.cli("show", "task")
        with closing(sqlite3.connect(self.backups()[0])) as backup, closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(backup.execute("PRAGMA user_version").fetchone()[0], 8)
            self.assertEqual(backup.execute("SELECT * FROM pr_deliveries").fetchall(), original)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 10)
        self.hc()
        self.assertTrue(self.listen()["notifications"][0]["delivered"])
        self.assertEqual(len(self.sends()), 2)

    def test_listener_fetch_failure_dry_run_lock_and_waiting(self):
        self.listener_task()
        self.cli("wait", "task", "Waiting", "--flag", "rollout")
        self.listener_gh(self.listener_pr())
        self.listen()
        self.listener_gh(self.listener_pr(comments=[self.feedback("new")]), errors=[dict(message="rate limited")])
        self.assertTrue(self.listen()["pr_fetch_failed"])
        self.assertEqual(self.sends(), [])
        self.assertEqual(self.cli("show", "task")["state"], "Waiting")
        self.listener_gh(self.listener_pr(comments=[self.feedback("new")]))
        before = self.cli("show", "task")
        self.assertEqual(self.listen(dry=True)["pr_events"][0]["type"], "comment")
        self.assertEqual(self.cli("show", "task"), before)
        with open(str(self.path) + ".check.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertTrue(self.listen()["busy"])
            self.assertTrue(self.listen(dry=True)["busy"])
        self.listen()
        task = self.cli("show", "task")
        self.assertEqual(task["state"], "Needs you")
        self.assertEqual(task["bucket"], "needs_you")
        self.assertTrue(task["needs_you"])

    def test_listener_global_delivery_owning_task_restart_and_concurrency(self):
        self.listener_task("aggregate")
        self.cli("link", "add", "aggregate", "pr", "https://github.com/owner/repo/pull/2")
        self.listener_task("owner")
        self.cli("worker", "attach", "aggregate", "queue-impl", "--address", "t1", "--branch", "other")
        self.cli("worker", "attach", "owner", "owner-impl", "--address", "t2", "--branch", "feature")
        self.hc([dict(address="t1", name="queue-impl", state="live", status="working", parent="t99"),
                 dict(address="t2", name="owner-impl", state="live", status="idle", parent="t19"),
                 dict(address="t99", state="live"), dict(address="t19", state="live")])
        check = dict(name="👖 frontend-lint", conclusion="FAILURE", detailsUrl="https://github.com/check/1")
        self.listener_gh(self.listener_pr(checks=[check]), self.listener_pr(2))
        preview = self.listen(dry=True)
        self.assertEqual(len(preview["notifications"]), 1)
        self.assertEqual(preview["notifications"][0]["id"], "owner")
        outcomes = self.parallel([("listen", "--once")] * 4)
        self.assertEqual(sum(len(o.get("notifications", [])) for o in outcomes), 1)
        self.assertEqual(len(self.sends()), 1)
        self.assertEqual(self.sends()[0][0], "t2")
        self.assertIn("events=ci_failed:👖 frontend-lint", self.sends()[0][1])
        self.assertEqual(self.sends()[0][1].count("branch=feature"), 1)
        self.hc([])
        self.cli("pr-config", "--coordinator", "t99")
        self.listen()
        self.assertEqual(len(self.sends()), 1)
        self.assertEqual(len(self.cli("show", "aggregate")["pending_pr_events"]), 1)
        self.assertEqual(len(self.cli("show", "owner")["pending_pr_events"]), 1)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT recipient,status FROM pr_deliveries").fetchall(), [("t2", "sent")])

    def test_listener_live_parent_config_fallback_and_lifetime_lock(self):
        self.listener_task()
        self.cli("worker", "attach", "task", "worker", "--address", "t1")
        self.cli("pr-config", "--coordinator", "t7")
        check = dict(name="lint", conclusion="FAILURE", detailsUrl="https://github.com/check/1")
        self.listener_gh(self.listener_pr(checks=[check]))
        self.hc([dict(address="t1", name="worker", state="dead", parent="t9"), dict(address="t9", state="live")])
        self.assertEqual(self.listen(dry=True)["notifications"][0]["recipient"], "t9")
        self.hc([dict(address="t1", name="worker", state="dead", parent="t9"), dict(address="t9", state="dead")])
        self.assertEqual(self.listen(dry=True)["notifications"][0]["recipient"], "t7")
        self.cli("pr-config", "--coordinator", "t7,t8", ok=False)
        with open(str(self.path) + ".listen.check.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertTrue(self.cli("listen")["listener_running"])

    def test_v6_global_delivery_migration_seeds_without_replay(self):
        self.listener_task()
        check = dict(name="lint", conclusion="FAILURE", detailsUrl="https://github.com/check/1")
        self.listener_gh(self.listener_pr(checks=[check]))
        self.listen()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TABLE pr_deliveries")
            db.execute("DROP TABLE report_config")
            db.execute("PRAGMA user_version=6")
        self.cli("pr-config", "--coordinator", "t99")
        self.listen()
        self.assertEqual(len(self.sends()), 1)
        with closing(sqlite3.connect(self.backups()[0])) as backup, closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(backup.execute("PRAGMA user_version").fetchone()[0], 6)
            self.assertEqual(db.execute("SELECT recipient,status FROM pr_deliveries").fetchall(), [("legacy", "sent")])

    def test_listener_linked_wait_filters_own_and_boilerplate_shares_batch(self):
        self.listener_task()
        self.cli("wait", "task", "Waiting for PR", "--pr", "1")
        self.listener_gh(self.listener_pr())
        self.listen()
        comments = [self.feedback("mine", "Owner"), self.feedback("sandbox", "github-actions", "<!-- pr-status -->")]
        self.listener_gh(self.listener_pr(comments=comments))
        calls = len(self.gh_calls())
        self.assertEqual(self.listen()["pr_events"], [])
        self.assertEqual(len(self.gh_calls()), calls + 1)
        self.assertEqual(self.cli("show", "task")["state"], "Waiting")
        self.listener_gh(self.listener_pr(comments=comments, reviews=[dict(self.feedback("approval", "Reviewer"), state="APPROVED")]))
        self.assertEqual(len(self.listen()["fired"]), 1)

    def test_listener_pagination_baselines_and_detects_second_page(self):
        self.listener_task()
        page1 = self.listener_pr(comments=[self.feedback("old")])
        page1["comments"]["pageInfo"] = dict(hasNextPage=True, endCursor="cursor1")
        page2 = self.listener_pr(comments=[self.feedback("page2")])
        self.listener_gh(page1, graphql_pages={"1":page2})
        self.assertEqual(self.listen()["pr_events"], [])
        self.assertEqual(len(self.gh_calls()), 2)
        page2["comments"]["nodes"].append(self.feedback("new", "indent", "Second page finding"))
        self.listener_gh(page1, graphql_pages={"1":page2})
        result = self.listen()
        self.assertEqual(len(result["pr_events"]), 1)
        self.assertEqual(result["pr_events"][0]["excerpt"], "Second page finding")
        self.assertEqual(len(self.gh_calls()), 4)

    def test_listener_draft_ignored_then_ready_rebaselines_feedback_and_ci(self):
        self.listener_task()
        check = dict(name="lint", conclusion="FAILURE", detailsUrl="https://github.com/check/1")
        feedback = self.feedback("during-draft")
        thread = dict(id="draft-thread", isResolved=False, comments=dict(nodes=[feedback]))
        review = dict(self.feedback("draft-review"), state="CHANGES_REQUESTED")
        draft = self.listener_pr(isDraft=True, checks=[check], comments=[feedback], threads=[thread], reviews=[review])
        self.listener_gh(draft)
        before = self.cli("show", "task")
        preview = self.listen(dry=True)
        self.assertEqual(preview["skipped_drafts"], [dict(id="task", pr=draft["url"])])
        self.assertEqual(preview["pr_events"], [])
        self.assertEqual(self.cli("show", "task"), before)
        self.assertEqual(self.listen()["notifications"], [])
        self.assertEqual(self.cli("show", "task"), before)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT draft,terminal FROM pr_watches").fetchall(), [(1,0)])
            for table in ("pr_seen", "pr_events", "pr_deliveries"):
                self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)
        self.assertIn("isDraft", json.loads(self.gh_calls()[0])[-1])
        ready = dict(draft, isDraft=False)
        self.listener_gh(ready)
        result = self.listen()
        self.assertEqual(result["baselined"][0]["reason"], "ready")
        self.assertEqual([e["type"] for e in result["pr_events"]], ["ci_failed"])
        self.assertEqual(self.listen()["pr_events"], [])
        ready["comments"]["nodes"].append(self.feedback("after-ready"))
        self.listener_gh(ready)
        self.assertEqual([e["key"] for e in self.listen()["pr_events"]], ["comment:after-ready"])
        self.listener_gh(self.listener_pr(isDraft=True, sha="newhead", checks=[check]))
        before = self.cli("show", "task")
        draft_result = self.listen()
        self.assertEqual(draft_result["notifications"], [])
        self.assertEqual(len(draft_result["cleared_pr_events"]), 1)
        after = self.cli("show", "task")
        self.assertEqual([e["type"] for e in after["pending_pr_events"]], ["comment"])
        self.assertEqual(after["history"][:-1], before["history"])
        self.assertEqual(after["history"][-1]["action"], "pr-event-cleared")
        self.listener_gh(self.listener_pr(sha="newhead", checks=[check]))
        self.assertEqual([e["type"] for e in self.listen()["pr_events"]], ["ci_failed"])
        self.assertEqual(self.listen()["pr_events"], [])
        self.assertEqual(len(self.sends()), 3)

    def test_listener_draft_wait_ready_baseline_does_not_wake(self):
        self.listener_task()
        self.cli("wait", "task", "PR", "--pr", "1")
        approval = dict(self.feedback("draft-approval"), state="APPROVED", submittedAt="2999-01-01T00:00:00Z")
        self.listener_gh(self.listener_pr(isDraft=True, reviewDecision="APPROVED", reviews=[approval]))
        before = self.cli("show", "task")["history"]
        self.assertEqual(self.listen()["fired"], [])
        self.assertEqual(self.cli("show", "task")["history"], before)
        self.listener_gh(self.listener_pr(reviewDecision="APPROVED", reviews=[approval]))
        self.assertEqual(self.listen()["fired"], [])
        self.assertEqual(self.listen()["fired"], [])
        self.assertEqual(self.cli("show", "task")["state"], "Waiting")
        self.assertEqual(self.cli("show", "task")["history"], before)
        self.listener_gh(self.listener_pr(reviewDecision="APPROVED", reviews=[approval, dict(self.feedback("new-approval"), state="APPROVED")]))
        self.assertEqual(len(self.listen()["fired"]), 1)

    def test_listener_draft_closed_stops_without_events(self):
        self.listener_task()
        self.listener_gh(self.listener_pr(isDraft=True))
        self.listen()
        self.listener_gh(self.listener_pr(isDraft=True, state="CLOSED"))
        self.assertEqual(self.listen()["pr_events"], [])
        calls = len(self.gh_calls())
        self.listen()
        self.assertEqual(len(self.gh_calls()), calls)
        self.assertEqual(self.sends(), [])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT terminal FROM pr_watches").fetchone()[0], 1)

    def test_listener_closed_completed_and_closure_during_fetch_ignore_events(self):
        check = dict(name="lint", conclusion="FAILURE", detailsUrl="https://github.com/check/1")
        for task, action in (("closed", "close"), ("completed", "complete")):
            self.listener_task(task)
            self.cli(action, task, "Finished")
        snapshots = {task:self.cli("show", task) for task in ("closed", "completed")}
        self.listener_gh(self.listener_pr(checks=[check], comments=[self.feedback("new")]))
        calls = len(self.gh_calls())
        self.assertEqual(self.listen()["pr_events"], [])
        self.assertEqual(len(self.gh_calls()), calls)
        for task, before in snapshots.items():
            self.assertEqual(self.cli("show", task), before)
        for task, action in (("closing", "close"), ("completing", "complete")):
            self.listener_task(task)
            self.listener_gh(self.listener_pr(checks=[check]), delay=0.5)
            calls = len(self.gh_calls())
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(self.listen)
                self.eventually(lambda: len(self.gh_calls()) > calls)
                self.cli(action, task, "Finished during fetch")
                before = self.cli("show", task)
                self.assertEqual(future.result()["pr_events"], [])
            self.assertEqual(self.cli("show", task), before)
        self.assertEqual(self.sends(), [])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM pr_events").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM pr_deliveries").fetchone()[0], 0)

    def test_listener_closed_pending_outbox_unchanged_and_no_failure_history(self):
        self.listener_task()
        check = dict(name="lint", conclusion="FAILURE", detailsUrl="https://github.com/check/1")
        self.listener_gh(self.listener_pr(checks=[check]))
        self.listen()
        self.cli("close", "task")
        with closing(sqlite3.connect(self.path)) as db, db:
            # Simulate an unclaimed historical row on a now closed task.
            db.execute("UPDATE pr_events SET delivered=0")
            db.execute("DELETE FROM pr_deliveries")
            before_events = db.execute("SELECT * FROM pr_events").fetchall()
        before = self.cli("show", "task")
        count = len(self.sends())
        self.assertEqual(self.listen()["notifications"], [])
        self.assertEqual(self.cli("show", "task"), before)
        self.assertEqual(len(self.sends()), count)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT * FROM pr_events").fetchall(), before_events)
        self.listener_task("close-on-send", 2)
        self.environment.update(TEST_REPORT_PATH=str(REPORT), TEST_REPORT_DB=str(self.path))
        self.hc(send_fail=True, close_task_on_send="close-on-send")
        self.listener_gh(self.listener_pr(2, checks=[check]))
        self.listen()
        task = self.cli("show", "close-on-send")
        self.assertEqual(task["state"], "Closed")
        self.assertEqual(task["history"][-1]["action"], "close")
        self.assertFalse(any(e["action"] == "pr-notify-failed" for e in task["history"]))

    def test_v7_draft_marker_migration_preserves_data_and_backups(self):
        self.listener_task()
        self.listener_gh(self.listener_pr())
        self.listen()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE pr_watches DROP COLUMN draft")
            db.execute("PRAGMA user_version=7")
            tables = ("tasks", "events", "links", "workers", "pr_seen", "pr_events", "pr_deliveries")
            original = {table:db.execute("SELECT * FROM " + table).fetchall() for table in tables}
        self.cli("show", "task")
        with closing(sqlite3.connect(self.backups()[0])) as backup, closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(backup.execute("PRAGMA user_version").fetchone()[0], 7)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 10)
            self.assertEqual(db.execute("SELECT draft FROM pr_watches").fetchall(), [(0,)])
            for table, rows in original.items():
                self.assertEqual(db.execute("SELECT * FROM " + table).fetchall(), rows)
                self.assertEqual(backup.execute("SELECT * FROM " + table).fetchall(), rows)

    def test_v5_listener_migration_backup(self):
        self.listener_task()
        self.cli("worker", "attach", "task", "task-impl", "--address", "t1")
        with closing(sqlite3.connect(self.path)) as db, db:
            for table in ("pr_events", "pr_seen", "pr_watches", "pr_preferences"):
                db.execute("DROP TABLE " + table)
            db.execute("PRAGMA user_version=5")
            original = {table: db.execute("SELECT * FROM " + table).fetchall() for table in ("tasks", "events", "links", "workers", "recurrences")}
        self.cli("show", "task")
        with closing(sqlite3.connect(self.backups()[0])) as backup, closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(backup.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 10)
            for table, rows in original.items():
                self.assertEqual(db.execute("SELECT * FROM " + table).fetchall(), rows)
                self.assertEqual(backup.execute("SELECT * FROM " + table).fetchall(), rows)

    def eventually(self, predicate, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.05)
        self.fail("Timed out waiting for background check")

    def gh_calls(self):
        return self.gh_log.read_text().splitlines() if self.gh_log.exists() else []

    def hc(self, terminals=(), **options):
        self.hc_fixture.write_text(json.dumps(dict(terminals=list(terminals), **options)))

    def cli(self, *args, ok=True):
        if args[0] == "list" and not self.auto_check and self.path.exists():
            # Generic checks must not mutate copied real Waiting tasks in the
            # background. The dedicated trigger test exercises actual spawning.
            with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
                if db.execute("PRAGMA user_version").fetchone()[0] >= 3:
                    db.execute("UPDATE report_checks SET last_started=?", (time.time(),))
        result = subprocess.run([sys.executable, str(REPORT), "--db", str(self.path), *args],
                                capture_output=True, text=True, timeout=25, env=self.environment)
        if not ok:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            return result.stderr
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def parallel(self, commands):
        with ThreadPoolExecutor(max_workers=12) as pool:
            return list(pool.map(lambda command: self.cli(*command), commands))

    def backups(self):
        # WAL databases may have their own -wal/-shm sidecars; those aren't backups.
        return [path for path in self.path.parent.glob("reports.sqlite3.backup-*")
                if not path.name.endswith(("-wal", "-shm"))]

    def legacy(self, mode="DELETE"):
        db = sqlite3.connect(self.path)
        db.execute("PRAGMA journal_mode=" + mode)
        db.execute("CREATE TABLE tasks(id TEXT PRIMARY KEY,title TEXT NOT NULL,state TEXT NOT NULL,progress TEXT,blocker TEXT,result TEXT)")
        db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY,task_id TEXT NOT NULL,action TEXT NOT NULL,message TEXT NOT NULL,at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        db.execute("INSERT INTO tasks VALUES ('old','Existing task','Needs you','progress','blocker',NULL)")
        db.execute("INSERT INTO events VALUES (9,'old','blocker','blocker','2020-01-02 03:04:05')")
        db.commit()
        return db

    def test_migration_and_backup_including_wal(self):
        for mode in ("DELETE", "WAL"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory(dir=self.temp.name) as directory:
                self.path = Path(directory) / "reports.sqlite3"
                original = self.legacy(mode)
                self.addCleanup(original.close)
                tasks = original.execute("SELECT * FROM tasks").fetchall()
                events = original.execute("SELECT * FROM events").fetchall()
                task = self.cli("show", "old")
                self.assertEqual(task["workers"], [])
                self.assertEqual(task["links"], [])
                self.assertEqual(task["history"][0]["seq"], 9)
                backups = self.backups()
                self.assertEqual(len(backups), 1)
                with closing(sqlite3.connect(backups[0])) as backup:
                    self.assertEqual(backup.execute("PRAGMA user_version").fetchone()[0], 0)
                    self.assertEqual(backup.execute("SELECT * FROM tasks").fetchall(), tasks)
                    self.assertEqual(backup.execute("SELECT * FROM events").fetchall(), events)
                    self.assertIsNone(backup.execute("SELECT name FROM sqlite_master WHERE name='workers'").fetchone())
                self.assertEqual(original.execute("SELECT * FROM tasks").fetchall(), [(*row, None) for row in tasks])
                self.assertIsNone(task["box"])
                self.assertEqual(original.execute("SELECT * FROM events").fetchall(), events)
                self.cli("list")
                self.assertEqual(len(self.backups()), 1)

    def test_workers_links_and_history(self):
        self.cli("create", "task", "An investigation")
        self.cli("worker", "attach", "task", "machine/t7", "--role", "investigate", "--name", "Alex",
                 "--session-id", "codex-exact-session", "--worktree", "/tmp/tree's path", "--branch", "topic")
        self.cli("worker", "attach", "task", "t99")
        self.cli("worker", "update", "task", "machine/t7", "--session-id", "claude-session", "--branch", "")
        self.cli("worker", "stop", "task", "machine/t7")
        task = self.cli("show", "task")
        worker = task["workers"][0]
        self.assertEqual(worker["status"], "stopped")
        self.assertEqual(worker["role"], "investigate")
        self.assertEqual(worker["session_id"], "claude-session")
        self.assertIsNone(worker["branch"])
        self.assertEqual(task["state"], "Planned")
        event = task["history"][-1]
        self.assertEqual(event["action"], "worker-stop")
        self.assertEqual(json.loads(event["message"])["before"]["status"], "active")
        self.cli("worker", "attach", "task", "machine/t7")
        self.assertEqual(self.cli("show", "task")["workers"][0]["status"], "active")
        for kind in ("pr", "doc", "issue", "other"):
            self.cli("link", "add", "task", kind, "https://example.org/artifact", "--label", "Résumé")
        self.cli("link", "add", "task", "doc", "https://example.org/artifact", "--label", "Revised")
        self.cli("link", "remove", "task", "pr", "https://example.org/artifact")
        task = self.cli("show", "task")
        self.assertEqual(len(task["links"]), 3)
        self.assertEqual(task["links"][0]["label"], "Revised")
        self.assertEqual(json.loads(task["history"][-1]["message"])["after"], None)
        self.assertEqual(self.cli("list")[0]["workers"], task["workers"])
        self.assertEqual(self.cli("list")[0]["links"], task["links"])
        self.cli("worker", "stop", "task", "t99")
        before = self.cli("show", "task")
        self.cli("worker", "stop", "task", "t99")
        self.cli("link", "remove", "task", "pr", "https://example.org/artifact")
        self.assertEqual(self.cli("show", "task"), before)  # Idempotent no-ops.

    def test_v1_name_migration_and_address_aliases(self):
        for mode in ("DELETE", "WAL"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory(dir=self.temp.name) as directory:
                self.path = Path(directory) / "reports.sqlite3"
                original = self.legacy(mode)
                self.addCleanup(original.close)
                original.execute("""CREATE TABLE workers (
                    task_id TEXT NOT NULL REFERENCES tasks(id), address TEXT NOT NULL,
                    role TEXT, name TEXT, session_id TEXT, worktree TEXT, branch TEXT,
                    status TEXT NOT NULL, PRIMARY KEY(task_id,address))""")
                original.execute("CREATE TABLE links(task_id TEXT,type TEXT,url TEXT,label TEXT,PRIMARY KEY(task_id,type,url))")
                rows = [("old", "t1", "impl", "old-impl", "exact-session", None, None, "active"),
                        ("old", "t2", None, "old-impl", None, "/tmp/tree", "topic", "stopped"),
                        ("old", "t3", "review", None, None, None, None, "active")]
                original.executemany("INSERT INTO workers VALUES (?,?,?,?,?,?,?,?)", rows)
                original.execute("PRAGMA user_version=1")
                original.commit()
                self.parallel([("show", "old")] * 6)
                task = self.cli("show", "old")
                self.assertEqual(len(task["workers"]), 2)
                worker = task["workers"][0]
                self.assertEqual(worker["name"], "old-impl")
                self.assertEqual(worker["session_id"], "exact-session")
                self.assertEqual(worker["worktree"], "/tmp/tree")
                self.assertEqual(worker["branch"], "topic")
                self.assertEqual(len(task["history"]), 1)
                self.assertEqual(len(self.backups()), 1)
                with closing(sqlite3.connect(self.backups()[0])) as backup:
                    self.assertEqual(backup.execute("PRAGMA user_version").fetchone()[0], 1)
                    self.assertEqual(backup.execute("SELECT * FROM workers ORDER BY rowid").fetchall(), rows)
                    self.assertEqual(backup.execute("SELECT * FROM events").fetchall(), original.execute("SELECT * FROM events").fetchall())
                self.cli("worker", "update", "old", "t1", "--role", "verify")
                self.cli("worker", "update", "old", "t2", "--session-id", "next-session")
                self.cli("worker", "attach", "old", "old-impl", "--address", "t4")
                self.cli("worker", "update", "old", "t3", "--name", "old-review")
                self.cli("worker", "update", "old", "t3", "--branch", "review-topic")
                workers = self.cli("show", "old")["workers"]
                named = next(w for w in workers if w["name"] == "old-impl")
                self.assertEqual(named["address"], "t4")
                self.assertEqual(named["role"], "verify")
                self.assertEqual(named["session_id"], "next-session")
                self.assertEqual(len(workers), 2)
                self.assertEqual(original.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(original.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_names_are_identity_and_live_status_is_runtime(self):
        self.cli("create", "task", "Task")
        self.cli("worker", "attach", "task", "t1", "--name", "task-impl", "--session-id", "session")
        self.cli("worker", "stop", "task", "task-impl")
        self.hc([dict(address="t9", name="task-impl", state="live", status="working", labels={})])
        task = self.cli("show", "task")
        self.assertTrue(task["in_flight"])
        self.assertFalse(task["stalled"])
        self.assertEqual(task["workers"][0]["live_status"], "working")
        self.assertEqual(task["workers"][0]["status"], "stopped")
        self.assertEqual(task["workers"][0]["address"], "t9")
        self.assertEqual(task["workers"][0]["session_id"], "session")
        self.cli("worker", "attach", "task", "t9", "--name", "task-impl")
        self.parallel([("worker", "update", "task", "task-impl", "--role", "verify"),
                       ("worker", "update", "task", "t1", "--branch", "topic")])
        self.assertEqual(len(self.cli("show", "task")["workers"]), 1)
        self.hc([dict(address="t9", name="other-impl", state="live", labels={})])
        task = self.cli("show", "task")
        self.assertEqual(task["workers"][0]["live_status"], "stopped")
        self.assertEqual(task["workers"][0]["status"], "active")
        self.assertFalse(task["in_flight"])
        self.assertTrue(task["stalled"])
        self.cli("worker", "attach", "task", "task-review", "--role", "review")
        self.cli("worker", "attach", "task", "t2", "--name", "task-review")
        workers = self.cli("show", "task")["workers"]
        review = next(w for w in workers if w["name"] == "task-review")
        self.assertEqual(review["address"], "t2")
        self.assertEqual(review["role"], "review")
        self.assertEqual(len(workers), 2)

    def test_labeled_unattached_workers_and_filtered_hc(self):
        self.cli("create", "task", "Task")
        self.cli("create", "other", "Other")
        terminals = [dict(address="t1", name="task-impl", state="live", status="working", labels={"task": "task", "role": "impl"}),
                     dict(address="t2", name="custom-name", state="live", status="working", labels={"task": "task", "role": "review"}),
                     dict(address="t3", name="task-gone", state="finished", labels={"task": "task"}),
                     dict(address="t4", name="task-unlabeled", state="live", labels={}),
                     dict(address="t5", state="live", labels={"task": "other"})]
        for omit in (False, True):
            self.hc(terminals, omit_labels=omit)
            task = self.cli("show", "task")
            self.assertEqual([w["name"] for w in task["workers"]], ["task-impl", "custom-name"])
            self.assertTrue(all(w["live_status"] == "working" for w in task["workers"]))
            self.assertTrue(task["in_flight"])
            self.assertFalse(task["stalled"])
            self.assertEqual(self.cli("list")[0]["workers"], task["workers"])
            other = self.cli("show", "other")
            self.assertEqual(other["workers"][0]["address"], "t5")
        self.cli("worker", "attach", "task", "task-impl", "--address", "t1", "--session-id", "session")
        self.assertEqual(len(self.cli("show", "task")["workers"]), 2)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM workers").fetchone()[0], 1)
        self.hc(terminals, omit_labels=True, hide_global_name="task-impl")
        task = self.cli("show", "task")
        self.assertEqual(task["workers"][0]["name"], "task-impl")
        self.assertEqual(task["workers"][0]["live_status"], "working")
        self.assertEqual(task["workers"][0]["session_id"], "session")
        self.assertTrue(task["in_flight"])

    def test_unknown_liveness_and_derived_task_states(self):
        self.cli("create", "task", "Task")
        self.cli("worker", "attach", "task", "task-impl", "--address", "t1")
        for state, command, needs_you, stalled in [
                ("Planned", None, False, True),
                ("Working", "progress", False, True),
                ("Needs you", "blocker", True, False),
                ("Completed", "complete", True, False),
                ("Closed", "close", False, False)]:
            if command:
                self.cli(command, "task", "message")
            task = self.cli("show", "task")
            self.assertEqual(task["state"], state)
            self.assertEqual(task["needs_you"], needs_you)
            self.assertEqual(task["stalled"], stalled)
            self.assertFalse(task["in_flight"])
        self.cli("reopen", "task", "follow up")
        for mode in ("fail", "timeout", "malformed", "bad-shape"):
            self.hc(mode=mode)
            task = self.cli("show", "task")
            self.assertEqual(task["workers"][0]["live_status"], "unknown")
            self.assertIsNone(task["in_flight"])
            self.assertIsNone(task["stalled"])
        self.environment["PATH"] = "/nonexistent"
        self.assertEqual(self.cli("show", "task")["workers"][0]["live_status"], "unknown")
        self.environment["PATH"] = self.temp.name + os.pathsep + os.environ.get("PATH", "")
        self.hc([dict(address="t2", name="other", state="live", labels={})], omit_labels=True, mode="label-fail")
        self.assertIsNone(self.cli("list")[0]["in_flight"])

    def test_rename_trim_history_and_current_title_create_in_every_state(self):
        self.cli("create", "task", "Original", "--box", "Herdr")
        self.cli("worker", "attach", "task", "task-impl", "--address", "t1", "--session-id", "session")
        self.cli("link", "add", "task", "doc", "https://example.org/notes")
        states = [("Planned", None), ("Working", ("progress", "Working")),
                  ("Needs you", ("blocker", "Decision")),
                  ("Waiting", ("wait", "Rollout", "--flag", "release")),
                  ("Completed", ("complete", "Done")), ("Closed", ("close",))]
        for state, action in states:
            with self.subTest(state=state):
                if action:
                    self.cli(action[0], "task", *action[1:])
                before = self.cli("show", "task")
                title = "Renamed " + state + " 'café'"
                self.assertEqual(self.cli("rename", "task", " \t" + title + "\n "), "task")
                after = self.cli("show", "task")
                self.assertEqual(after["id"], "task")
                self.assertEqual(after["title"], title)
                self.assertEqual(after["state"], state)
                excluded = {"title", "history", "latest_report_at", "latest_report_seq"}
                self.assertEqual({k: v for k, v in before.items() if k not in excluded},
                                 {k: v for k, v in after.items() if k not in excluded})
                self.assertEqual(after["history"][-1]["action"], "rename")
                self.assertEqual(json.loads(after["history"][-1]["message"]),
                                 dict(before=dict(title=before["title"]), after=dict(title=title)))
                self.cli("rename", "task", " " + title + " ")
                self.cli("create", "task", title, "--box", "Ignored")
                self.assertEqual(self.cli("show", "task"), after)
                self.cli("create", "task", before["title"], ok=False)
                for empty in ("", " \n\t "):
                    self.cli("rename", "task", empty, ok=False)
                self.cli("rename", "missing", "New title", ok=False)
                self.assertEqual(self.cli("show", "task"), after)
        self.assertEqual(self.cli("list")[0]["title"], title)

    def test_rename_concurrent_history_and_rollback(self):
        self.cli("create", "task", "Original")
        self.parallel([("rename", "task", "Title " + str(i)) for i in range(16)])
        task = self.cli("show", "task")
        events = [json.loads(event["message"]) for event in task["history"] if event["action"] == "rename"]
        self.assertEqual(len(events), 16)
        before = dict(title="Original")
        for event in events:
            self.assertEqual(event["before"], before)
            before = event["after"]
        self.assertEqual(before["title"], task["title"])
        self.parallel([("rename", "task", "Same final title")] * 12)
        task = self.cli("show", "task")
        self.assertEqual(sum(event["action"] == "rename" for event in task["history"]), 17)
        self.assertEqual(task["title"], "Same final title")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TRIGGER fail_history BEFORE INSERT ON events BEGIN SELECT RAISE(ABORT,'test failure'); END")
        self.cli("rename", "task", "Should roll back", ok=False)
        self.assertEqual(self.cli("show", "task"), task)

    def test_existing_states_and_validation(self):
        self.cli("create", "task", "Task")
        self.cli("create", "task", "Task")
        self.cli("progress", "task", "working")
        self.cli("blocker", "task", "need input")
        self.cli("progress", "task", "still working")
        self.assertEqual(self.cli("show", "task")["state"], "Needs you")
        self.cli("resume", "task", "resolved")
        self.cli("complete", "task", "done")
        self.cli("progress", "task", "invalid", ok=False)
        self.cli("worker", "attach", "task", "t1")
        self.assertEqual(self.cli("show", "task")["state"], "Completed")
        self.cli("close", "task")
        self.cli("link", "add", "task", "doc", "https://example.org/review")
        self.assertEqual(self.cli("show", "task")["state"], "Closed")
        self.cli("reopen", "task", "follow up")
        task = self.cli("show", "task")
        self.assertEqual(task["state"], "Working")
        self.assertIsNone(task["blocker"])
        self.assertIsNone(task["result"])
        for command in [("worker", "attach", "missing", "t2"),
                        ("worker", "attach", "task", ""),
                        ("worker", "update", "task", "missing"),
                        ("worker", "update", "task", "t1", "--status", "invalid"),
                        ("link", "add", "task", "invalid", "https://example.org"),
                        ("link", "add", "task", "other", "javascript:alert(1)"),
                        ("link", "add", "task", "other", "https://"),
                        ("create", "task", "Wrong title")]:
            self.cli(*command, ok=False)
        self.assertEqual(self.cli("show", "task"), task)

    def test_metadata_rolls_back_when_history_fails(self):
        self.cli("create", "task", "Task")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TRIGGER fail_history BEFORE INSERT ON events BEGIN SELECT RAISE(ABORT,'test failure'); END")
        self.cli("worker", "attach", "task", "t1", ok=False)
        self.cli("link", "add", "task", "doc", "https://example.org", ok=False)
        self.cli("wait", "task", "waiting", "--until", "2999-12-31", ok=False)
        task = self.cli("show", "task")
        self.assertEqual(task["workers"], [])
        self.assertEqual(task["links"], [])
        self.assertEqual(len(task["history"]), 1)
        self.assertFalse(task["waiting"])
        self.assertEqual(task["wake_conditions"], [])

    def test_idle_workers_and_bucket_precedence(self):
        self.cli("create", "task", "Task")
        self.cli("worker", "attach", "task", "task-impl", "--address", "t1")
        self.cli("worker", "attach", "task", "task-old", "--address", "t0")
        terminal = dict(address="t1", name="task-impl", state="live", status="done", labels={"task": "task"})
        self.hc([terminal])
        task = self.cli("show", "task")
        self.assertEqual(task["workers"][0]["live_status"], "idle")
        self.assertEqual(task["bucket"], "needs_you")
        self.assertTrue(task["needs_you"])
        self.assertFalse(task["in_flight"])
        self.assertFalse(task["stalled"])
        self.assertEqual(task["worker_counts"], dict(working=0, idle=1, stopped=1, unknown=0))
        terminal["status"] = {"state": "blocked"}
        self.hc([terminal])
        self.assertEqual(self.cli("list")[0]["bucket"], "needs_you")
        self.cli("wait", "task", "External review")
        task = self.cli("show", "task")
        self.assertEqual(task["bucket"], "waiting")
        self.assertFalse(task["needs_you"])
        self.assertFalse(task["stalled"])
        terminal["status"] = "working"
        self.hc([terminal])
        self.assertEqual(self.cli("show", "task")["bucket"], "in_flight")
        self.cli("blocker", "task", "Need a decision")
        self.assertEqual(self.cli("show", "task")["bucket"], "needs_you")
        self.cli("complete", "task", "Done")
        self.assertEqual(self.cli("show", "task")["bucket"], "ready_for_review")
        self.cli("reopen", "task", "Follow up")
        terminal.pop("status")
        self.hc([terminal])
        task = self.cli("show", "task")
        self.assertEqual(task["worker_counts"]["unknown"], 1)
        self.assertIsNone(task["in_flight"])
        self.assertEqual(task["bucket"], "stalled")

    def test_closed_tasks_excluded_from_activity_buckets_and_flags(self):
        self.cli("create", "open", "Open task")
        self.cli("create", "closed", "Closed task")
        self.cli("worker", "attach", "closed", "closed-impl", "--address", "t1")
        self.cli("blocker", "closed", "Prior blocker")
        self.cli("close", "closed")
        self.cli("create", "closed-empty", "Closed without workers")
        self.cli("close", "closed-empty")
        terminal = dict(address="t1", name="closed-impl", state="live", labels={"task": "closed"})
        for status, expected in (("working", "working"), ("done", "idle"), (None, "stopped"), ("unavailable", "unknown")):
            with self.subTest(status=status):
                self.hc([] if status is None else [dict(terminal, status=status)],
                        mode="fail" if status == "unavailable" else None)
                listed = self.cli("list")
                closed = self.cli("show", "closed")
                self.assertEqual(closed["workers"][0]["live_status"], expected)
                self.assertEqual(closed["worker_counts"][expected], 1)
                self.assertEqual(closed["blocker"], "Prior blocker")
                for task in [closed, self.cli("show", "closed-empty"), *[t for t in listed if t["state"] == "Closed"]]:
                    self.assertEqual(task["bucket"], "closed")
                    for flag in ("stalled", "needs_you", "in_flight"):
                        self.assertIs(task[flag], False)
                open_counts = {bucket: sum(t["bucket"] == bucket for t in listed)
                               for bucket in ("needs_you", "ready_for_review", "in_flight", "waiting", "stalled")}
                self.assertEqual(open_counts, dict(needs_you=0, ready_for_review=0, in_flight=0, waiting=0, stalled=1))

    def test_wait_roundtrip_and_manual_sweep(self):
        self.cli("create", "task", "Task")
        self.cli("blocker", "task", "Previously needed input")
        self.cli("wait", "task", "Waiting for rollout", "--flag", "release-key", "--flag", "release-key",
                 "--slack", "C123/p1730000123456789")
        task = self.cli("show", "task")
        self.assertEqual(task["state"], "Waiting")
        self.assertTrue(task["waiting"])
        self.assertFalse(task["needs_you"])
        self.assertFalse(task["stalled"])
        self.assertIsNone(task["blocker"])
        self.assertIsNone(task["last_checked_at"])
        self.assertEqual(task["waiting_on"], "Waiting for rollout")
        self.assertEqual(task["wake_conditions"], [dict(type="flag", target="release-key", status="sweep"),
                                                   dict(type="slack", target="C123/p1730000123456789", status="sweep")])
        result = self.cli("check", "--json")
        self.assertEqual([t["id"] for t in result["sweep"]], ["task"])
        self.assertEqual(result["fired"], [])
        self.assertIsNotNone(self.cli("show", "task")["last_checked_at"])
        self.cli("resume", "task", "Rollout happened")
        task = self.cli("show", "task")
        self.assertEqual(task["state"], "Working")
        self.assertFalse(task["waiting"])
        self.assertIsNone(task["waiting_on"])
        self.assertEqual(task["wake_conditions"], [])
        for action, expected in (("progress", "Working"), ("blocker", "Needs you"), ("complete", "Completed")):
            self.cli("wait", "task", "Wait without conditions")
            self.assertEqual(self.cli("check")["sweep"][0]["wake_conditions"], [])
            self.cli(action, "task", "Moved on")
            self.assertEqual(self.cli("show", "task")["state"], expected)
        self.cli("wait", "task", "Wait from Completed")
        self.assertEqual(self.cli("show", "task")["state"], "Waiting")
        self.cli("close", "task")
        self.cli("wait", "task", "Cannot wait from Closed", ok=False)

    def test_date_firing_and_condition_validation(self):
        self.cli("create", "task", "Task")
        self.cli("wait", "task", "Until local midnight", "--until", datetime.now().strftime("%Y-%m-%d"),
                 "--until", "2999-12-31T23:59")
        result = self.cli("check")
        self.assertEqual(len(result["fired"]), 1)
        self.assertIn("reached", result["fired"][0]["reason"])
        task = self.cli("show", "task")
        self.assertEqual(task["state"], "Needs you")
        self.assertEqual(task["bucket"], "needs_you")
        self.assertFalse(task["waiting"])
        self.assertEqual([c["status"] for c in task["wake_conditions"]], ["fired", "pending"])
        self.assertEqual(task["history"][-1]["action"], "wait-ended")
        self.assertEqual(self.cli("check")["fired"], [])
        self.assertEqual(len(self.cli("show", "task")["history"]), len(task["history"]))
        for option, value in (("--until", "2026-02-30"), ("--until", "tomorrow"), ("--until", "2026-01-01T12:30Z"),
                              ("--pr", "0"), ("--pr", "https://evil.example/org/repo/pull/1"),
                              ("--flag", ""), ("--slack", "C1/not-a-thread")):
            self.cli("wait", "task", "Invalid", option, value, ok=False)
        self.assertEqual(self.cli("show", "task"), task)

    def test_pr_baselines_and_activity(self):
        self.cli("create", "task", "Task")
        cases = [dict(state="MERGED"), dict(state="CLOSED"), dict(reviewDecision="APPROVED"),
                 dict(reviews=[dict(id="review-1", state="APPROVED", submittedAt="2026-12-01T00:00:00Z")]),
                 dict(comments=[dict(id="comment-1", createdAt="2026-12-01T00:00:00Z")]),
                 dict(updatedAt="2999-01-01T00:00:00Z")]
        for index, change in enumerate(cases):
            with self.subTest(change=change):
                baseline = self.gh()
                target = ("63950", "owner/repo#63950", "https://github.com/owner/repo/pull/63950")[index % 3]
                self.cli("wait", "task", "PR activity", "--pr", target)
                with closing(sqlite3.connect(self.path)) as db:
                    saved = json.loads(db.execute("SELECT baseline FROM wake_conditions").fetchone()[0])
                self.assertEqual(saved, baseline)
                self.assertEqual(self.cli("check")["fired"], [])
                self.gh(dict(baseline, **change))
                result = self.cli("check", "--json")
                self.assertEqual(len(result["fired"]), 0 if index == 5 else 1)
                self.assertEqual(self.cli("show", "task")["wake_conditions"][0]["target"], "owner/repo#63950")
                self.assertEqual(self.cli("check")["fired"], [])
        self.cli("wait", "task", "Other repository", "--pr", "owner/repo#42")
        self.assertEqual(self.cli("show", "task")["wake_conditions"][0]["target"], "owner/repo#42")
        self.assertEqual(json.loads(self.gh_calls()[-1])[:6], ["pr", "view", "42", "--repo", "owner/repo", "--json"])

    def test_gh_unavailable_and_unknown_baseline(self):
        self.cli("create", "task", "Task")
        for mode in ("fail", "malformed"):
            self.gh(mode=mode)
            self.cli("wait", "task", "PR unavailable", "--pr", "1")
            self.assertEqual(self.cli("check")["fired"], [])
            self.assertEqual(self.cli("show", "task")["wake_conditions"][0]["status"], "unknown")
        self.environment["PATH"] = "/nonexistent"
        self.cli("wait", "task", "No gh", "--pr", "1")
        self.assertEqual(self.cli("check")["fired"], [])
        self.assertEqual(self.cli("show", "task")["wake_conditions"][0]["status"], "unknown")
        self.environment["PATH"] = self.temp.name + os.pathsep + os.environ.get("PATH", "")
        self.gh()
        self.assertEqual(self.cli("check")["fired"], [])  # Establish a baseline, don't invent a change.
        self.assertEqual(self.cli("show", "task")["wake_conditions"][0]["status"], "pending")
        self.gh(dict(self.gh(), reviewDecision="APPROVED"))
        self.assertEqual(len(self.cli("check")["fired"]), 1)
        self.gh()
        self.cli("wait", "task", "Slow GitHub", "--pr", "1")
        self.gh(delay=6)
        self.assertEqual(self.cli("check")["fired"], [])
        self.assertEqual(self.cli("show", "task")["wake_conditions"][0]["status"], "unknown")

    def test_concurrent_checks_and_resume_during_gh(self):
        self.cli("create", "task", "Task")
        self.cli("wait", "task", "Ready", "--until", "2000-01-01", "--pr", "1")
        self.gh(delay=0.5)
        results = self.parallel([("check", "--json")] * 8)
        self.assertEqual(sum(len(result["fired"]) for result in results), 1)
        self.assertEqual(sum(e["action"] == "wait-ended" for e in self.cli("show", "task")["history"]), 1)
        self.gh()
        self.cli("wait", "task", "Pending approval", "--pr", "1")
        self.gh(dict(self.gh(), reviewDecision="APPROVED"), delay=0.5)
        calls = len(self.gh_calls())
        with ThreadPoolExecutor(max_workers=1) as pool:
            check = pool.submit(self.cli, "check")
            self.eventually(lambda: len(self.gh_calls()) > calls)
            self.cli("resume", "task", "Already handled")
            self.assertEqual(check.result()["fired"], [])
        self.assertEqual(self.cli("show", "task")["state"], "Working")
        self.gh()
        self.cli("wait", "task", "Old wait", "--pr", "1")
        self.gh(dict(self.gh(), reviewDecision="APPROVED"), delay=0.5)
        calls = len(self.gh_calls())
        with ThreadPoolExecutor(max_workers=1) as pool:
            check = pool.submit(self.cli, "check")
            self.eventually(lambda: len(self.gh_calls()) > calls)
            self.cli("wait", "task", "Replacement wait", "--until", "2999-12-31")
            self.assertEqual(check.result()["fired"], [])
        self.assertEqual(self.cli("show", "task")["waiting_on"], "Replacement wait")

    def test_wake_history_failure_rolls_back(self):
        self.cli("create", "task", "Task")
        self.cli("wait", "task", "Due", "--until", "2000-01-01")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TRIGGER fail_history BEFORE INSERT ON events BEGIN SELECT RAISE(ABORT,'test failure'); END")
        self.cli("check", ok=False)
        task = self.cli("show", "task")
        self.assertEqual(task["state"], "Waiting")
        self.assertEqual(task["wake_conditions"][0]["status"], "pending")
        self.assertIsNone(task["last_checked_at"])

    def test_opportunistic_check_is_detached_single_flight_and_throttled(self):
        self.cli("create", "task", "Task")
        self.cli("wait", "task", "Ready", "--until", "2000-01-01", "--pr", "1")
        self.auto_check = True
        self.gh(delay=2)
        calls = len(self.gh_calls())
        with open(str(self.path) + ".check.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.cli("list")
            self.assertEqual(len(self.gh_calls()), calls)
        start = time.monotonic()
        self.cli("list")
        self.assertLess(time.monotonic() - start, 1.5)
        self.eventually(lambda: len(self.gh_calls()) > calls)
        self.assertTrue(self.cli("check")["busy"])
        self.parallel([("list",)] * 8)
        self.eventually(lambda: self.cli("show", "task")["state"] == "Needs you")
        self.assertEqual(len(self.gh_calls()), calls + 1)
        self.gh()
        self.cli("wait", "task", "Future", "--pr", "1")
        calls = len(self.gh_calls())
        self.cli("list")
        self.assertEqual(len(self.gh_calls()), calls)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE report_checks SET last_started=?", (time.time() - 901,))
        self.cli("list")
        self.eventually(lambda: len(self.gh_calls()) > calls)
        self.eventually(lambda: self.cli("show", "task")["last_checked_at"] is not None)

    def test_v2_wait_migration_backup(self):
        for mode in ("DELETE", "WAL"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory(dir=self.temp.name) as directory:
                self.path = Path(directory) / "reports.sqlite3"
                self.cli("create", "task", "Task")
                self.cli("worker", "attach", "task", "task-impl", "--address", "t1")
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute("PRAGMA journal_mode=" + mode)
                    for table in ("wake_conditions", "waits", "report_checks", "boxes", "recurrences"):
                        db.execute("DROP TABLE " + table)
                    db.execute("ALTER TABLE tasks DROP COLUMN box")
                    db.execute("PRAGMA user_version=2")
                    original = {table: db.execute("SELECT * FROM " + table).fetchall()
                                for table in ("tasks", "events", "workers", "worker_addresses", "links")}
                self.parallel([("show", "task")] * 6)
                self.assertEqual(len(self.backups()), 1)
                with closing(sqlite3.connect(self.backups()[0])) as backup, closing(sqlite3.connect(self.path)) as db:
                    self.assertEqual(backup.execute("PRAGMA user_version").fetchone()[0], 2)
                    self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 10)
                    for table, rows in original.items():
                        self.assertEqual(backup.execute("SELECT * FROM " + table).fetchall(), rows)
                        expected = [(*row, None) for row in rows] if table == "tasks" else rows
                        self.assertEqual(db.execute("SELECT * FROM " + table).fetchall(), expected)
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_boxes_set_change_clear_and_recency(self):
        self.cli("create", "plain", "Unassigned task")
        self.cli("create", "task", "Task", "--box", "  Design  ")
        task = self.cli("show", "task")
        self.assertEqual(task["box"], "Design")
        self.assertEqual(task["history"][-1]["action"], "box")
        self.assertEqual(json.loads(task["history"][-1]["message"]), dict(before=dict(box=None), after=dict(box="Design")))
        self.assertEqual(task["latest_report_seq"], task["history"][-1]["seq"])
        self.assertEqual(task["latest_report_at"], task["history"][-1]["at"])
        self.cli("box", "task", "design")
        self.cli("create", "task", "Task", "--box", "Herdr")
        self.assertEqual(self.cli("show", "task"), task)
        self.cli("wait", "task", "Dependency", "--flag", "release")
        conditions = self.cli("show", "task")["wake_conditions"]
        self.cli("box", "task", " Herdr ")
        task = self.cli("show", "task")
        self.assertEqual(task["box"], "Herdr")
        self.assertEqual(task["state"], "Waiting")
        self.assertEqual(task["wake_conditions"], conditions)
        self.assertEqual(json.loads(task["history"][-1]["message"]), dict(before=dict(box="Design"), after=dict(box="Herdr")))
        self.cli("box", "task", "")
        cleared = self.cli("show", "task")
        self.assertIsNone(cleared["box"])
        self.assertEqual(json.loads(cleared["history"][-1]["message"]), dict(before=dict(box="Herdr"), after=dict(box=None)))
        self.cli("box", "task", "   ")
        self.assertEqual(self.cli("show", "task"), cleared)
        self.cli("close", "task")
        self.cli("box", "task", "Backend")
        self.assertEqual(self.cli("show", "task")["state"], "Closed")
        listed = {item["id"]: item for item in self.cli("list")}
        self.assertIsNone(listed["plain"]["box"])
        self.assertEqual(listed["task"]["box"], "Backend")
        self.assertEqual(listed["task"]["latest_report_seq"], self.cli("show", "task")["latest_report_seq"])
        self.cli("box", "missing", "Design", ok=False)
        self.cli("create", "empty", "Empty box", "--box", " ")
        self.assertIsNone(self.cli("show", "empty")["box"])

    def test_box_first_casing_and_unicode_casefold(self):
        self.cli("create", "first", "First", "--box", "  Straße  ")
        self.cli("box", "first", "")
        self.cli("create", "second", "Second", "--box", "STRASSE")
        self.assertEqual(self.cli("show", "second")["box"], "Straße")
        self.cli("box", "first", "strasse")
        before = self.cli("show", "first")
        self.cli("box", "first", "STRAẞE")
        self.assertEqual(self.cli("show", "first"), before)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT box_key,name FROM boxes").fetchall(), [("strasse", "Straße")])

    def test_boxes_concurrent_canonicalization_and_history(self):
        self.cli("create", "task", "Task")
        variants = ("Design", "design", "DESIGN", "dEsIgN")
        self.parallel([("create", "box-" + str(i), "Task " + str(i), "--box", variants[i % 4]) for i in range(16)])
        tasks = self.cli("list")
        canonical = {item["box"] for item in tasks if item["id"].startswith("box-")}
        self.assertEqual(len(canonical), 1)
        self.assertIn(next(iter(canonical)), variants)
        self.parallel([("box", "task", "Area " + str(i)) for i in range(12)])
        task = self.cli("show", "task")
        events = [json.loads(e["message"]) for e in task["history"] if e["action"] == "box"]
        self.assertEqual(len(events), 12)
        before = dict(box=None)
        for event in events:
            self.assertEqual(event["before"], before)
            before = event["after"]
        self.assertEqual(before["box"], task["box"])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM boxes WHERE box_key='design'").fetchone()[0], 1)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_box_history_failure_rolls_back(self):
        self.cli("create", "task", "Task")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TRIGGER fail_history BEFORE INSERT ON events BEGIN SELECT RAISE(ABORT,'test failure'); END")
        self.cli("box", "task", "Design", ok=False)
        self.cli("create", "new", "New", "--box", "Herdr", ok=False)
        self.assertIsNone(self.cli("show", "task")["box"])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM boxes").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone()[0], 1)

    def test_v3_box_migration_backup(self):
        for mode in ("DELETE", "WAL"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory(dir=self.temp.name) as directory:
                self.path = Path(directory) / "reports.sqlite3"
                self.cli("create", "task", "Task")
                self.cli("worker", "attach", "task", "task-impl", "--address", "t1")
                self.cli("wait", "task", "Waiting for rollout", "--flag", "release")
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute("PRAGMA journal_mode=" + mode)
                    db.execute("DROP TABLE boxes")
                    db.execute("DROP TABLE recurrences")
                    db.execute("ALTER TABLE tasks DROP COLUMN box")
                    db.execute("PRAGMA user_version=3")
                    tables = ("tasks", "events", "workers", "worker_addresses", "links", "waits", "wake_conditions", "report_checks")
                    original = {table: db.execute("SELECT * FROM " + table).fetchall() for table in tables}
                self.parallel([("show", "task")] * 6)
                self.assertEqual(len(self.backups()), 1)
                with closing(sqlite3.connect(self.backups()[0])) as backup, closing(sqlite3.connect(self.path)) as db:
                    self.assertEqual(backup.execute("PRAGMA user_version").fetchone()[0], 3)
                    self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 10)
                    for table, rows in original.items():
                        self.assertEqual(backup.execute("SELECT * FROM " + table).fetchall(), rows)
                        expected = [(*row, None) for row in rows] if table == "tasks" else rows
                        self.assertEqual(db.execute("SELECT * FROM " + table).fetchall(), expected)
                    self.assertEqual(db.execute("SELECT * FROM boxes").fetchall(), [])
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                    self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertIsNone(self.cli("show", "task")["box"])

    def force_recurring_due(self, task_id="task"):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE recurrences SET next_at='2000-01-01T00:00:00+00:00',last_fired_at=NULL WHERE task_id=?", (task_id,))

    def test_recurring_wait_fire_rearm_complete_and_cancel(self):
        self.environment["TZ"] = "America/Los_Angeles"
        self.cli("create", "task", "Daily reminder")
        self.cli("wait", "task", "Daily follow-up", "--every", "daily", "--at", "09:00")
        task = self.cli("show", "task")
        rule = task["recurrence"]
        self.assertEqual(rule["every"], "daily")
        self.assertEqual(rule["at"], "09:00")
        self.assertEqual(rule["timezone"], "America/Los_Angeles")
        self.assertEqual(task["wake_conditions"], [dict(type="every", target="daily", status="pending", next_at=rule["next_at"])])
        self.assertEqual(self.cli("check")["sweep"], [])
        self.cli("wait", "task", "Daily follow-up")
        self.assertEqual(self.cli("show", "task")["recurrence"]["next_at"], rule["next_at"])
        self.force_recurring_due()
        results = self.parallel([("check",)] * 8)
        self.assertEqual(sum(len(result["fired"]) for result in results), 1)
        task = self.cli("show", "task")
        self.assertEqual(task["state"], "Needs you")
        self.assertFalse(task["waiting"])
        self.assertEqual(task["wake_conditions"][0]["status"], "fired")
        self.assertIsNotNone(task["recurrence"]["last_fired_at"])
        self.assertEqual(self.cli("check")["fired"], [])
        self.cli("wait", "task", "Daily follow-up")
        self.assertGreater(datetime.fromisoformat(self.cli("show", "task")["recurrence"]["next_at"]), datetime.now(timezone.utc))
        self.force_recurring_due()
        self.cli("check")
        self.cli("complete", "task", "Today's reminder handled")
        task = self.cli("show", "task")
        self.assertEqual(task["state"], "Waiting")
        self.assertEqual(task["result"], "Today's reminder handled")
        self.assertEqual(task["waiting_on"], "Daily follow-up")
        self.assertEqual(task["wake_conditions"][0]["status"], "pending")
        next_at = task["recurrence"]["next_at"]
        self.parallel([("complete", "task", "Handled")] * 4)
        self.assertEqual(self.cli("show", "task")["recurrence"]["next_at"], next_at)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM recurrences").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM waits").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM wake_conditions").fetchone()[0], 0)
        self.cli("wait", "task", "One-time rollout", "--no-repeat", "--flag", "release")
        self.assertIsNone(self.cli("show", "task")["recurrence"])
        self.assertEqual([item["id"] for item in self.cli("check")["sweep"]], ["task"])
        self.cli("wait", "task", "Weekly", "--every", "weekly")
        self.assertEqual(self.cli("show", "task")["recurrence"]["at"], "09:00")
        self.cli("close", "task")
        self.assertIsNone(self.cli("show", "task")["recurrence"])
        self.assertEqual(self.cli("check")["fired"], [])

    def test_recurring_weekly_and_oneoff_wake(self):
        self.environment["TZ"] = "UTC"
        self.cli("create", "task", "Weekly reminder")
        self.cli("wait", "task", "Weekly check-in", "--every", "weekly", "--until", "2000-01-01")
        rule = self.cli("show", "task")["recurrence"]
        self.assertEqual(rule["weekday"], datetime.now(timezone.utc).weekday())
        self.assertEqual(datetime.fromisoformat(rule["next_at"]).weekday(), rule["weekday"])
        self.assertEqual(len(self.cli("check")["fired"]), 1)
        self.assertIsNone(self.cli("show", "task")["recurrence"]["last_fired_at"])
        self.cli("complete", "task", "Checked")
        task = self.cli("show", "task")
        self.assertEqual(task["recurrence"]["next_at"], rule["next_at"])
        self.assertEqual(len(task["wake_conditions"]), 1)
        self.assertEqual(task["wake_conditions"][0]["type"], "every")
        self.assertEqual(self.cli("check")["fired"], [])
        task = self.cli("show", "task")
        for args in (("--at", "09:00"), ("--every", "daily", "--at", "24:00"),
                     ("--every", "hourly"), ("--every", "weekly", "--no-repeat")):
            self.cli("wait", "task", "Invalid", *args, ok=False)
        self.assertEqual(self.cli("show", "task"), task)

    def test_recurring_history_rollback(self):
        self.cli("create", "task", "Reminder")
        self.cli("wait", "task", "Daily", "--every", "daily")
        self.force_recurring_due()
        before = self.cli("show", "task")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TRIGGER fail_history BEFORE INSERT ON events BEGIN SELECT RAISE(ABORT,'test failure'); END")
        self.cli("check", ok=False)
        self.assertEqual(self.cli("show", "task"), before)
        self.cli("complete", "task", "Handled", ok=False)
        self.assertEqual(self.cli("show", "task"), before)

    def test_recurring_local_time_and_dst(self):
        rule = dict(frequency="daily", at="09:00", weekday=6, timezone="America/Los_Angeles")
        cases = [
            ("2026-03-07T17:00:00+00:00", "2026-03-08T16:00:00+00:00", 23),
            ("2026-10-31T16:00:00+00:00", "2026-11-01T17:00:00+00:00", 25)]
        for after, expected, hours in cases:
            result = REPORT_MODULE.next_occurrence(rule, datetime.fromisoformat(after))
            self.assertEqual(result, datetime.fromisoformat(expected))
            self.assertEqual(result - datetime.fromisoformat(after), timedelta(hours=hours))
            self.assertEqual(result.astimezone(REPORT_MODULE.recurrence_zone(rule["timezone"])).hour, 9)
        spring = REPORT_MODULE.next_occurrence(dict(rule, at="02:30"), datetime.fromisoformat("2026-03-07T10:30:00+00:00"))
        self.assertEqual(spring.isoformat(), "2026-03-08T10:00:00+00:00")  # 03:00 local, first valid minute.
        fall_rule = dict(rule, at="01:30")
        self.assertEqual(REPORT_MODULE.next_occurrence(fall_rule, datetime.fromisoformat("2026-10-31T08:30:00+00:00")).isoformat(), "2026-11-01T08:30:00+00:00")
        for after in ("2026-11-01T08:45:00+00:00", "2026-11-01T09:15:00+00:00"):
            self.assertEqual(REPORT_MODULE.next_occurrence(fall_rule, datetime.fromisoformat(after)).isoformat(), "2026-11-02T09:30:00+00:00")
        weekly = dict(rule, frequency="weekly")
        for after, expected, hours in (("2026-03-01T17:00:00+00:00", "2026-03-08T16:00:00+00:00", 167),
                                       ("2026-10-25T16:00:00+00:00", "2026-11-01T17:00:00+00:00", 169)):
            result = REPORT_MODULE.next_occurrence(weekly, datetime.fromisoformat(after))
            self.assertEqual(result.isoformat(), expected)
            self.assertEqual(result - datetime.fromisoformat(after), timedelta(hours=hours))
        self.assertEqual(REPORT_MODULE.next_occurrence(weekly, datetime.fromisoformat("2026-03-04T12:00:00+00:00")).isoformat(), "2026-03-08T16:00:00+00:00")
        with patch.dict(os.environ, {"TZ": "America/New_York"}):
            self.assertEqual(REPORT_MODULE.local_zone_name(), "America/New_York")
            ny_rule = dict(rule, timezone=REPORT_MODULE.local_zone_name())
            self.assertEqual(REPORT_MODULE.next_occurrence(ny_rule, datetime.fromisoformat("2026-01-01T14:00:00+00:00")).isoformat(), "2026-01-02T14:00:00+00:00")

    def test_v4_recurring_migration_backup(self):
        for mode in ("DELETE", "WAL"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory(dir=self.temp.name) as directory:
                self.path = Path(directory) / "reports.sqlite3"
                self.cli("create", "task", "Task", "--box", "Herdr")
                self.cli("wait", "task", "Rollout", "--flag", "release")
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute("PRAGMA journal_mode=" + mode)
                    db.execute("DROP TABLE recurrences")
                    db.execute("PRAGMA user_version=4")
                    tables = ("tasks", "events", "workers", "worker_addresses", "links", "waits", "wake_conditions", "report_checks", "boxes")
                    original = {table: db.execute("SELECT * FROM " + table).fetchall() for table in tables}
                self.parallel([("show", "task")] * 6)
                self.assertEqual(len(self.backups()), 1)
                with closing(sqlite3.connect(self.backups()[0])) as backup, closing(sqlite3.connect(self.path)) as db:
                    self.assertEqual(backup.execute("PRAGMA user_version").fetchone()[0], 4)
                    self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 10)
                    for table, rows in original.items():
                        self.assertEqual(backup.execute("SELECT * FROM " + table).fetchall(), rows)
                        self.assertEqual(db.execute("SELECT * FROM " + table).fetchall(), rows)
                    self.assertEqual(db.execute("SELECT * FROM recurrences").fetchall(), [])
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                    self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_concurrent_migration_and_writes(self):
        original = self.legacy()
        original.close()
        commands = [("progress", "old", "writer " + str(i)) for i in range(12)]
        commands += [("worker", "attach", "old", "machine/t" + str(i)) for i in range(12)]
        commands += [("link", "add", "old", "other", "https://example.org/" + str(i)) for i in range(12)]
        def legacy_writer():
            with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("UPDATE tasks SET progress=? WHERE id=?", ("old reporter", "old"))
                db.execute("INSERT INTO events(task_id,action,message) VALUES (?,?,?)",
                           ("old", "progress", "old reporter"))

        with ThreadPoolExecutor(max_workers=2) as pool:
            old_writer = pool.submit(legacy_writer)
            new_writers = pool.submit(self.parallel, commands)
            old_writer.result()
            new_writers.result()
        task = self.cli("show", "old")
        self.assertEqual(task["state"], "Needs you")
        self.assertEqual(len(task["workers"]), 12)
        self.assertEqual(len(task["links"]), 12)
        self.assertEqual(len(task["history"]), 38)
        self.assertTrue(any(event["message"] == "old reporter" for event in task["history"]))
        self.assertEqual(len(self.backups()), 1)
        self.parallel([("worker", "update", "old", "machine/t0", "--role", "review"),
                       ("worker", "update", "old", "machine/t0", "--session-id", "session")])
        worker = next(worker for worker in self.cli("show", "old")["workers"] if worker["address"] == "machine/t0")
        self.assertEqual(worker["role"], "review")
        self.assertEqual(worker["session_id"], "session")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_live_snapshot(self):
        if not SOURCE:
            self.skipTest("Supply --source to exercise a temporary copy of the live store")
        with closing(sqlite3.connect(Path(SOURCE).resolve().as_uri() + "?mode=ro", uri=True)) as source:
            with closing(sqlite3.connect(self.path)) as target:
                source.backup(target)
                tasks = target.execute("SELECT * FROM tasks ORDER BY rowid").fetchall()
                if "box" not in {row[1] for row in target.execute("PRAGMA table_info(tasks)")}:
                    tasks = [(*row, None) for row in tasks]
                events = target.execute("SELECT * FROM events ORDER BY seq").fetchall()
        listed = self.cli("list")
        self.assertEqual(len(listed), len(tasks))
        for task in listed:
            self.assertIn("workers", task)
            self.assertIn("links", task)
            self.assertIn("box", task)
            self.cli("show", task["id"])
        self.cli("create", "isolated-check", "Isolated verification")
        self.parallel([("worker", "attach", "isolated-check", "test/t" + str(i)) for i in range(16)]
                      + [("link", "add", "isolated-check", "doc", "https://example.org/" + str(i)) for i in range(16)]
                      + [("progress", "isolated-check", "progress " + str(i)) for i in range(16)])
        task = self.cli("show", "isolated-check")
        self.assertEqual(len(task["history"]), 49)
        self.assertEqual(len(task["workers"]), 16)
        self.assertEqual(len(task["links"]), 16)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT * FROM tasks WHERE id!='isolated-check' ORDER BY rowid").fetchall(), tasks)
            self.assertEqual(db.execute("SELECT * FROM events ORDER BY seq LIMIT ?", (len(events),)).fetchall(), events)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source")
    args, remaining = parser.parse_known_args()
    SOURCE = args.source
    unittest.main(argv=[sys.argv[0], *remaining])
