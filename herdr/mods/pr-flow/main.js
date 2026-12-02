// Compact Task Pasture edition of upstream PR Flow (jjangsky/herdr-pr-flow, 87b430a).
import { View, div, svg } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { appHome, checking, exec, layout, notify, openOverlay, props, run, settings, shared, setShared, theme, window as appWindow } from "herdr";
import { createGh, prUrl, PR_LIMIT, validRepo } from "./gh.js";
import { ciSummary, reviewSummary } from "./status.js";
import { sanitize } from "./text.js";
import { taskGroups, validTaskMetadata } from "./tasks.js";
import { DIVIDER_HEIGHT, splitSizing } from "./split.js";

const PANEL = "pr-flow";
const TITLE = "PR Flow";
const POLL_MS = 120_000;
const TASK_POLL_MS = 10_000;
const REFRESH_REQUEST = "pr-flow.refresh";
const SPLIT_RATIO = "pr-flow.splitRatio";
const STATUS_SETTINGS = { aiChecks: [], ciWaitMs: 0 };
const CI = { none: "No CI", failed: "CI failed", running: "CI pending", passed: "CI passed", neutral: "CI skipped" };
const REVIEW = {
  none: "No review decision", required: "Review required", approved: "Approved",
  changes: "Changes requested", reviewed: "Reviewed", ai_running: "AI review pending",
};

function find(node, id) {
  if (node?.id === id) return node;
  for (const child of node?.children ?? []) {
    const found = find(child, id);
    if (found) return found;
  }
  return null;
}

const clean = (value) => sanitize(value).replace(/\s+/g, " ").trim();
const icon = (name, color) => svg(`mods/pr-flow/${name}.svg`).size(13).flex_none().text_color(color);
const line = (value, color, size = 12) => div().min_w(0).truncate().text_size(size).text_color(color).child(value);

function control(id, label, t, click) {
  return h_flex().id(id).h(25).px(7).gap(4).flex_none().items_center().justify_center()
    .rounded(5).text_size(11).text_color(t.foreground).bg(t.raised).cursor_pointer()
    .hover((s) => s.bg(t.hover)).on_click(click).child(label);
}

function statusOf(pr, t) {
  const ci = ciSummary(pr, { now: 0, headSeenAt: 0 }, STATUS_SETTINGS);
  const review = reviewSummary(pr, ci);
  return {
    label: [CI[ci.kind], REVIEW[review], pr.isDraft ? "Draft" : ""].filter(Boolean).join(" · "),
    color: ci.kind === "failed" || review === "changes" ? t.ansi1
      : ci.kind === "running" || review === "ai_running" ? t.working
      : ci.kind === "passed" ? t.ansi2 : t.muted,
  };
}

export default class PrFlow extends View {
  init(_props, cx) {
    const config = props() ?? {};
    this.toggleOnly = config.toggleOnly === true;
    // section: "tasks" or "prs" shows one half only (three-columns layout);
    // select: a task click sets shared "three-columns.task" instead of opening details.
    this.section = config.section === "tasks" || config.section === "prs" ? config.section : null;
    this.select = config.select === true;
    this.repo = config.repo;
    this.prs = null;
    this.copied = null;
    this.copiedTask = null;
    this.error = false;
    this.busy = false;
    this.dueAt = 0;
    this.refreshRequest = shared(REFRESH_REQUEST);
    this.tasks = null;
    this.taskError = false;
    this.taskBusy = false;
    this.tasksDueAt = 0;
    this.reviewCollapsed = true;
    this.spriteAtlas = {};
    this.spriteKey = null;
    this.spriteLoading = false;
    this.spriteRetryAt = 0;
    this.splitHeight = 0;
    this.splitDrag = null;
    this.splitDraft = null;
    if (this.toggleOnly || checking()) return;
    if (validRepo(this.repo)) this.gh = createGh(exec);
    this.poll(cx);
    cx.timer.every(2500, (cx) => this.poll(cx));
  }

  poll(cx) {
    const request = shared(REFRESH_REQUEST);
    if (request !== this.refreshRequest) {
      this.refreshRequest = request;
      if (this.section !== "tasks") this.refresh(cx);
      if (this.section !== "prs") this.refreshTasks(cx);
    }
    if (!appWindow()?.visible || (this.section !== "tasks" && find(layout(), PANEL)?.hidden)) return;
    if (this.section !== "prs") this.syncSprites(cx);
    if (this.section !== "prs" && Date.now() >= this.tasksDueAt) this.refreshTasks(cx);
    if (this.section !== "tasks" && Date.now() >= this.dueAt) this.refresh(cx);
  }

  refreshTasks(cx) {
    if (this.taskBusy) return;
    this.taskBusy = true;
    cx.spawn(async (cx) => {
      let changed = false;
      try {
        const result = await exec("/usr/bin/python3", [appHome() + "/mods/task-pasture/report", "list"], { timeout: 10_000 });
        if (result.code !== 0) throw new Error("Task reports unavailable");
        const data = JSON.parse(result.stdout);
        if (!Array.isArray(data) || data.some((task) => !validTaskMetadata(task))) {
          throw new Error("Invalid task reports");
        }
        const tasks = data.filter((task) => task.state !== "Closed").map((task) => ({
          id: task.id, title: task.title, state: task.state, box: task.box ?? null,
          bucket: task.bucket, worker_counts: task.worker_counts,
        }));
        changed = this.taskError || JSON.stringify(tasks) !== JSON.stringify(this.tasks);
        this.tasks = tasks;
        this.taskError = false;
      } catch {
        changed = !this.taskError;
        this.taskError = true;
      } finally {
        this.tasksDueAt = Date.now() + TASK_POLL_MS;
        this.taskBusy = false;
        if (changed) cx.notify();
      }
    });
  }

  copyTask(task, cx) {
    try {
      cx.write_to_clipboard(task.id);
    } catch {
      notify({ title: "Couldn’t copy task ID", level: "error" });
      return;
    }
    this.copiedTask = task.id;
    this.taskCopyTimer?.cancel();
    this.taskCopyTimer = cx.timer.after(1500, (cx) => {
      this.copiedTask = null;
      cx.notify();
    });
    cx.notify();
  }

  syncSprites(cx) {
    const saved = shared("task-pasture.spriteAssignments");
    const key = JSON.stringify(saved ?? null);
    if (this.spriteLoading || (key === this.spriteKey && (!this.spriteRetryAt || Date.now() < this.spriteRetryAt))) return;
    this.spriteKey = key;
    this.spriteRetryAt = 0;
    this.spriteAtlas = {};
    if (!saved?.folder || !saved?.tasks) return;
    this.spriteLoading = true;
    cx.spawn(async (cx) => {
      try {
        const result = await exec("/usr/bin/python3", [appHome() + "/mods/pr-flow/sprite_crops.py", appHome(), key], { timeout: 10_000 });
        if (result.code !== 0) throw new Error("Sprite crops unavailable");
        const atlas = JSON.parse(result.stdout);
        if (JSON.stringify(shared("task-pasture.spriteAssignments") ?? null) === key) this.spriteAtlas = atlas;
      } catch {
        this.spriteRetryAt = Date.now() + 30_000;
      } finally {
        this.spriteLoading = false;
        cx.notify();
      }
    });
  }

  taskSprite(task, t) {
    const sprite = this.spriteAtlas[task.id];
    const slot = div().relative().w(40).h(27).flex_none().overflow_hidden();
    if (!sprite) return slot.child(div().absolute().left(15).top(8).size(10)
      .rounded(2).border_1().border_color(t.muted).tooltip("Sprite not assigned yet"));
    // Native pixel quads give exact 1× nearest-neighbor, including on Retina.
    const left = Math.floor((40 - sprite.width) / 2), top = Math.floor((27 - sprite.height) / 2);
    for (const [x, y, width, height, color] of sprite.rects) {
      slot.child(div().absolute().left(left + x).top(top + y).w(width).h(height).bg(color));
    }
    return slot;
  }

  taskRow(task, t) {
    const stateLabel = task.state === "Completed" ? "Ready for review" : clean(task.state);
    const box = clean(task.box ?? "Inbox") || "Inbox";
    const copied = this.copiedTask === task.id;
    const selected = this.select && shared("three-columns.task") === task.id;
    return h_flex().id(`task-${task.id}`).w_full().h(31).flex_none().px(8).gap(6).items_center()
      .rounded(6).bg(selected ? t.selected : t.raised).hover((s) => s.bg(t.hover)).cursor_pointer()
      .when(selected, (el) => el.border_1().border_color(t.accent))
      .tooltip(`${clean(task.title)} · ${stateLabel} · ${box}`)
      .accessibility_label(`Open task ${clean(task.title)}, ${stateLabel}, ${box}`)
      .on_click(() => this.select ? setShared("three-columns.task", task.id)
        : openOverlay({ mod: "task-pasture", kind: "dialog", width: 580, props: { role: "detail", task: task.id } }))
      .child(this.taskSprite(task, t))
      .child(line(clean(task.title) || "Untitled task", t.foreground, 12).flex_1())
      .child(line(box, t.muted, 11).max_w(80).flex_none().tooltip(box))
      .child(h_flex().id(`task-copy-${task.id}`).size(20).flex_none().items_center().justify_center()
        .rounded(3).hover((s) => s.bg(t.selected)).cursor_pointer()
        .tooltip(copied ? "Copied" : `Copy task ID: ${clean(task.id)}`)
        .accessibility_label(copied ? `Copied task ID ${clean(task.id)}` : `Copy task ID ${clean(task.id)}`)
        .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
        .on_click((_e, cx) => { cx.stop_propagation(); this.copyTask(task, cx); })
        .child(icon(copied ? "check" : "copy", copied ? t.done : t.muted)));
  }

  taskSection(t) {
    const list = v_flex().id("task-list").w_full().flex_1().min_h(0)
      .overflow_y_scrollbar().gap(4).p(6);
    const message = this.taskError && this.tasks === null ? "Couldn’t load tasks. Try Refresh."
      : this.tasks === null ? "Loading tasks…" : !this.tasks.length ? "No ongoing tasks." : null;
    if (message) list.child(div().p(8).text_size(12).text_color(t.muted).child(message));
    else for (const group of taskGroups(this.tasks)) {
      const readyForReview = group.bucket === "ready_for_review";
      const header = h_flex().id(`tasks-${group.title}`).h(23).flex_none().px(2).gap(5).items_center()
        .child(line(group.title, t.muted, 11).font_medium().flex_1())
        .child(line(String(group.tasks.length), t.muted, 11).flex_none());
      if (readyForReview) header.cursor_pointer().tooltip("Ready for review")
        .accessibility_label(`${this.reviewCollapsed ? "Show" : "Hide"} tasks ready for review`)
        .on_click((_e, cx) => { this.reviewCollapsed = !this.reviewCollapsed; cx.notify(); })
        .child(line(this.reviewCollapsed ? "›" : "⌄", t.muted, 11).flex_none());
      list.child(header);
      if (!readyForReview || !this.reviewCollapsed) list.children(group.tasks.map((task) => this.taskRow(task, t)));
    }
    return v_flex().id("ongoing-tasks").w_full().flex_1().min_h(0).overflow_hidden()
      .child(h_flex().h(24).flex_none().px(8).gap(5).items_center()
        .child(line("Ongoing tasks", t.muted, 11).flex_1())
        .child(line(this.tasks === null ? "" : String(this.tasks.length), t.muted, 11)))
      .when(this.taskError && this.tasks !== null, (el) => el.child(div().px(8).py(4).text_size(11)
        .text_color(t.blocked).child("Refresh failed. Showing last tasks.")))
      .child(list);
  }

  beginSplit(event, cx) {
    cx.stop_propagation();
    if (event.click_count === 2) {
      this.splitDrag = null;
      this.splitDraft = null;
      setShared(SPLIT_RATIO, 0.5);
      cx.notify();
      return;
    }
    const split = splitSizing(this.splitHeight, shared(SPLIT_RATIO));
    if (!split.available || !Number.isFinite(event.position?.y)) return;
    const configuredZoom = Number(settings().zoom);
    const zoom = Number.isFinite(configuredZoom) && configuredZoom > 0 ? configuredZoom : 1;
    this.splitDraft = null;
    this.splitDrag = { startY: event.position.y / zoom, tasks: split.tasks, zoom };
    cx.notify();
  }

  moveSplit(event, cx) {
    if (!this.splitDrag) return;
    if (event.pressed_button !== "left") { this.endSplit(cx); return; }
    if (!Number.isFinite(event.position?.y)) return;
    const { available } = splitSizing(this.splitHeight, 0.5);
    if (!available) { this.endSplit(cx); return; }
    const delta = event.position.y / this.splitDrag.zoom - this.splitDrag.startY;
    const next = splitSizing(this.splitHeight, (this.splitDrag.tasks + delta) / available).ratio;
    if (next !== this.splitDraft) { this.splitDraft = next; cx.notify(); }
  }

  endSplit(cx) {
    if (!this.splitDrag) return;
    if (this.splitDraft !== null) setShared(SPLIT_RATIO, this.splitDraft);
    this.splitDrag = null;
    this.splitDraft = null;
    cx.notify();
  }

  splitHandle(t) {
    return h_flex().id("task-pr-divider").w_full().h(DIVIDER_HEIGHT).flex_none()
      .items_center().justify_center().border_y(1).border_color(t.border)
      .bg(this.splitDrag ? t.selected : t.surface).hover((s) => s.bg(t.hover)).cursor_row_resize()
      .tooltip("Drag to resize · Double-click for 50/50")
      .accessibility_label("Resize tasks and pull requests; double-click to reset to 50/50")
      .on_mouse_down("left", (event, cx) => this.beginSplit(event, cx))
      .child(div().w(28).h(2).rounded(1).bg(t.muted));
  }

  refresh(cx) {
    if (!this.gh || this.busy) return;
    this.busy = true;
    cx.notify();
    cx.spawn(async (cx) => {
      try {
        this.prs = await this.gh.myOpenPrs(this.repo);
        this.error = false;
      } catch {
        this.error = true;
      } finally {
        this.dueAt = Date.now() + POLL_MS;
        this.busy = false;
        cx.notify();
      }
    });
  }

  openPr(pr, cx) {
    const url = prUrl(this.repo, pr.number);
    if (!url) return;
    try {
      cx.open_url(url);
    } catch {
      notify({ title: "Couldn’t open GitHub", level: "error" });
    }
  }

  copyPr(pr, cx) {
    const url = prUrl(this.repo, pr.number);
    if (!url) return;
    try {
      cx.write_to_clipboard(url);
    } catch {
      notify({ title: "Couldn’t copy GitHub URL", level: "error" });
      return;
    }
    this.copied = pr.number;
    this.copyTimer?.cancel();
    this.copyTimer = cx.timer.after(1500, (cx) => {
      this.copied = null;
      cx.notify();
    });
    cx.notify();
  }

  row(pr, t) {
    const status = statusOf(pr, t);
    const conflict = pr.mergeable === "CONFLICTING" || pr.mergeStateStatus === "DIRTY";
    const comments = pr.reviewThreads;
    const commentColor = comments?.unresolved > 0 ? t.ansi1 : t.muted;
    const commentLabel = comments
      ? `${comments.unresolved}/${comments.total} unresolved review threads`
      : "Review-thread count unavailable";
    const copied = this.copied === pr.number;
    return v_flex().id(`pr-${pr.number}`).w_full().flex_none().px(8).py(8).gap(3)
      .rounded(6).cursor_pointer().bg(copied ? t.selected : t.raised).hover((s) => s.bg(t.hover))
      .accessibility_label(`Copy GitHub URL for pull request #${pr.number}`)
      .on_click((_e, cx) => this.copyPr(pr, cx))
      .child(h_flex().gap(5).min_w(0).items_center()
        .child(div().id(`pr-status-${pr.number}`).size(6).flex_none().rounded(3).bg(status.color)
          .tooltip(status.label).accessibility_label(status.label))
        .child(line(clean(pr.title) || "Untitled pull request", t.foreground, 13)
          .id(`pr-title-${pr.number}`).font_medium().cursor_pointer()
          .hover((s) => s.underline().text_color(t.accent))
          .tooltip("Open on GitHub").accessibility_label(`Open pull request #${pr.number} in browser`)
          .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
          .on_click((_e, cx) => { cx.stop_propagation(); this.openPr(pr, cx); }))
        .child(h_flex().id(`pr-open-${pr.number}`).size(20).flex_none().items_center().justify_center()
          .rounded(3).hover((s) => s.bg(t.selected)).cursor_pointer()
          .tooltip("Open on GitHub").accessibility_label(`Open pull request #${pr.number} in browser`)
          .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
          .on_click((_e, cx) => { cx.stop_propagation(); this.openPr(pr, cx); })
          .child(icon("external", t.muted))))
      .child(h_flex().gap(5).items_center()
        .child(line(`#${pr.number}`, t.muted, 11).flex_none())
        .when(conflict, (el) => el.child(line("Conflict", t.ansi1, 11).flex_none())
          .child(line("·", t.muted, 11).flex_none()))
        .child(h_flex().id(`pr-comments-${pr.number}`).gap(3).items_center().flex_none()
          .tooltip(commentLabel).accessibility_label(commentLabel)
          .child(icon("comments", commentColor))
          .child(line(comments ? String(comments.total) : "?", commentColor, 11)))
        .when(copied, (el) => el.child(line("Copied", t.done, 11).flex_none())));
  }

  render(cx) {
    const t = theme();
    if (this.toggleOnly) {
      const hidden = find(layout(), PANEL)?.hidden;
      return h_flex().size_full().gap(5).px(5).items_center().justify_end().bg(t.chrome)
        .child(control("pr-refresh", "Refresh", t, () => setShared(REFRESH_REQUEST, Date.now())))
        .child(control("pr-flow-toggle", TITLE, t, () => run("layout.toggle", { id: PANEL }))
          .child(div().text_color(t.muted).child(hidden ? "‹" : "›")));
    }

    if (!checking() && appWindow()?.visible && !find(layout(), PANEL)?.hidden && this.section !== "prs") this.syncSprites(cx);
    if (this.section === "tasks") return v_flex().size_full().bg(t.surface).text_color(t.foreground).overflow_hidden().child(this.taskSection(t));

    const count = this.prs?.length;
    const message = !validRepo(this.repo) ? "Missing GitHub repository."
      : this.error && !count ? "Couldn’t load pull requests. Try Refresh."
      : this.prs === null ? "Loading pull requests…"
      : !count ? "You have no open pull requests here." : null;
    const list = v_flex().id("pr-list").w_full().flex_1().min_h(0)
      .overflow_y_scrollbar().gap(4).p(6);
    if (message) list.child(div().p(8).text_size(12).text_color(t.muted).child(message));
    else list.children(this.prs.map((item) => this.row(item, t)));

    const split = splitSizing(this.splitHeight, this.splitDraft ?? shared(SPLIT_RATIO));
    const sections = v_flex().id("task-pr-sections").w_full().flex_1().min_h(0).overflow_hidden()
      .on_size_change((size, cx) => {
        if (Number.isFinite(size.height) && size.height !== this.splitHeight) {
          this.endSplit(cx);
          this.splitHeight = Math.max(0, size.height);
          cx.notify();
        }
      })
      .on_window_mouse_move((event, cx) => this.moveSplit(event, cx))
      .on_window_mouse_up("left", (_event, cx) => this.endSplit(cx))
      .when(Boolean(this.splitDrag), (el) => el.cursor_row_resize())
      .when(this.section !== "prs", (el) => el
        .child(this.taskSection(t).when(this.splitHeight > 0, (el) => el.flex_none().h(split.tasks)))
        .child(this.splitHandle(t)))
      .child(v_flex().id("pull-requests").w_full().flex_1().min_h(0).overflow_hidden()
        .child(h_flex().h(24).flex_none().px(8).gap(5).items_center()
          .child(line(this.repo ?? "", t.muted, 11).flex_1())
          .child(line(count === undefined ? "My open PRs" : `${count}${count === PR_LIMIT ? "+" : ""} open by me`, t.muted, 11)))
        .when(this.error && Boolean(count), (el) => el.child(div().px(8).py(4).text_size(11)
          .text_color(t.blocked).child("Refresh failed. Showing last results.")))
        .child(list));

    return v_flex().size_full().bg(t.surface).rounded(8).border_1().border_color(t.border)
      .overflow_hidden().text_color(t.foreground)
      .child(h_flex().h(36).flex_none().gap(5).px(7).items_center()
        .border_b(1).border_color(t.border)
        .child(h_flex().gap(5).items_center().min_w(0)
          .child(icon("merge", t.muted)).child(line(TITLE, t.foreground, 13).font_semibold()))
        .when(this.busy, (el) => el.child(line("Refreshing…", t.muted, 11))))
      .child(sections);
  }
}
