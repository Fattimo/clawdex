// C2 of the three-columns layout: the selected task's lead.
// props.role "header": a bar above C2 that follows shared("three-columns.task")
//   (set by clicking a box in the task-pasture column) and points C2 at the
//   task's live lead by rewriting the "lead-agent" {terminal} block with
//   layout.set and selecting it in the "lead-stack" stack. Only the header acts.
// props.role "empty": what C2 shows when the task has no live lead.
import { View, div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { props, appHome, checking, exec, terminals, run, shared, openOverlay, theme, window, layout } from "herdr";

const SELECTED = "three-columns.task";
const STACK = "lead-stack", LEAD = "lead-agent", EMPTY = "lead-empty";
const ID = /^[a-z0-9][a-z0-9_-]{0,95}$/;

async function show(id) {
  const r = await exec("/usr/bin/python3", [appHome() + "/mods/task-pasture/report", "show", id]);
  if (r.code !== 0) throw new Error(r.stderr.trim() || "report show failed");
  return JSON.parse(r.stdout);
}

// The task's live lead: a terminal labelled role=lead task=<id>, else an
// attached role=lead worker (newest first) whose terminal is live.
export function findLead(id, task, all) {
  const live = all.filter(t => t.state === "live");
  const labelled = live.filter(t => t.labels?.role === "lead" && t.labels?.task === id);
  if (labelled.length) return labelled.sort((a, b) => (b.created_ms || 0) - (a.created_ms || 0))[0];
  for (const w of task?.workers || []) {
    if (w.role !== "lead" || w.status === "stopped") continue;
    const t = live.find(t => (w.name && t.name === w.name) || t.address === w.address);
    if (t) return t;
  }
  return null;
}

function findNode(node, id) {
  if (!node || typeof node !== "object") return null;
  if (node.id === id) return node;
  for (const child of node.children || []) { const hit = findNode(child, id); if (hit) return hit; }
  return null;
}

const statusColor = (t, s) => ({ working: t.working, blocked: t.blocked, done: t.done, idle: t.idle }[s] || t.unknown);

export default class TaskLead extends View {
  init(_props, cx) {
    this.role = props()?.role || "header";
    this.task = null; this.taskFor = null; this.error = ""; this.applied = null;
    if (checking() || this.role === "orchestrator" || this.role === "boxes") return;
    this.load(cx);
    this.poll = cx.timer.every(5000, cx => { if (window()?.visible !== false) this.load(cx); });
  }

  load(cx) {
    const id = shared(SELECTED);
    if (typeof id !== "string" || !ID.test(id) || this.loading) return;
    this.loading = true;
    cx.spawn(async cx => {
      try { this.task = await show(id); this.taskFor = id; this.error = ""; }
      catch (e) { this.error = String(e); }
      finally { this.loading = false; cx.notify(); }
    });
  }

  // Point C2 at the lead. Runs from render (live data changes re-render), but
  // only issues commands when the target changes, so it never fights a click.
  // The lead block is a plain {terminal} block: layout.set rewrites its
  // address, so C2 shows exactly that terminal (an {agent:"focused"} block
  // falls back to the focused pane's agent, which can be the orchestrator).
  sync(id, lead) {
    if (this.role !== "header" || checking()) return;
    const want = id ? (lead ? LEAD + ":" + lead.address : EMPTY + ":" + id) : EMPTY;
    if (want === this.applied) return;
    this.applied = want;
    if (lead) {
      const tree = JSON.parse(JSON.stringify(layout() || null));
      const stack = findNode(tree, STACK), block = findNode(tree, LEAD);
      if (stack && block && (block.content?.terminal !== lead.address || stack.active !== LEAD)) {
        block.content = { terminal: lead.address };
        stack.active = LEAD;
        run("layout.set", { layout: tree });
      }
    }
    run("layout.select", { stack: STACK, child: lead ? LEAD : EMPTY });
  }

  details(id) {
    const key = "task-pasture:detail:" + id;
    openOverlay({ mod: "task-pasture", kind: "dialog", key, width: 580, props: { role: "detail", task: id, detailKey: key } });
  }

  // C1's bar: the orchestrator terminal named in props, leaving room for the
  // macOS window buttons on the left.
  orchestrator(t) {
    const address = props()?.terminal, term = terminals().find(x => x.address === address);
    const status = term?.state === "live" ? term.status || "idle" : "not running";
    return h_flex().id("root").size_full().pl(84).pr(12).gap(10).items_center().bg(t.chrome).text_size(12).text_color(t.foreground)
      .border_b_1().border_color(t.border)
      .child(div().flex_none().w(8).h(8).rounded(4).bg(term?.state === "live" ? statusColor(t, status) : t.dim))
      .child(div().flex_1().min_w(0).truncate().font_semibold().child("Orchestrator"))
      .child(div().flex_none().text_color(t.muted).text_size(11).child((address || "?") + " · " + status));
  }

  // The boxes column's bar: Pokebox / List, the children of the "boxes-stack" stack.
  boxes(t) {
    const stack = findNode(layout(), "boxes-stack");
    const active = stack?.active || "pokebox";
    const tab = (child, label) => div().id("view-" + child).px(10).py(3).rounded(5).text_size(12)
      .bg(active === child ? t.selected : t.chrome).text_color(active === child ? t.foreground : t.muted)
      .when(active === child, el => el.font_semibold())
      .cursor_pointer().hover(s => s.bg(t.hover))
      .on_click(() => run("layout.select", { stack: "boxes-stack", child }))
      .child(label);
    return h_flex().id("root").size_full().px(10).gap(4).items_center().bg(t.chrome).text_color(t.foreground)
      .border_b_1().border_color(t.border)
      .child(div().flex_1().text_size(12).font_semibold().child("Tasks"))
      .child(h_flex().gap(2).p(2).rounded(7).border_1().border_color(t.border)
        .child(tab("pokebox", "Pokebox")).child(tab("list", "List")));
  }

  render(cx) {
    const t = theme();
    if (this.role === "orchestrator") return this.orchestrator(t);
    if (this.role === "boxes") return this.boxes(t);
    const id = shared(SELECTED);
    const valid = typeof id === "string" && ID.test(id);
    if (valid && this.taskFor !== id && !checking()) this.load(cx);
    const task = valid && this.taskFor === id ? this.task : null;
    const lead = valid ? findLead(id, task, terminals()) : null;
    this.sync(valid ? id : null, lead);
    return this.role === "empty" ? this.empty(t, valid ? id : null, task, lead) : this.header(t, valid ? id : null, task, lead);
  }

  header(t, id, task, lead) {
    const status = lead?.status || "live";
    return h_flex().id("root").size_full().px(12).gap(10).items_center().bg(t.chrome).text_size(12).text_color(t.foreground)
      .border_b_1().border_color(t.border)
      .child(div().flex_none().w(8).h(8).rounded(4).bg(lead ? statusColor(t, status) : t.dim))
      .child(div().flex_1().min_w(80).truncate().font_semibold().tooltip(task?.title || id || "").child(id ? (task?.title || id) : "No task selected"))
      .when(!!task, el => el.child(div().flex_none().px(6).py(1).rounded(4).bg(t.raised).text_color(t.muted).text_size(11).child(task.state)))
      .child(div().min_w(0).max_w(220).truncate().text_color(t.muted).text_size(11)
        .tooltip(lead ? (lead.name || "lead") + " · " + lead.address : "")
        .child(!id ? "pick a box →" : lead ? lead.address + " · " + status : "no live lead"))
      .when(!!id, el => el.child(div().id("details").flex_none().px(8).py(2).rounded(5).border_1().border_color(t.border)
        .text_size(11).cursor_pointer().hover(s => s.bg(t.hover)).on_click(() => this.details(id)).child("Details")));
  }

  empty(t, id, task, lead) {
    const box = v_flex().id("root").size_full().items_center().justify_center().p(24).bg(t.background).text_color(t.foreground);
    if (!id) return box.child(v_flex().max_w(420).gap(8).items_center()
      .child(div().text_size(15).font_semibold().child("No task selected"))
      .child(div().text_size(12).text_color(t.muted).text_center().child("Click a task box in the middle column to talk to its lead here.")));
    const rows = [];
    const line = (label, text, color) => text && rows.push(v_flex().gap(2)
      .child(div().text_size(10).text_color(t.dim).child(label))
      .child(div().text_size(12).text_color(color || t.foreground).child(String(text).slice(0, 600))));
    line("STATUS", task ? task.state + (task.waiting_on ? " · waiting on " + task.waiting_on : "") : this.error ? "Couldn't load: " + this.error : "Loading…");
    line("BLOCKER", task?.blocker, t.blocked);
    line("LATEST", task?.progress || task?.result);
    return box.child(v_flex().w_full().max_w(520).gap(14)
      .child(div().text_size(16).font_semibold().child(task?.title || id))
      .child(div().px(10).py(8).rounded(6).bg(t.raised).text_size(12).text_color(t.muted)
        .child(lead ? "Lead is starting…" : "This task has no live lead. Ask the orchestrator (above) to start " + id + "-lead, or to resume it from `report show " + id + "`."))
      .children(rows)
      .child(h_flex().child(div().id("details").px(10).py(4).rounded(6).border_1().border_color(t.border).text_size(12)
        .cursor_pointer().hover(s => s.bg(t.hover)).on_click(() => this.details(id)).child("Open task details"))));
  }
}
