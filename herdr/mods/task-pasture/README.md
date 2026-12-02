# Task pasture reporter

Existing task commands and state names remain supported; `Waiting` is added.
`show ID` and `list`
return JSON with `workers` and `links` arrays, including empty arrays. A task
has no single owner and needs no PR or development workflow.

Rename a task without changing its stable ID:

```sh
./report rename task-id "Investigate the migration rollout"
```

The new title is trimmed; empty/whitespace-only titles are rejected.
Renaming works in any state, including Waiting, Completed, and Closed,
while preserving state, box, workers, links, and wake/recurrence metadata.
Each actual change records a `rename` history event containing
`{"before":{"title":"Old title"},"after":{"title":"New title"}}`.
Repeating the same trimmed title adds no event. Title updates and history
use the same write transaction, so concurrent renames retain a coherent
before/after chain and failures roll back both.

`create` with an existing ID compares its title argument exactly against
the **current** stored title, including any rename. After renaming, use
the new trimmed title for an idempotent `create`; the old title is rejected.
`create` never silently renames an existing task or reassigns its box.

Tasks have an optional product-area `box`, such as `Backend`, `Design`,
or `Herdr`. `list` and `show` always include `box`, with `null` when unset;
UIs display null as **Inbox**. The reporter never infers or assigns a box.

```sh
./report create task-id "Investigate a migration" --box Backend
./report box task-id Design
./report box task-id ""  # clear to Inbox
```

Box names are trimmed and compared using Unicode case folding. The first
spelling is retained globally: if `Design` was seen first, later `design` or
`DESIGN` assignments store `Design`. First-seen casing remains registered even
after every task leaves that box. Empty or whitespace-only names mean null.
`create --box` applies only on initial creation; repeating an existing
ID/title does not reassign its box. Use `box` to change it in any task state.
Each actual assignment or clear records a `box` history event with
`{"before":{"box":null},"after":{"box":"Design"}}` (including an initial
non-null box at creation). Case-only/repeated assignments are no-ops.
Box changes preserve task state, wait conditions, and other metadata.

`list` and `show` also include `latest_report_seq` and `latest_report_at`,
the latest history event's sequence and UTC timestamp (the same SQLite
`YYYY-MM-DD HH:MM:SS` format as `history.at`). Both are null without history.
Sort by descending `latest_report_seq` for latest-report-first ordering,
including multiple reports within the same second. These fields and task
metadata are read in the same snapshot.

```sh
hc label task-id-impl task=task-id role=impl
./report worker attach task-id task-id-impl --address machine/t7 --role impl \
  --session-id exact-codex-or-claude-session --worktree /path/to/tree --branch topic
./report worker update task-id task-id-impl --session-id replacement-session
./report worker stop task-id task-id-impl
./report link add task-id doc https://example.org/notes --label "Investigation notes"
./report link remove task-id doc https://example.org/notes
```

Workers are identified by task and **hc name**, conventionally
`<task-id>-<role>`. Terminal address and exact resumable session ID are
metadata. Attaching the same name at another address updates one worker.
Attach creates or updates metadata; update requires an existing worker.
Optional fields are `--address`, `--role`, `--name`, `--session-id`,
`--worktree`, and `--branch`. Omitted fields are preserved; an empty string
clears an optional field (a worker must retain a name or legacy address).

The original `worker attach task-id machine/t7 --name task-id-impl` syntax,
address-only attachments, and update/stop by previously attached address
remain supported. Old unnamed workers keep their address identity until
named; `worker update task-id machine/t7 --name task-id-impl` promotes them
while preserving address aliases. Prefer names for new attachments.
The existing `status` field, `worker stop`, and `worker update --status
active|stopped` remain compatible manual metadata/history; they do not
determine whether the worker is running.

`list` and `show` add these runtime fields without changing task states:

| Field | Meaning |
| --- | --- |
| Worker `live_status` | `working`, `idle`, `stopped`, or `unknown`, derived from hc agent status |
| Task `needs_you` | Pending PR events, active blocker, `Completed` awaiting review, or only idle remaining workers on an active task; false when `Waiting` or `Closed` |
| Task `in_flight` | At least one worker actually working; `null` when this cannot be established; always false when `Closed` |
| Task `stalled` | `Planned` or `Working` without working or idle-review workers; `null` for those states when activity is unknown; false in other states |
| Task `worker_counts` | Counts with keys `working`, `idle`, `stopped`, `unknown` |
| Task `bucket` | Authoritative grouping described below; both UIs render this directly |
| Task `waiting` | Whether state is `Waiting` |
| Task `waiting_on` | Wait description, or `null` |
| Task `wake_conditions` | Array of `{type, target, status}`; empty when no conditions |
| Task `last_checked_at` | UTC ISO timestamp of the last check of this wait, or `null` |
| Task `recurrence` | Persistent daily/weekly schedule details, or `null` |

The single bucket precedence is:

1. `closed`: state `Closed`, regardless of workers or retained blocker.
2. `needs_you`: pending PR events, active blocker (including an ended wait), or idle workers
   awaiting review on a non-Completed active task. `Waiting` and `Closed`
   suppress this bucket; stopped historical workers do not prevent idle review.
3. `ready_for_review`: state `Completed`.
4. `in_flight`: at least one worker is working.
5. `waiting`: state `Waiting`.
6. `stalled`: otherwise, including unknown activity.

Both the pasture and ongoing-tasks panel must render `bucket` directly
instead of deriving groups independently. Continue excluding `Closed` tasks
from open views and all open bucket counts. Closed tasks always have
`stalled: false`, `needs_you: false`, and `in_flight: false`, even with working
workers or unavailable hc. Worker details and `worker_counts` remain accurate
for historical detail views and do not count the task in an active bucket.
For compatibility, `needs_you` is also true for `Completed`
tasks, while their bucket is `ready_for_review`. Unknown activity can have
bucket `stalled` with `stalled: null`; this does not claim workers are stopped.

The reporter runs `hc ls --json` and matches **name**, so reusing a terminal
address for another named worker cannot revive the old worker. Only unnamed
legacy rows fall back to address matching. A live terminal whose hc agent
status is `working` has `live_status: "working"`. Live terminals reporting
`done`, `idle`, `blocked`, or waiting for input have `live_status: "idle"`;
they do not count as in flight. Missing/unrecognized agent status is unknown.
A terminal absent from an available hc inventory is stopped.
Live terminals labeled `task=<task-id>` appear in `workers` even without
manual attachment; metadata-only attachments remain visible when stopped.
When hc omits labels from summaries, the reporter also queries
`hc ls --json --label task=<task-id>`. Runtime addresses appear in the output;
runtime discovery never writes workers or history to the database.
If hc is missing, fails, times out (three seconds per query), or returns
invalid JSON, liveness is unknown. A failed label query also leaves task
liveness unknown unless a working worker is already confirmed.

Example `list` entry (all original fields retained):

```json
{"id":"task-id","title":"An investigation","state":"Working","progress":"Checking results","blocker":null,"result":null,"workers":[{"address":"t7","role":"impl","name":"task-id-impl","session_id":"exact-session","worktree":null,"branch":null,"status":"stopped","live_status":"working"}],"links":[],"needs_you":false,"in_flight":true,"stalled":false,"bucket":"in_flight","worker_counts":{"working":1,"idle":0,"stopped":0,"unknown":0},"waiting":false,"waiting_on":null,"wake_conditions":[],"last_checked_at":null}
```

Put any non-Closed task into Waiting, including a Completed task:

```sh
./report wait task-id "Waiting for PR review or Thursday" \
  --pr 63950 --until 2026-12-03T09:00
./report wait task-id "Waiting for rollout and a discussion" \
  --flag release-rollout --slack C123/p1730000123456789
./report wait task-id "Waiting on a person"
./report check --json
./report resume task-id "Dependency resolved"
```

Conditions are repeatable and **any** firing condition ends the wait.
Duplicate conditions are stored once. `--until YYYY-MM-DD[THH:MM]` uses
local time; a date alone means local midnight. `--pr` accepts a positive
number (defaults to `owner/repo`), `owner/repo#number`, or a GitHub PR
URL. The reporter stores the PR's state, `updatedAt`, review decision,
reviews and comments as a baseline. Checks use `gh pr view --json` with a
five-second timeout per unique PR. Merged/closed PRs, changed review
decisions, and new reviews/comments end the wait; an `updatedAt` change
alone does not. Missing/failed/malformed/timed-out gh leaves that condition
`unknown`. When the initial baseline was unavailable, the first successful
check establishes it without inventing a decision change; timestamped new
reviews/comments since the wait started can still fire.

`--flag` keys and `--slack CHANNEL/pTIMESTAMP` references are recorded for
the daily AI sweep with status `sweep`. No LaunchDarkly or Slack API is
called. `check` prints JSON with `fired` (`[{id, reason}]`), `sweep`
(`[{id, waiting_on, wake_conditions}]`), `busy`, and `last_checked_at`.
`--json` is explicit but optional. The sweep queue includes Waiting tasks
whose conditions are only flags/Slack references, or that have no conditions.
A busy concurrent check returns `busy: true` and empty result arrays.

A fired condition atomically moves the task to `Needs you`, sets blocker
text such as `Waiting ended: #63950 approved`, and records one `wait-ended`
history event. Rechecking does not repeat the transition. The wait metadata
and condition statuses remain visible for review. `progress`, `resume`,
`blocker`, `complete`, `close`, or `reopen` clears that metadata; `resume`
returns to `Working`. Starting another wait replaces conditions and records
a new baseline. Waiting clears any prior blocker/result, never counts as
stalled or needs-you, and still reports actual worker activity separately.

`list` opportunistically starts a detached check when the previous check
started more than 15 minutes ago. A per-database `.check.lock` and SQLite
timestamp provide single-flight scheduling across concurrent list/check
commands. The lock is inherited by the detached child, with no waiting on
network requests in `list`. The current list may show the previous snapshot;
the next refresh sees the outcome. No launchd or cron jobs are installed.
PR calls run outside SQLite transactions; a wait generation check prevents
a slow result from waking a task that was resumed or given a replacement wait.

Recurring reminders use the same check and Waiting workflow:

```sh
./report wait daily-review "Review the daily queue" --every daily --at 09:00
./report wait weekly-review "Review the weekly queue" --every weekly
./report complete daily-review "Today's review is done"
./report wait daily-review "Pause until tomorrow"  # keeps its daily schedule
./report wait daily-review "One-time dependency" --no-repeat --flag rollout
```

`--at HH:MM` defaults to `09:00` and requires `--every`. Daily reminders
use that local wall-clock time each day. Weekly reminders use the weekday
on which they were first configured (Monday is 0 in JSON). The first
occurrence is the next strictly future matching time, possibly today.
The local timezone is captured at configuration from `TZ` or the system
timezone, and retained when re-parking. Calendar dates are used instead of
adding 24/168 UTC hours, so a 09:00 reminder stays at 09:00 across DST.
For a nonexistent spring-forward time, use the first valid local minute;
for an ambiguous fall-back time, use the first occurrence, once that date.

Firing moves a recurring task from Waiting to Needs you once. It stays
awake until handled, so missed occurrences never stack. Parking it again
without `--every` retains the schedule. `complete` on a recurring task
records the completion message/result and automatically returns it to
Waiting for its next occurrence, recording `wait-rearm`. A future pending
occurrence is preserved; a fired or overdue one advances directly to the
next future matching date. Re-parking/repeated completion never adds a
second schedule or wait row. Completion re-arms only the recurring
condition, removing one-off conditions that could immediately wake it again.
`resume`, `progress`, and `blocker` retain the recurring rule while the task
is active; checks only fire it when the task is Waiting. `--no-repeat`
removes the recurring rule when parking, and `close` cancels it entirely.

`list` and `show` expose `recurrence` as
`{every, at, weekday, timezone, next_at, last_fired_at}`. `next_at` and
`last_fired_at` are UTC ISO timestamps; the latter is null before first fire.
While a recurring wait is present, its `wake_conditions` also includes
`{"type":"every","target":"daily","status":"pending","next_at":"..."}`
(or `weekly`/`fired`). An awake reminder retains its fired occurrence until
re-parking/completion schedules the next one. Recurring waits are cheap
conditions and are excluded from the manual-only daily AI sweep queue.

Link types are `pr`, `doc`, `issue`, and `other`, with HTTP(S) URLs. Links
are keyed by task, type, and URL. Adding an existing link with `--label`
updates its label; omit the flag to preserve it, or pass an empty string
to clear it. Remove is safe to repeat.

Metadata may be maintained in any task state without changing that state.
Each actual change records a history event (`worker-attach`, `worker-update`,
`worker-stop`, `link-add`, `link-remove`) whose message is JSON containing
`before` and `after` snapshots. Repeated operations that change nothing add
no event. All writes, including event inserts, use `BEGIN IMMEDIATE`.

On first use of an existing version-zero through version-nine database, the
reporter makes a consistent SQLite backup beside it
(`reports.sqlite3.backup-*`) before migrating to version ten. The migration
holds the writer reservation, rechecks the version after locking, and
preserves tasks, links, and history. Named address-keyed rows become one
worker per hc name, retaining all former addresses as command aliases.
Version three adds structured `waits`/`wake_conditions` and check timestamps;
the version-two worker tables are preserved unchanged.
Version four adds a nullable `tasks.box` column and a persistent canonical
box-name registry. Existing tasks receive null, with all prior data intact.
Version five adds one optional structured recurrence row per task, without
changing existing tables or assigning schedules to existing tasks.
Versions six and seven add PR watch baselines, task event history/pending events,
a single configured fallback coordinator, and a global delivery outbox. Version
seven imports delivered v6 events as already sent, preventing replay.
Version eight records draft transitions. Version nine adds durable retry counts,
attempt leases, and one coordinator fallback to the delivery outbox. Version ten
adds the blocker notification outbox and baselines existing Needs-you blockers.
For duplicate names, the latest non-null metadata and latest manual status
win; the backup preserves every original row. Unnamed rows remain usable.
Concurrent reporters wait using the existing 15-second SQLite timeout.
`list` and `show` read metadata/history in one snapshot transaction, then
release the database before querying hc.

Run `python3 test_report.py --source ~/.config/herdr-app/data/task-pasture/reports.sqlite3 -v`
to check version-zero through version-four migrations and backups (including WAL),
name identity and address aliases, runtime discovery and unknown liveness,
derived flags and bucket precedence, Waiting transitions, date/PR checks,
unknown gh, detached scheduling/locks, validation, history rollback,
box creation/change/clear, Unicode case folding, recency, existing commands,
renaming/idempotent creates in every state and concurrent rename history,
daily/weekly local-time recurrence and DST gaps/folds, re-parking/completion,
and concurrent CLI writes/canonicalization. Tests use temporary fake hc
and gh executables. The source
database is read only; tests mutate temporary `--db` copies.
`herdr-app check .` checks the mod.


## PR listener

Every linked PR on a task other than Completed/Closed is watched by default,
including Working, Planned, Needs you, and Waiting tasks. Draft PRs create no new
CI/comment/review events or notifications. Prior superseded CI can still clear
with a history entry, as described below.
An internal draft marker tracks the transition back to ready. On draft-to-ready,
all existing comments/reviews/threads are re-baselined, while currently failing
head CI may fire once using the existing SHA/check dedupe. Merged/closed PRs still
stop being watched, including drafts. Dry-run JSON lists drafts in `skipped_drafts`.
Closed/Completed tasks are excluded before fetching and revalidated before events,
delivery claims, sends, and delivery-failure history; listener events never reopen
a task. Waiting PR conditions
retain their review-decision/approval and merged/closed wake behavior. Linked
PR conditions share the listener's fetch and feedback baseline. Unlinked legacy
`wait --pr` conditions continue using the existing five-second `gh pr view` checks.
`check` and the background checks triggered by `list` also run the PR listener.

```sh
./report listen --once --dry-run  # real fetch; no baseline/events/claims/sends written
./report listen --once            # one live poll, including date/recurrence waits
./report pr-watch task-id off     # mute PR polling/notifications, keep history
./report pr-watch task-id on
./report pr-config                # show the single fallback coordinator
./report pr-config --coordinator t19
```

The first successful snapshot baselines all existing feedback IDs without
alerting on old reviews/comments/threads. Currently failing checks on that
snapshot's head SHA fire once. Failed/errored/timed-out check runs and legacy
status contexts count, whether required or optional. Cancelled/skipped/neutral
checks do not. CI dedupe uses `(PR URL, head SHA, check name)`; a new push can
fire again. Inline feedback uses thread ID and only fires for new unresolved
threads. Review feedback uses review ID for CHANGES_REQUESTED or a nonempty
COMMENTED body. Top-level PR comments use comment ID. Bot reviewers, including
Codex, Devin, Greptile and Indent, are included. The GraphQL viewer login identifies
the owner's own comments, which are excluded, as are replies by the PR author. A `github-actions` comment carrying the
marker `<!-- pr-status -->` is treated as CI status
boilerplate; other bot feedback, including Indent banners, remains eligible.
Merged/closed transitions fire once and permanently stop that PR's watch.
An already merged/closed PR at its initial baseline is simply marked terminal.

Each event adds a `pr-event` history entry with JSON containing `pr`, `type`,
`branch`, `url`, and either `check`/`sha` or `author`/`excerpt`. `list`/`show`
add `pr_watch: boolean` and `pending_pr_events: []` (event fields plus `seq`/`at`).
All existing fields remain. Pending PR events make `bucket: "needs_you"` and
`needs_you: true` on active tasks, even while workers are working; Waiting tasks
move to Needs you. UIs keep rendering those authoritative fields. `progress`
retains pending attention. `resume`, `reopen`, `complete`, `close`, and `wait`
acknowledge pending events without deleting history or dedupe keys. Muting
suppresses future polls and deliveries; it does not acknowledge existing events.

Every successful poll reconciles pending events before delivery. A CI failure
clears when its SHA differs from the current head or the same check succeeds on
that head (the newest run wins when run timestamps are available). Missing,
pending, cancelled or skipped checks do not prove success. Inline feedback
clears when resolved or answered by the viewer/PR author. Top-level comments
and review bodies clear on a later viewer/author reply explicitly linking the
feedback, quoting its body, or mentioning its author. Dismissed reviews and
reviews followed by the same reviewer's approval also clear. An unrelated
progress comment does not acknowledge feedback. Replies are paginated. Closed
or merged PRs clear outstanding CI/feedback. Each clearance records
`pr-event-cleared` and appears in `cleared_pr_events` in the poll result;
history and dedupe identities remain. Drafts still create no events or sends,
but superseded CI from before the draft transition can clear. Clearing the last
event removes PR attention and restores a listener-created Needs you state to
Working; explicit blockers and other reasons for attention remain intact.

Each delivery attempt has one recipient. The listener first selects the most
recently attached live worker with role `lead`, or a live hc terminal labeled
`role=lead` and `task=<task-id>` even if unattached. Otherwise it selects a live
attached worker whose recorded branch or worktree's current branch matches the PR; with
only one live attached worker, that worker can receive the batch. Otherwise it
uses the hc parent of the most recently attached worker, only when that parent
terminal is live. If neither resolves, it uses the one `pr_default_coordinator`
address in SQLite `report_config` (default `t19`, configurable above). It never
broadcasts or cc's. When an aggregate task and an individual task link the same
PR, global `(PR URL, event ID)` delivery dedupe prevents both tasks' coordinators
being notified; a live lead takes precedence, then a matching worker, then the
narrower task when routing ranks are equal.
Each linked task still records its own history and pending attention.

The first notification line is machine-readable, with readable check names
(commas in names are escaped as `%2C`):

```text
[pr-listener] task=task-id pr=https://github.com/owner/repo/pull/123 events=ci_failed:frontend-lint,review_thread:indent
```

One PR/branch summary follows, then failing check names/run URLs and comment or
thread author/permalink/excerpt. Every message includes the owner's approved action:

> Fix CI / address these comments on this PR, commit and push (Owner approved), reply before resolving threads without code changes, report on the task, don't merge.

The listener itself does not start workers or change PR code. A receiving worker
acts on its PR; a receiving coordinator steers/resumes or dispatches a fixer.

The SQLite outbox commits a globally unique owning task and a persisted attempt
lease **before** calling `hc send`. Failed sends, five-second timeouts and
interrupted attempts retry the original recipient up to three total attempts.
Backoff floors are 60/120/240 seconds, checked on the next listen pass (normally
300 seconds). After that, delivery falls back to the original lead or worker's live
parent coordinator, captured with the claim, or the configured coordinator.
The fallback also gets at most three attempts; exhaustion stays visible on the
task. A coordinator that was the initial recipient gets only three attempts.
History records every attempt, outcome, fallback and exhaustion. A timeout or
crash may have delivered despite no acknowledgement, so bounded replay can
repeat a message; the task/PR/event identities stay stable. Successful sends
never replay or fan out to a different owning task after routing changes.
Acknowledged/superseded events do not retry; muted, draft, Closed and Completed
tasks do not receive retries. `pr_deliveries` persists attempts, next due time,
fallback recipient/phase and status (attempted/sent/failed/suppressed/exhausted).
Version-eight failed/attempted claims become retryable; sent/legacy claims stay
sent. A failed GitHub fetch creates no events/claims/baselines/sends/clearances.

Launch the independent driver without changing the window/layout:

```sh
HERDR_LOCAL=1 hc run --bg --name pr-listener --outlive-parent --no-notify \
  --cwd "$HOME/.config/herdr-app/mods/task-pasture" \
  -- ./report listen --interval 300
hc read pr-listener --lines 20
hc kill pr-listener  # stop; rerun launch command to restart
```

The driver imports `report`/`pr_listener.py` once at startup. Editing these files
requires restarting the running driver to load the change; it does not hot reload.
SQLite retry state survives that restart.

The lifetime `.listen.check.lock` allows only one continuous listener per DB;
a second exits with `listener_running: true`. Every poll additionally holds the
existing `.check.lock`, shared with `check` and detached `list` checks, so one-shot
checks and dry runs remain available. The listener uses one batched `gh api
graphql` query per poll for all watched PRs, with extra batches only when a
100-item connection needs pagination. Each call has an eight-second timeout.
Malformed/partial GraphQL errors and pagination/head changes fail quietly and
fire nothing. Poll errors back off exponentially, up to one hour, and the loop
continues. No launchd/cron registration or layout changes are needed.


### Needs-you blocker notifications

When a task enters `Needs you` with a blocker, pasture sends one line to the
`pr-config` fallback coordinator (`pr_default_coordinator`, currently `t99`):

```text
[pasture] task=<id> needs you: <first non-empty line of blocker>
```

The blocker excerpt is trimmed to 200 characters and control characters are
removed. This notification is independent of `pr-watch` muting; Closed and
Completed tasks are skipped. `blocker_notifications` dedupes by task ID and the
SHA-256 of the exact blocker text. Changing the blocker notifies again; resuming
and reporting the same blocker later stays deduped. Schema version 10 baselines
existing Needs-you blockers when the table is first created, so migration does
not send old attention in bulk.

The sweep runs immediately after a local `blocker` command commits, after each
report-sync run's replays commit (including partial failures), and in each
`report listen` / `report check` pass after wait conditions are evaluated.
Replayed blocker commands suppress delivery while the import transaction is
open; their committed blockers are picked up by the post-sync sweep. Listener
`--dry-run` never sends. Tests use temporary databases and stub `hc`.

Claims commit before `hc send`, which has a five-second timeout. Failed sends
and expired attempt leases retry on later sweeps, at least 30 seconds apart,
with at most three attempts per task/blocker. Successful sends never retry;
a crash after delivery but before its acknowledgement can repeat a message.
Notification failures never fail the blocker command. The existing listener
restart instructions above apply after changing this code.
