import { View, div } from "gpui-kit";
import { h_flex } from "gpui-base";
import { appHome, checking, exec, theme, window } from "herdr";

export default class WeeklyQuota extends View {
  init(_props, cx) {
    this.values = {};
    this.pending = new Set();
    this.failed = new Set();
    if (checking()) return;
    for (const [provider, interval] of [["claude", 600000], ["codex", 180000]]) {
      this.refresh(provider, cx);
      cx.timer.every(interval, cx => {
        if (window()?.visible) this.refresh(provider, cx);
      });
    }
    cx.timer.every(30000, cx => {
      if (window()?.visible) {
        for (const provider of this.failed) this.refresh(provider, cx);
      }
    });
  }

  refresh(provider, cx) {
    if (this.pending.has(provider)) return;
    this.pending.add(provider);
    cx.spawn(async cx => {
      try {
        const helper = appHome() + "/mods/weekly-quota/usage.py";
        const result = await exec("/usr/bin/python3", [helper, provider], { timeout: 22000 });
        const value = JSON.parse(result.stdout);
        if (Number.isFinite(value) && value >= 0 && value <= 100) {
          this.values[provider] = value;
          this.failed.delete(provider);
        } else {
          this.failed.add(provider);
        }
      } catch {
        this.failed.add(provider);
      } finally {
        this.pending.delete(provider);
        cx.notify();
      }
    });
  }

  meter(value, color, t) {
    const track = div().w(36).h(4).rounded(2).bg(t.border);
    if (value > 0) track.child(div().w(36 * value / 100).h(4).rounded(2).bg(color));
    return h_flex().items_center().gap(5).child(track)
      .child(div().w(32).child(value == null ? "—" : value + "%"));
  }

  render() {
    const t = theme();
    return h_flex().size_full().items_center().px(10).gap(10).bg(t.chrome)
      .border_b(1).border_color(t.border).text_size(11).text_color(t.foreground)
      .child(this.meter(this.values.claude, "#ff9230", t))
      .child(this.meter(this.values.codex, "#449fff", t));
  }
}
