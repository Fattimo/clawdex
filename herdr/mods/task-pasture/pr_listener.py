"""GitHub PR polling. All remote text is data; subprocesses never use a shell."""
from contextlib import closing
import json
import re
import sqlite3
import subprocess
import time

ACTION = "Fix CI / address these comments on this PR, commit and push (Owner approved), reply before resolving threads without code changes, report on the task, don't merge."
PAGE = 'pageInfo { hasNextPage endCursor }'
ITEM = 'id body url author { login }'
FIELDS = {
    'comments': 'nodes { ' + ITEM + ' createdAt }',
    'reviews': 'nodes { ' + ITEM + ' state submittedAt }',
    'reviewThreads': 'nodes { id isResolved comments(first:100) { ' + PAGE + ' nodes { ' + ITEM + ' createdAt } } }',
    'contexts': 'nodes { __typename ... on CheckRun { name conclusion detailsUrl startedAt } ... on StatusContext { context state targetUrl createdAt } }',
}
MAX_DELIVERY_ATTEMPTS = 3
RETRY_DELAY = 60


def pr_enabled(db, task_id):
    row = db.execute('SELECT enabled FROM pr_preferences WHERE task_id=?', (task_id,)).fetchone()
    return row is None or bool(row[0])


def fetch_prs(targets):
    """One batched GraphQL request normally; extra batches only for pagination."""
    if not targets:
        return {}, None
    snapshots, pending = {}, {target: {key: None for key in FIELDS} for target in targets}
    try:
        for _ in range(20):
            selections, aliases = [], {}
            for index, (target, cursors) in enumerate(pending.items()):
                repo, number = target.rsplit('#', 1)
                owner, name = repo.split('/')
                alias = 'p' + str(index)
                aliases[alias] = target
                parts = ['state isDraft updatedAt reviewDecision headRefOid headRefName url author { login }']
                for key, cursor in cursors.items():
                    args = 'first:100' + (',after:' + json.dumps(cursor) if cursor else '')
                    connection = key + '(' + args + ') { ' + PAGE + ' ' + FIELDS[key] + ' }'
                    if key == 'contexts':
                        connection = 'commits(last:1) { nodes { commit { oid statusCheckRollup { ' + connection + ' } } } }'
                    parts.append(connection)
                selections.append(alias + ':repository(owner:' + json.dumps(owner) + ',name:' + json.dumps(name) + ') { pullRequest(number:' + str(int(number)) + ') { ' + ' '.join(parts) + ' } }')
            query = 'query { viewer { login } ' + ' '.join(selections) + ' }'
            result = subprocess.run(['gh', 'api', 'graphql', '-f', 'query=' + query], capture_output=True, text=True, check=True, timeout=8)
            response = json.loads(result.stdout)
            if response.get('errors') or not response['data']['viewer']['login']:
                raise ValueError('GraphQL errors or missing viewer')
            viewer = response['data']['viewer']['login']
            following = {}
            for alias, target in aliases.items():
                pr = response['data'][alias]['pullRequest']
                if pr['state'] not in ('OPEN', 'MERGED', 'CLOSED') or not pr['headRefOid'] or not isinstance(pr.get('isDraft'), bool):
                    raise ValueError('Invalid PR snapshot')
                snapshot = snapshots.setdefault(target, dict(pr, **{key: [] for key in FIELDS}))
                # A push during pagination cannot mix checks from different heads.
                if snapshot['headRefOid'] != pr['headRefOid'] or snapshot['state'] != pr['state'] or snapshot['isDraft'] != pr['isDraft']:
                    raise ValueError('PR changed during pagination')
                if pr['isDraft']:
                    continue
                for key in pending[target]:
                    if key == 'contexts':
                        commit = pr['commits']['nodes'][-1]['commit']
                        if commit['oid'] != pr['headRefOid']:
                            raise ValueError('Checks are not for current head')
                        connection = (commit['statusCheckRollup'] or {}).get('contexts')
                        if connection is None:
                            continue
                    else:
                        connection = pr[key]
                    if not isinstance(connection['nodes'], list) or any(not isinstance(n, dict) for n in connection['nodes']):
                        raise ValueError('Malformed connection')
                    snapshot[key].extend(connection['nodes'])
                    if connection['pageInfo']['hasNextPage']:
                        cursor = connection['pageInfo']['endCursor']
                        if not cursor or cursor == pending[target][key]:
                            raise ValueError('Invalid pagination cursor')
                        following.setdefault(target, {})[key] = cursor
            pending = following
            if not pending:
                # Nested thread replies have their own cursors, independent of
                # the outer reviewThreads connection. Never treat a partial
                # reply list as proof that feedback has been answered.
                for snapshot in snapshots.values():
                    for thread in snapshot['reviewThreads']:
                        connection = thread['comments']
                        for _ in range(20):
                            page = connection.get('pageInfo', {})
                            if not page.get('hasNextPage'):
                                break
                            cursor = page.get('endCursor')
                            if not cursor:
                                raise ValueError('Invalid reply cursor')
                            query = 'query { node(id:' + json.dumps(thread['id']) + ') { ... on PullRequestReviewThread { comments(first:100,after:' + json.dumps(cursor) + ') { ' + PAGE + ' nodes { ' + ITEM + ' createdAt } } } } }'
                            result = subprocess.run(['gh', 'api', 'graphql', '-f', 'query=' + query], capture_output=True, text=True, check=True, timeout=8)
                            response = json.loads(result.stdout)
                            if response.get('errors'):
                                raise ValueError('Reply GraphQL errors')
                            connection = response['data']['node']['comments']
                            thread['comments']['nodes'].extend(connection['nodes'])
                            if connection['pageInfo'].get('hasNextPage') and connection['pageInfo'].get('endCursor') == cursor:
                                raise ValueError('Repeated reply cursor')
                        else:
                            raise ValueError('Reply pagination limit reached')
                return snapshots, viewer
        raise ValueError('Pagination limit reached')
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        return None, None


def short(value, limit=300):
    return ' '.join(str(value or '').split())[:limit]


def feedback_allowed(item, viewer):
    author = (item.get('author') or {}).get('login', '')
    body = item.get('body') or ''
    # Observed on app PRs 66022/65592. Do not exclude bots wholesale: Indent's
    # banner and named-agent posts carry real review findings.
    boilerplate = author.lower() in ('github-actions', 'github-actions[bot]') and '<!-- pr-status -->' in body
    return bool(author) and author.casefold() != viewer.casefold() and not boilerplate


def clearance_reason(event, pr, viewer):
    """Require positive evidence; missing/pending checks are not passing CI."""
    kind = event['type']
    if kind not in ('ci_failed', 'comment', 'review', 'review_thread'):
        return None
    if pr['state'] != 'OPEN':
        return 'PR is ' + pr['state'].lower()
    if kind == 'ci_failed':
        if event['sha'] != pr['headRefOid']:
            return 'head moved from ' + event['sha'] + ' to ' + pr['headRefOid']
        checks = current_checks(pr).get(event['check'], [])
        if checks and all(c.get('conclusion') == 'SUCCESS' or c.get('state') == 'SUCCESS' for c in checks):
            return 'check passes on current head ' + pr['headRefOid']
        return None
    if pr['isDraft']:
        return None
    identity = event['key'].split(':', 1)[1]
    key = dict(comment='comments', review='reviews', review_thread='reviewThreads')[kind]
    node = next((n for n in pr[key] if n['id'] == identity), None)
    if node is None:
        return None
    responders = {viewer.casefold(), (pr.get('author') or {}).get('login', '').casefold()} - {''}
    if kind == 'review_thread':
        if node['isResolved']:
            return 'review thread resolved'
        comments = node['comments']['nodes']
        if comments and any((c.get('author') or {}).get('login', '').casefold() in responders
                            and (c.get('author') or {}).get('login', '').casefold() != (comments[0].get('author') or {}).get('login', '').casefold()
                            for c in comments[1:]):
            return 'review thread answered'
        return None
    if kind == 'review' and node['state'] == 'DISMISSED':
        return 'review dismissed'
    created = node.get('createdAt') or node.get('submittedAt')
    author = (node.get('author') or {}).get('login', '').casefold()
    if kind == 'review' and created and any(r['state'] == 'APPROVED' and
            (r.get('author') or {}).get('login', '').casefold() == author and
            (r.get('submittedAt') or '') > created for r in pr['reviews']):
        return 'reviewer subsequently approved'
    for reply in pr['comments'] + pr['reviews']:
        if (reply.get('author') or {}).get('login', '').casefold() not in responders:
            continue
        posted = reply.get('createdAt') or reply.get('submittedAt')
        if not created or not posted or posted <= created:
            continue
        body = (reply.get('body') or '').casefold()
        original = (node.get('body') or '').strip().casefold()
        # Top-level comments/reviews have no GitHub reply relation. Require
        # an explicit permalink, quoted body, or addressed author after it.
        if (node.get('url') and node['url'].casefold() in body or
                original and ('> ' + original) in body or
                author and re.search(r'(?<![\w-])@' + re.escape(author) + r'(?![\w-])', body)):
            return kind + ' answered'
    return None


def current_checks(pr):
    groups = {}
    for check in pr['contexts']:
        groups.setdefault(check.get('name') or check['context'], []).append(check)
    for name, checks in groups.items():
        newest = max((c.get('startedAt') or c.get('createdAt') or '' for c in checks), default='')
        if newest:
            groups[name] = [c for c in checks if (c.get('startedAt') or c.get('createdAt') or '') == newest]
    return groups


def reconcile(db, task_id, pr, viewer, report, dry_run):
    cleared = []
    for row in db.execute('SELECT seq,payload FROM pr_events WHERE task_id=? AND pending=1', (task_id,)).fetchall():
        event = json.loads(row['payload'])
        if report.pr_target(event['pr']) != report.pr_target(pr['url']):
            continue
        reason = clearance_reason(event, pr, viewer)
        if reason:
            cleared.append(dict(id=task_id, key=event['key'], pr=event['pr'], reason=reason))
            if not dry_run:
                db.execute('UPDATE pr_events SET pending=0 WHERE seq=?', (row['seq'],))
                db.execute("""UPDATE pr_deliveries SET status='suppressed' WHERE task_id=? AND pr=? AND event_key=?
                    AND status IN ('failed','attempted')""", (task_id, event['pr'], event['key']))
                report.record(db, task_id, 'pr-event-cleared', event['key'] + ': ' + reason)
    if cleared and not dry_run:
        # Only the listener's Waiting -> Needs you transition has no blocker.
        # Explicit blockers and wait-ended decisions remain authoritative.
        db.execute("""UPDATE tasks SET state='Working' WHERE id=? AND state='Needs you' AND blocker IS NULL
            AND NOT EXISTS (SELECT 1 FROM pr_events WHERE task_id=? AND pending=1)""", (task_id, task_id))
    return cleared


def candidates(pr, viewer):
    """Return seen identities and eligible events; baseline suppresses feedback."""
    if pr['isDraft']:
        return set(), []
    seen, events = set(), []
    for kind, key in (('comment', 'comments'), ('review', 'reviews'), ('review_thread', 'reviewThreads')):
        for node in pr[key]:
            identity = kind + ':' + node['id']
            seen.add(identity)
            item = node
            if kind == 'review_thread':
                comments = node['comments']['nodes']
                if node['isResolved'] or not comments:
                    continue
                item = comments[0]
            if not feedback_allowed(item, viewer) or (item.get('author') or {}).get('login', '').casefold() == (pr.get('author') or {}).get('login', '').casefold():
                continue
            if kind == 'review' and not (node['state'] == 'CHANGES_REQUESTED' or node['state'] == 'COMMENTED' and short(node['body'])):
                continue
            if kind == 'comment' and not short(item['body']):
                continue
            events.append(dict(key=identity, type=kind, author=item['author']['login'], url=item['url'], excerpt=short(item['body'])))
    if pr['state'] == 'OPEN':
        for check in (c for checks in current_checks(pr).values() for c in checks):
            if check.get('conclusion') not in ('FAILURE', 'ERROR', 'TIMED_OUT', 'ACTION_REQUIRED', 'STARTUP_FAILURE') and check.get('state') not in ('FAILURE', 'ERROR'):
                continue
            name = check.get('name') or check['context']
            identity = 'ci:' + json.dumps([pr['headRefOid'], name], separators=(',', ':'))
            seen.add(identity)
            events.append(dict(key=identity, type='ci_failed', check=name, sha=pr['headRefOid'], url=check.get('detailsUrl') or check.get('targetUrl') or pr['url']))
    else:
        identity = 'terminal'
        seen.add(identity)
        events = [dict(key=identity, type=pr['state'].lower(), url=pr['url'])]
    return seen, [e for e in events if not clearance_reason(e, pr, viewer)]


def attached_workers(db, task_id):
    workers = [dict(row) for row in db.execute('SELECT * FROM workers WHERE task_id=? ORDER BY rowid DESC', (task_id,))]
    # Updating an existing attachment does not change rowid; event sequence does.
    order = {}
    for event in db.execute("SELECT seq,message FROM events WHERE task_id=? AND action='worker-attach' ORDER BY seq DESC", (task_id,)):
        try:
            after = json.loads(event['message'])['after']
            identity = after.get('name') or after.get('address')
            order.setdefault(identity, event['seq'])
        except (ValueError, KeyError, TypeError):
            continue
    return sorted(workers, key=lambda w: order.get(w['name'] or w['address'], 0), reverse=True)


def recipient(db, task_id, events, terminals, ranked=False):
    workers = attached_workers(db, task_id)
    def terminal(worker, live_only=True):
        return next((t for t in terminals or [] if (not live_only or t.get('state') == 'live') and
                     (t.get('name') == worker['name'] if worker['name'] else t['address'] == worker['address'])), None)
    live = [(worker, terminal(worker)) for worker in workers if terminal(worker)]
    lead = next((entry for worker, entry in live if worker['role'] == 'lead'), None)
    if lead is None:
        lead = next((t for t in terminals or [] if t.get('state') == 'live' and
                     (t.get('labels') or {}).get('role') == 'lead' and
                     (t.get('labels') or {}).get('task') == task_id), None)
    if lead is not None:
        route = lead['address'], 4
        return route if ranked else route[0]
    branches = {e['branch'] for e in events}
    matched = []
    for worker, entry in live:
        branch = worker['branch']
        if branch and branch.removeprefix('refs/heads/') in branches:
            matched.append(entry)
            continue
        if worker['worktree']:
            try:
                branch = subprocess.run(['git', '-C', worker['worktree'], 'symbolic-ref', '--short', 'HEAD'], capture_output=True, text=True, check=True, timeout=2).stdout.strip()
                if branch in branches:
                    matched.append(entry)
            except (OSError, subprocess.SubprocessError):
                pass
    if matched:
        route = matched[0]['address'], 3
    elif len(live) == 1:
        route = live[0][1]['address'], 2
    else:
        route = coordinator(db, task_id, terminals, ranked=True)
    return route if ranked else route[0]


def coordinator(db, task_id, terminals, worker_address=None, ranked=False):
    entries = terminals or []
    if worker_address:
        entry = next((t for t in entries if t['address'] == worker_address), None)
    else:
        workers = attached_workers(db, task_id)
        worker = workers[0] if workers else None
        entry = next((t for t in entries if worker and
                      (t.get('name') == worker['name'] if worker['name'] else t['address'] == worker['address'])), None)
    parent = entry.get('parent') if entry else None
    if parent and any(t['address'] == parent and t.get('state') == 'live' for t in entries):
        route = parent, 1
    else:
        route = db.execute("SELECT value FROM report_config WHERE key='pr_default_coordinator'").fetchone()[0], 0
    return route if ranked else route[0]


def notification(task_id, events):
    urls = list(dict.fromkeys(e['pr'] for e in events))
    # Comma is the event delimiter. Keep check names human-readable otherwise.
    labels = [e['type'] + ':' + short(e.get('check') or e.get('author')).replace(',', '%2C') for e in events]
    prs = list(dict.fromkeys(e['pr'] + ' branch=' + short(e['branch']) for e in events))
    lines = ['[pr-listener] task=' + task_id + ' pr=' + ','.join(urls) + ' events=' + ','.join(labels),
             'PR: ' + '; '.join(prs)]
    for event in events:
        lines.append(event['type'] + ': ' + short(event.get('check') or event.get('author')) + ' ' + event['url'] + (' — ' + event['excerpt'] if event.get('excerpt') else ''))
    lines.append(ACTION)
    return '\n'.join(lines)


def delivery_batches(db, candidates_by_task, terminals):
    """One global claim per PR/event, even when several tasks link the PR."""
    choices = {}
    for task_id, events in candidates_by_task.items():
        link_count = db.execute("SELECT count(*) FROM links WHERE task_id=? AND type='pr'", (task_id,)).fetchone()[0]
        for event in events:
            key = event['pr'], event['key']
            if db.execute('SELECT 1 FROM pr_deliveries WHERE pr=? AND event_key=?', key).fetchone():
                continue
            _, rank = recipient(db, task_id, [event], terminals, ranked=True)
            priority = rank, -link_count
            if key not in choices or priority > choices[key][0]:
                choices[key] = priority, task_id, event
    batches = {}
    for _, task_id, event in choices.values():
        batches.setdefault(task_id, []).append(event)
    return batches


def poll_prs(path, report, dry_run=False, snapshot_cache=None):
    """Caller holds the shared check lock, including while delivering outbox."""
    with closing(sqlite3.connect(path, timeout=15)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""SELECT l.task_id,l.url FROM links l JOIN tasks t ON t.id=l.task_id
            LEFT JOIN pr_preferences p ON p.task_id=t.id
            WHERE l.type='pr' AND t.state NOT IN ('Completed','Closed') AND COALESCE(p.enabled,1)=1""").fetchall()
        watches = []
        for row in rows:
            try:
                target = report.pr_target(row['url'])
            except ValueError:
                continue
            old = db.execute('SELECT terminal FROM pr_watches WHERE task_id=? AND target=?', (row['task_id'], target)).fetchone()
            if old and old['terminal']:
                pending = [json.loads(r[0]) for r in db.execute('SELECT payload FROM pr_events WHERE task_id=? AND pending=1', (row['task_id'],))]
                if not any(report.pr_target(e['pr']) == target and e['type'] in ('ci_failed', 'review_thread', 'review', 'comment') for e in pending):
                    continue
            watches.append(dict(row, target=target))
    if snapshot_cache is not None:
        snapshot_cache.update({w['target']: None for w in watches})
    snapshots, viewer = fetch_prs(sorted({w['target'] for w in watches}))
    if snapshots is None:
        return dict(pr_events=[], cleared_pr_events=[], baselined=[], skipped_drafts=[], notifications=[], pr_fetch_failed=True)
    if snapshot_cache is not None:
        snapshot_cache.update({target: dict(pr, _viewer=viewer) for target, pr in snapshots.items()})
    batches, baselined, skipped_drafts, cleared = {}, [], [], []
    with closing(sqlite3.connect(path, timeout=15)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN IMMEDIATE' if not dry_run else 'BEGIN')
        for watch in watches:
            task_id, target = watch['task_id'], watch['target']
            active = db.execute("SELECT 1 FROM tasks t JOIN links l ON l.task_id=t.id WHERE t.id=? AND t.state NOT IN ('Completed','Closed') AND l.type='pr' AND l.url=?", (task_id, watch['url'])).fetchone()
            if not active or not pr_enabled(db, task_id):
                continue
            pr = snapshots[target]
            old = db.execute('SELECT * FROM pr_watches WHERE task_id=? AND target=?', (task_id, target)).fetchone()
            cleared.extend(reconcile(db, task_id, pr, viewer, report, dry_run))
            if pr['isDraft']:
                skipped_drafts.append(dict(id=task_id, pr=pr['url']))
                if not dry_run:
                    db.execute('INSERT INTO pr_watches(task_id,target,terminal,draft) VALUES (?,?,?,1) ON CONFLICT(task_id,target) DO UPDATE SET terminal=excluded.terminal,draft=1', (task_id, target, int(pr['state'] != 'OPEN')))
                continue
            baseline = old is None or bool(old['draft'])
            known = {r[0] for r in db.execute('SELECT event_key FROM pr_seen WHERE task_id=? AND target=?', (task_id, target))}
            seen, possible = candidates(pr, viewer)
            fresh = list({e['key']: dict(e, pr=pr['url'], branch=pr['headRefName']) for e in possible if e['key'] not in known and (not baseline or e['type'] == 'ci_failed')}.values())
            if baseline:
                baselined.append(dict(id=task_id, pr=pr['url'], reason='ready' if old else 'initial', feedback_ids=len(seen - {e['key'] for e in possible if e['type'] == 'ci_failed'})))
            batches.setdefault(task_id, []).extend(fresh)
            if dry_run:
                continue
            db.execute('INSERT INTO pr_watches(task_id,target,terminal,draft) VALUES (?,?,?,0) ON CONFLICT(task_id,target) DO UPDATE SET terminal=excluded.terminal,draft=0', (task_id, target, int(pr['state'] != 'OPEN')))
            db.executemany('INSERT OR IGNORE INTO pr_seen VALUES (?,?,?)', [(task_id, target, key) for key in seen])
            for event in fresh:
                payload = json.dumps(event, ensure_ascii=False)
                db.execute('INSERT INTO pr_events(task_id,payload) VALUES (?,?)', (task_id, payload))
                report.record(db, task_id, 'pr-event', payload)
            if fresh:
                db.execute("UPDATE tasks SET state='Needs you' WHERE id=? AND state='Waiting'", (task_id,))
    detected = [dict(e, task_id=task_id) for task_id, events in batches.items() for e in events]
    terminals = report.hc_terminals() if any(batches.values()) or not dry_run else None
    notifications = []
    with closing(sqlite3.connect(path, timeout=15)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN' if dry_run else 'BEGIN IMMEDIATE')
        if not dry_run:
            batches = {}
            for row in db.execute("""SELECT e.* FROM pr_events e JOIN tasks t ON t.id=e.task_id
                LEFT JOIN pr_preferences p ON p.task_id=e.task_id WHERE e.delivered=0 AND e.pending=1
                AND t.state NOT IN ('Completed','Closed') AND COALESCE(p.enabled,1)=1 ORDER BY e.seq"""):
                event = json.loads(row['payload'])
                watch = db.execute('SELECT draft FROM pr_watches WHERE task_id=? AND target=?', (row['task_id'], report.pr_target(event['pr']))).fetchone()
                if watch and watch['draft']:
                    continue
                batches.setdefault(row['task_id'], []).append(event)
        batches = delivery_batches(db, batches, terminals)
        for task_id, events in batches.items():
            address, rank = recipient(db, task_id, events, terminals, ranked=True)
            message = notification(task_id, events)
            if not dry_run:
                for event in events:
                    db.execute("""INSERT INTO pr_deliveries(pr,event_key,task_id,recipient,status,payload,attempts,next_attempt_at,fallback_recipient)
                        VALUES (?,?,?,?,'attempted',?,1,?,?)""",
                               (event['pr'], event['key'], task_id, address, json.dumps(event, ensure_ascii=False),
                                time.time() + RETRY_DELAY, coordinator(db, task_id, terminals, address) if rank >= 2 else address))
                report.record(db, task_id, 'pr-notify-attempt', 'Delivery to ' + address + ' attempt 1: ' + ', '.join(e['key'] for e in events))
            notifications.append(dict(id=task_id, recipient=address, delivered=False, message=message, events=events, attempt=1, fallback=False))
        if not dry_run:
            retry_batches = {}
            for row in db.execute("""SELECT d.* FROM pr_deliveries d JOIN tasks t ON t.id=d.task_id
                LEFT JOIN pr_preferences p ON p.task_id=d.task_id
                WHERE d.status IN ('failed','attempted') AND d.next_attempt_at<=?
                AND t.state NOT IN ('Closed','Completed') AND COALESCE(p.enabled,1)=1""", (time.time(),)).fetchall():
                event = json.loads(row['payload'])
                pending = any(json.loads(e[0])['key'] == event['key'] and json.loads(e[0])['pr'] == event['pr']
                              for e in db.execute('SELECT payload FROM pr_events WHERE task_id=? AND pending=1', (row['task_id'],)))
                linked = db.execute("SELECT 1 FROM links WHERE task_id=? AND type='pr' AND url=?", (row['task_id'], event['pr'])).fetchone()
                if not pending or not linked:
                    db.execute("UPDATE pr_deliveries SET status='suppressed' WHERE pr=? AND event_key=?", (row['pr'], row['event_key']))
                    report.record(db, row['task_id'], 'pr-notify-suppressed', event['key'] + ': no longer pending or linked')
                    continue
                watch = db.execute('SELECT draft FROM pr_watches WHERE task_id=? AND target=?', (row['task_id'], report.pr_target(event['pr']))).fetchone()
                if watch and watch['draft']:
                    continue
                address, attempts, fallback_used = row['recipient'], row['attempts'], row['fallback_used']
                fallback = row['fallback_recipient'] or coordinator(db, row['task_id'], terminals, address)
                if row['status'] == 'attempted' and attempts:
                    report.record(db, row['task_id'], 'pr-notify-failed', event['key'] + ': unacknowledged attempt lease expired for ' + address)
                if attempts >= MAX_DELIVERY_ATTEMPTS:
                    if fallback_used or fallback == address:
                        db.execute("UPDATE pr_deliveries SET status='exhausted' WHERE pr=? AND event_key=?", (row['pr'], row['event_key']))
                        report.record(db, row['task_id'], 'pr-notify-exhausted', event['key'] + ': retries exhausted for ' + address)
                        continue
                    address, attempts, fallback_used = fallback, 0, 1
                    report.record(db, row['task_id'], 'pr-notify-fallback', event['key'] + ': falling back to coordinator ' + address)
                attempts += 1
                db.execute("""UPDATE pr_deliveries SET recipient=?,attempts=?,fallback_used=?,fallback_recipient=?,
                    status='attempted',next_attempt_at=? WHERE pr=? AND event_key=?""",
                           (address, attempts, fallback_used, fallback, time.time() + RETRY_DELAY * 2 ** (attempts - 1), row['pr'], row['event_key']))
                retry_batches.setdefault((row['task_id'], address, attempts, bool(fallback_used)), []).append(event)
            for (task_id, address, attempts, fallback_used), events in retry_batches.items():
                report.record(db, task_id, 'pr-notify-attempt', 'Delivery to ' + address + ' attempt ' + str(attempts) + ': ' + ', '.join(e['key'] for e in events))
                notifications.append(dict(id=task_id, recipient=address, events=events, attempt=attempts, fallback=fallback_used,
                                          message=notification(task_id, events), delivered=False))
            # Includes mirror task rows already claimed by another owning task.
            for row in db.execute("SELECT e.seq,e.payload FROM pr_events e JOIN tasks t ON t.id=e.task_id WHERE e.delivered=0 AND t.state NOT IN ('Closed','Completed')").fetchall():
                event = json.loads(row['payload'])
                if db.execute('SELECT 1 FROM pr_deliveries WHERE pr=? AND event_key=?', (event['pr'], event['key'])).fetchone():
                    db.execute('UPDATE pr_events SET delivered=1 WHERE seq=?', (row['seq'],))
    # Global ownership and attempt leases commit BEFORE external sends. A crash
    # is retryable after its lease; success is never automatically replayed.
    for batch in notifications:
        if dry_run:
            continue
        # A task may have closed after its claim while hc inventory was fetched.
        with closing(sqlite3.connect(path, timeout=15)) as db:
            active = db.execute("SELECT 1 FROM tasks WHERE id=? AND state NOT IN ('Closed','Completed')", (batch['id'],)).fetchone()
            active = active and pr_enabled(db, batch['id'])
            pending = {(json.loads(r[0])['pr'], json.loads(r[0])['key']) for r in db.execute('SELECT payload FROM pr_events WHERE task_id=? AND pending=1', (batch['id'],))}
            batch['events'] = [e for e in batch['events'] if (e['pr'], e['key']) in pending]
            active = active and bool(batch['events'])
        status = 'sent' if active else 'suppressed'
        try:
            if active:
                batch['message'] = notification(batch['id'], batch['events'])
                subprocess.run(['hc', 'send', batch['recipient'], batch['message']], capture_output=True, text=True, check=True, timeout=5)
                batch['delivered'] = True
        except (OSError, subprocess.SubprocessError):
            status = 'failed'
        with closing(sqlite3.connect(path, timeout=15)) as db, db:
            for event in batch['events']:
                db.execute('UPDATE pr_deliveries SET status=? WHERE pr=? AND event_key=?', (status, event['pr'], event['key']))
            if db.execute("SELECT 1 FROM tasks WHERE id=? AND state NOT IN ('Closed','Completed')", (batch['id'],)).fetchone():
                action = 'pr-notify-' + ('sent' if status == 'sent' else status)
                message = 'Delivery to ' + batch['recipient'] + ' attempt ' + str(batch['attempt']) + ': ' + status
                if status == 'failed':
                    message += '; failed or timed out; retry/fallback after ' + str(RETRY_DELAY * 2 ** (batch['attempt'] - 1)) + 's'
                report.record(db, batch['id'], action, message)
    return dict(pr_events=detected, cleared_pr_events=cleared, baselined=baselined, skipped_drafts=skipped_drafts, notifications=notifications, pr_fetch_failed=False)


def listen_prs(path, args, report):
    lifetime_fd = None
    if not args.once:
        lifetime_fd = report.check_lock(str(path) + '.listen')
        if lifetime_fd is None:
            print(json.dumps(dict(busy=True, listener_running=True)), flush=True)
            return
    try:
        _listen_loop(path, args, report)
    finally:
        if lifetime_fd is not None:
            report.os.close(lifetime_fd)


def _listen_loop(path, args, report):
    failures = 0
    while True:
        try:
            if args.dry_run:
                fd = report.check_lock(path)
                if fd is None:
                    result = dict(busy=True, pr_events=[])
                else:
                    try:
                        result = dict(busy=False, **poll_prs(path, report, dry_run=True))
                    finally:
                        report.os.close(fd)
            else:
                result = report.check_waits(path)
            failures = min(failures + 1, 5) if result.get('pr_fetch_failed') else 0
        except Exception as error:
            failures = min(failures + 1, 5)
            result = dict(error=short(error), pr_events=[])
        print(json.dumps(result, ensure_ascii=False), flush=True)
        if args.once:
            return
        try:
            time.sleep(min(args.interval * 2 ** failures, 3600))
        except KeyboardInterrupt:
            return
