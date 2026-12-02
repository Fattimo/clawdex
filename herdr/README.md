# Herdr setup

These files reproduce a Herdr workspace for running many coding agents at once,
with Clawdex as the desktop companion. Install them with `./herdr/install.sh`,
which symlinks them into `~/.config/herdr-app`.

## Three layers

Every piece of work is a **task** on the pasture, and each task has at most
three kinds of agent:

| Layer | Runs | Does |
|---|---|---|
| **Orchestrator** | One Claude Code session in a parentless terminal | Takes requests, creates and closes tasks, starts one lead per task, triages notifications. It doesn't do a task's work or relay between you and a lead. |
| **Task lead** | One Claude Code session per task, started by the orchestrator, named `<task-id>-lead` | Owns the task: discusses the design with you, briefs and reviews workers, opens PRs, keeps the task status current, asks you before merging or deploying. |
| **Worker** | Codex (or another agent) started by a lead, named `<task-id>-<role>` | Implements, tests, fixes CI and review comments. Reports only to its lead and to the task. |

Each task that touches code gets its own git worktree; the lead and its workers
share it, with one writer at a time.

Clawdex shows a pill only for the orchestrator (the parentless Herdr terminal).
`hooks/clawdex-hook` asks `hc ls --json` once per terminal launch and caches the
answer, so lead and worker hooks exit immediately.

## Layout: `three-columns`

- **Left:** the orchestrator terminal above `pr-flow` showing open PRs.
- **Middle:** `task-lead`, a header plus the selected task's lead terminal at
  full height. With no live lead it shows the task status.
- **Right:** a Pokebox / List toggle over the task boxes (`task-pasture`) or the
  task list (`pr-flow` tasks section). Clicking a task selects it for the
  middle column.

The orchestrator's terminal address is written into the layout in two places
(`"terminal": "t99"` here); set it to yours and update it if the orchestrator
restarts.

## Mods

| Mod | What it is |
|---|---|
| `task-pasture` | Task boxes (Pokebox view), the `report` CLI that agents use to record task status, and a PR listener that notifies a task's lead about new review comments, CI results and merges. See its README. |
| `task-lead` | The middle-column header and lead terminal for the selected task. |
| `pr-flow` | Open PRs and the task list. |
| `weekly-quota` | Footer showing weekly Claude and Codex usage. |
| `caffeinate` | Footer cup that keeps the Mac awake for an hour at a time while Herdr runs. |

Creature sprites aren't included (`mods/task-pasture/sprites/` is gitignored).
Put 64×64 PNGs in `mods/task-pasture/sprites/my-pack/`, or point `sprites` in
`task-pasture/settings.json` (a path relative to the Herdr app home) at another
folder; `sprites/50-monsters/` is the fallback.

`bin/session-preamble` is an optional Claude Code SessionStart hook: it reads
the terminal's role from `hc get` and prints the matching part of your own
`~/.config/herdr-app/AGENTS.local.md` (whole file for the orchestrator,
everything but `### Orchestrator` for a lead, `### Workers` and reporting for a
worker).

## Reporting

```sh
report="$HOME/.config/herdr-app/mods/task-pasture/report"
"$report" create my-task "Task title" --box Herdr
"$report" progress my-task "What changed and what remains"
"$report" blocker my-task "The decision needed from you"
"$report" wait my-task "PR review" --pr owner/repo#123
"$report" complete my-task "Verified outcome"
```

Bare PR numbers resolve against `owner/repo`; pass `owner/repo#123` or a PR
URL for your own repository. The listener's fallback recipient is set with
`report pr-config --coordinator <orchestrator address>`.
