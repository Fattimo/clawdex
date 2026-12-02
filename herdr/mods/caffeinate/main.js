import { View, svg } from "gpui-kit";
import { h_flex } from "gpui-base";
import { appHome, checking, exec, nextCommand, notify, theme } from "herdr";

export default class Caffeinate extends View {
  init(_props, cx) {
    this.state = { active: false, minutes: 0 };
    this.queue = [];
    this.busy = false;
    this.closing = false;
    if (checking()) return;
    this.enqueue("status", cx);
    cx.timer.every(5000, cx => {
      if (!this.busy) this.enqueue("status", cx);
    });
    cx.spawn(async cx => {
      for (;;) {
        const action = await nextCommand();
        if (action === "extend" || action === "stop") this.enqueue(action, cx);
      }
    });
  }

  async invoke(action) {
    const result = await exec("/usr/bin/python3", [appHome() + "/mods/caffeinate/control.py", action], { timeout: 5000 });
    if (result.code !== 0) throw new Error(result.stderr.trim() || "Caffeinate control failed");
    return JSON.parse(result.stdout);
  }

  enqueue(action, cx) {
    if (this.closing || checking()) return;
    this.queue.push(action);
    if (this.busy) return;
    this.busy = true;
    cx.spawn(async cx => {
      try {
        while (this.queue.length && !this.closing) {
          const action = this.queue.shift();
          try {
            this.state = await this.invoke(action);
            if (this.closing) await this.invoke("stop");
          } catch (error) {
            if (!this.closing) notify({ title: "Cannot keep Mac awake", body: String(error), level: "error" });
          }
          if (!this.closing) cx.notify();
        }
      } finally {
        this.busy = false;
      }
    });
  }

  async close() {
    this.closing = true;
    this.queue = [];
    if (!checking()) await this.invoke("stop");
  }

  render() {
    const t = theme();
    const active = this.state?.active;
    const label = active ? `${this.state.minutes}m` : "Awake";
    const button = (id, text, tooltip, enabled, action) => h_flex().id(id).w(25).h(25)
      .flex_none().items_center().justify_center().rounded(5).bg(t.raised)
      .text_color(enabled ? t.muted : t.dim).cursor_pointer()
      .hover(s => { if (enabled) s.bg(t.hover).text_color(t.foreground); })
      .active(s => { if (enabled) s.bg(t.selected); })
      .tooltip(tooltip).accessibility_label(tooltip).child(text)
      .on_click((_event, cx) => { if (enabled) this.enqueue(action, cx); });
    return h_flex().size_full().items_center().px(5).gap(4).bg(t.chrome).text_size(11)
      .child(h_flex().id("caffeinate-label").flex_1().min_w(0).h(25).px(7).gap(4)
        .items_center().justify_center().rounded(5).bg(t.raised)
        .text_color(active ? t.foreground : t.muted).cursor_pointer()
        .hover(s => s.bg(t.hover)).active(s => s.bg(t.selected))
        .child(svg("mods/caffeinate/cup.svg").size(13).flex_none().text_color(active ? t.accent : t.muted))
        .child(label)
        .tooltip(active ? `Keeping Mac awake · ${this.state.minutes} minutes remaining` : "Keep Mac awake for 60 minutes")
        .accessibility_label(active ? `${this.state.minutes} minutes remaining` : "Keep Mac awake for 60 minutes")
        .on_click((_event, cx) => { if (!active) this.enqueue("extend", cx); }))
      .child(button("caffeinate-plus", "+", "Add 60 minutes", true, "extend"))
      .child(button("caffeinate-stop", "−", "Stop keeping Mac awake", active, "stop"));
  }
}
