import { View, div, image, svg } from "gpui-kit";
import { h_flex, v_flex, InputState, Input } from "gpui-base";
import { props, appHome, checking, exec, hc, terminals, run, window, openOverlay, closeOverlay, nextCommand, shared, setShared, settings } from "herdr";

import * as fs from "fs/promises";

const folder = "mods/task-pasture/";
const ink = "#293c34", paper = "#fff9ea", muted = "#6b7768";
const bucketOrder = ["needs_you", "in_flight", "ready_for_review", "waiting", "stalled"];
const slotStyles = {
  needs_you: { fill: "#efb5ad", edge: "#b64248", badge: "!", label: "Needs you" },
  in_flight: { fill: "#f3e6b7", edge: "#b38a38", badge: "", label: "In flight" },
  ready_for_review: { fill: "#c4dce9", edge: "#668eae", badge: "✓", label: "Ready for review" },
  waiting: { fill: "#d9e4cc", edge: "#9eae87", badge: "clock", label: "Waiting" },
  stalled: { fill: "#d6ddd7", edge: "#a7b5ab", badge: "zz", label: "Stalled" },
};
const wallpapers = [
  { name: "leaves", bg: "#dfece3", bar: "#21733c", dark: "#18532c", tile: "#c6e2cf", pattern: "#21733c" },
  { name: "waves", bg: "#dfe3ec", bar: "#2454b2", dark: "#122a59", tile: "#c6cfe2", pattern: "#2454b2" },
  { name: "dots", bg: "#dfe7ec", bar: "#156b9d", dark: "#0d405e", tile: "#c6d7e2", pattern: "#156b9d" },
  { name: "stripes", bg: "#e6dfec", bar: "#7038a8", dark: "#361b50", tile: "#d4c6e2", pattern: "#7038a8" },
  { name: "checks", bg: "#dfece9", bar: "#187b63", dark: "#125947", tile: "#c6e2db", pattern: "#187b63" },
  { name: "stars", bg: "#ecdfea", bar: "#a42d8e", dark: "#541749", tile: "#e2c6dc", pattern: "#a42d8e" },
  { name: "bricks", bg: "#ece4df", bar: "#a04d1c", dark: "#5b2c10", tile: "#e2d0c6", pattern: "#a04d1c", repeat: 28 },
  { name: "grass", bg: "#e7ecdf", bar: "#557e1b", dark: "#3b5813", tile: "#d6e2c6", pattern: "#557e1b" },
  { name: "rings", bg: "#e0dfec", bar: "#3d32ae", dark: "#1d1853", tile: "#c8c6e2", pattern: "#3d32ae" },
  { name: "diamonds", bg: "#eadfec", bar: "#9033a3", dark: "#481a51", tile: "#ddc6e2", pattern: "#9033a3" },
  { name: "zigzags", bg: "#dfebec", bar: "#11757e", dark: "#0d575e", tile: "#c6dfe2", pattern: "#11757e" },
  { name: "crosses", bg: "#ecebdf", bar: "#786f12", dark: "#5d570e", tile: "#e2dfc6", pattern: "#786f12" },
  { name: "petals", bg: "#ecdfe6", bar: "#a52766", dark: "#571436", tile: "#e2c6d4", pattern: "#a52766" },
  { name: "clouds", bg: "#ece7df", bar: "#926316", dark: "#5d3f0e", tile: "#e2d7c6", pattern: "#926316", repeat: 56 },
  { name: "scales", bg: "#e0ecdf", bar: "#31792a", dark: "#204f1c", tile: "#c8e2c6", pattern: "#31792a", repeat: 28 },
  { name: "grid", bg: "#ebecdf", bar: "#646d2c", dark: "#464c1f", tile: "#dee2c6", pattern: "#646d2c" },
];
// Reserved for Misc; deliberately outside the assignable wallpaper pool.
const miscWallpaper = { bg: "#e6e7e8", bar: "#59636b", dark: "#38434b", tile: "#cdd1d3", pattern: "#59636b" };
const wallpaperStateKey="task-pasture.wallpaperAssignments";
const boxTypeStateKey="task-pasture.boxTypes";
const typeNames=["normal","fire","water","grass","electric","ice","fighting","poison","ground","flying","psychic","bug","rock","ghost","dragon","dark","steel","fairy"];
const spriteScales=[1.5];
function assignBoxTypes(tasks,saved={}) {
  const source=saved&&typeof saved==="object"?saved:{},archived=new Map();
  for(const [name,type]of Object.entries(source))if(typeNames.includes(type)){const key=boxKey(name);if(key&&!archived.has(key))archived.set(key,type);}
  const visible=reconcileBoxOrder(tasks,[]),used=new Set(),pending=[];
  for(const key of visible){const type=archived.get(key);if(type&&!used.has(type))used.add(type);else pending.push(key);}
  const reserved=new Set(archived.values());
  for(const key of pending){
    const start=hash(key)%typeNames.length,choices=typeNames.map((_,n)=>typeNames[(start+n)%typeNames.length]);
    const type=choices.find(t=>!used.has(t)&&!reserved.has(t))??choices.find(t=>!used.has(t))??choices[0];
    archived.set(key,type);used.add(type);reserved.add(type);
  }
  return Object.fromEntries(archived);
}
// Square slot that holds the uncropped 68x56 box at this scale plus its label.
function slotFor(scale) { return Math.max(Math.round(68*scale)+12,Math.round(56*scale)+24); }
const fallback = folder + "sprites/50-monsters";
function appPath(value) {
  if (typeof value !== "string" || !value || value.includes("\\") || value.split("/").includes("..")) throw new Error("Sprite paths must stay inside the app folder");
  const relative = value.startsWith(appHome() + "/") ? value.slice(appHome().length + 1) : value;
  if (relative.startsWith("/")) throw new Error("Sprite paths must stay inside the app folder");
  return relative.replace(/\/+/g, "/").replace(/\/$/, "");
}
function latestReport(task, recency) {
  const cached=recency[task.id]||{};
  const seq=task.latest_report_seq??cached.seq??0;
  const at=task.latest_report_at||task.updated_at||cached.at||"";
  return {seq:Number.isSafeInteger(seq)?seq:0, at:String(at)};
}
const boxOrderKey="task-pasture.boxOrder";
function boxKey(name) { return name.trim().normalize("NFKC").toLowerCase(); }
function taskBoxName(task) { return typeof task.box==="string"&&task.box.trim()?task.box.trim():"Inbox"; }
function reconcileBoxOrder(tasks,saved) {
  const live=new Set(tasks.filter(t=>t.state!=="Closed").map(t=>boxKey(taskBoxName(t)))),seen=new Set(),order=[];
  for(const name of [...(Array.isArray(saved)?saved:[]),...live]) {
    if(typeof name!=="string")continue;
    const key=boxKey(name);
    if(live.has(key)&&!seen.has(key)){seen.add(key);order.push(key);}
  }
  return order.filter(key=>key!=="misc").concat(live.has("misc")?["misc"]:[]);
}
function canMoveBox(order,index,step) {
  const target=index+step;
  return (step===-1||step===1)&&index>=0&&index<order.length&&target>=0&&target<order.length
    &&order[index]!=="misc"&&order[target]!=="misc";
}
function assignBoxWallpapers(tasks,saved={}) {
  const archived=new Map(),source=saved&&typeof saved.assignments==="object"&&saved.assignments? saved.assignments:{};
  for(const [name,index]of Object.entries(source))if(Number.isInteger(index)&&index>=0&&index<wallpapers.length){const key=boxKey(name);if(key&&!archived.has(key))archived.set(key,index);}
  const visible=reconcileBoxOrder(tasks,[]),live=new Set(visible),priority=[],seen=new Set();
  for(const name of [...(Array.isArray(saved?.visible)?saved.visible:[]),...visible]){
    if(typeof name!=="string")continue;const key=boxKey(name);if(live.has(key)&&!seen.has(key)){seen.add(key);priority.push(key);}
  }
  const used=new Set(),pending=[];
  for(const key of priority){const index=archived.get(key);if(index!==undefined&&!used.has(index))used.add(index);else pending.push(key);}
  const reserved=new Set(archived.values());
  for(const key of pending){
    const start=hash(key)%wallpapers.length;
    const choices=Array.from({length:wallpapers.length},(_,n)=>(start+n)%wallpapers.length);
    const index=choices.find(n=>!used.has(n)&&!reserved.has(n))??choices.find(n=>!used.has(n))??start;
    archived.set(key,index);used.add(index);reserved.add(index);
  }
  return {assignments:Object.fromEntries(archived),visible};
}
function boxTitleWidth(name,count,font=11) {
  // Reserve the two edge arrows, count pill, gaps, and a conservative text width.
  const text=Array.from(name).reduce((sum,c)=>sum+(/[MW@#%]/.test(c)?.9:/[ilI1 .]/.test(c)?.38:.66)*font,0);
  return Math.ceil(text+String(count).length*font*.6+67);
}
// Pokésprite boxes are mostly empty: most creatures sit in the middle-bottom third, feet near y=54 of 56.
// Zoom the whole box uniformly (relative sizes stay true), keep the feet just above the label,
// and let the slot clip the few very large creatures.
const spriteZoom=1.5,feetY=54;
function spritePlacement(slotSize,zoom,font) {
  const w=Math.round(68*zoom),h=Math.round(56*zoom);
  return {w,h,spriteX:Math.floor((slotSize-w)/2),spriteY:Math.round(slotSize-22-feetY*zoom),labelY:slotSize-17,width:slotSize-6,font,spriteScale:zoom};
}
function layoutBoxes(tasks,width,height,_metrics={},recency={},savedOrder=[],types={},zoom=1,scale=1) {
  const W=Math.max(1,width),H=Math.max(1,height),byName=new Map();
  for(const task of tasks){if(task.state==="Closed")continue;const name=taskBoxName(task),key=boxKey(name);
    if(!byName.has(key))byName.set(key,{name,key,items:[]});byName.get(key).items.push(task);}
  const order=reconcileBoxOrder(tasks,savedOrder),boxes=order.map(key=>byName.get(key));
  const top=0,titleH=26,bottom=7,boxH=Math.max(1,H-top-bottom),innerH=Math.max(1,boxH-titleH-12),slotGap=4;
  const minSlot=slotFor(scale),maxSlot=minSlot+10;
  const rows=Math.max(1,Math.floor((innerH+slotGap)/(minSlot+slotGap)));
  let slotSize=Math.max(minSlot,Math.min(maxSlot,Math.floor((innerH-slotGap*(rows-1))/rows)));
  let gap=8,pad=8,titleFont=12;
  for(const box of boxes){
    box.type=types[box.key]||"";
    box.items.sort((a,b)=>{const ai=bucketOrder.indexOf(a.bucket),bi=bucketOrder.indexOf(b.bucket),rank=(ai<0?bucketOrder.length:ai)-(bi<0?bucketOrder.length:bi);if(rank)return rank;
      const at=latestReport(a,recency),bt=latestReport(b,recency);return bt.seq-at.seq||bt.at.localeCompare(at.at)||a.id.localeCompare(b.id);});
    box.cols=Math.ceil(box.items.length/rows);box.rows=rows;box.gridWidth=box.cols*slotSize+Math.max(0,box.cols-1)*slotGap;
  }
  const minima=()=>boxes.map(box=>Math.max(boxTitleWidth(box.name,box.items.length,titleFont),box.gridWidth+2*pad));
  let available=W-16-gap*Math.max(0,boxes.length-1),mins=minima();
  if(mins.reduce((a,b)=>a+b,0)>available){gap=3;pad=4;titleFont=10;available=W-16-gap*Math.max(0,boxes.length-1);mins=minima();}
  while(slotSize>minSlot&&mins.reduce((a,b)=>a+b,0)>available){
    slotSize--;
    for(const box of boxes)box.gridWidth=box.cols*slotSize+Math.max(0,box.cols-1)*slotGap;
    mins=minima();
  }
  const minTotal=mins.reduce((a,b)=>a+b,0),extra=Math.max(0,available-minTotal);
  const positions=new Map();let x=8,remaining=available;
  boxes.forEach((box,index)=>{
    box.x=x;box.y=top;box.w=index===boxes.length-1?remaining:Math.floor(mins[index]+extra/Math.max(1,boxes.length));box.h=boxH;box.titleFont=titleFont;box.titleMin=boxTitleWidth(box.name,box.items.length,titleFont);box.slots=[];remaining-=box.w;
    const startX=Math.round(x+(box.w-box.gridWidth)/2),gridH=rows*slotSize+(rows-1)*slotGap,startY=top+titleH+6+Math.max(0,Math.floor((innerH-gridH)/2));
    for(let col=0;col<box.cols;col++)for(let row=0;row<rows;row++){
      const task=box.items[col*rows+row],slot={x:startX+col*(slotSize+slotGap),y:startY+row*(slotSize+slotGap),w:slotSize,h:slotSize,task};box.slots.push(slot);
      if(task)positions.set(task.id,{x:slot.x,y:slot.y,size:slotSize,...spritePlacement(slotSize,zoom,titleFont===10?9:10),box:box.name,bucket:task.bucket});
    }
    x+=box.w+gap;
  });
  return {boxes,positions,rows,slotSize,W,H,scale:1,fits:minTotal<=available&&rows*slotSize+(rows-1)*slotGap<=innerH,usedWidth:boxes.length?x-gap+8:0,order};
}
function layoutBoxesVertical(tasks,width,height,_metrics={},recency={},savedOrder=[],types={},zoom=1,scale=1) {
  const W=Math.max(1,width),H=Math.max(1,height),byName=new Map();
  for(const task of tasks){if(task.state==="Closed")continue;const name=taskBoxName(task),key=boxKey(name);
    if(!byName.has(key))byName.set(key,{name,key,items:[]});byName.get(key).items.push(task);}
  const order=reconcileBoxOrder(tasks,savedOrder),boxes=order.map(key=>byName.get(key));
  const outer=12,pad=10,gap=10,titleH=26,slotGap=4,boxW=Math.max(1,W-outer*2),innerW=Math.max(1,boxW-pad*2);
  const minSlot=slotFor(scale),maxSlot=minSlot+10;
  const cols=Math.max(1,Math.floor((innerW+slotGap)/(minSlot+slotGap)));
  const slotSize=Math.max(minSlot,Math.min(maxSlot,Math.floor((innerW-slotGap*(cols-1))/cols)));
  const positions=new Map();let y=outer;
  for(const box of boxes){
    box.type=types[box.key]||"";
    box.items.sort((a,b)=>{const ai=bucketOrder.indexOf(a.bucket),bi=bucketOrder.indexOf(b.bucket),rank=(ai<0?bucketOrder.length:ai)-(bi<0?bucketOrder.length:bi);if(rank)return rank;
      const at=latestReport(a,recency),bt=latestReport(b,recency);return bt.seq-at.seq||bt.at.localeCompare(at.at)||a.id.localeCompare(b.id);});
    box.cols=cols;box.rows=Math.max(1,Math.ceil(box.items.length/cols));
    box.gridWidth=cols*slotSize+(cols-1)*slotGap;
    box.x=outer;box.y=y;box.w=boxW;box.h=titleH+22+box.rows*slotSize+(box.rows-1)*slotGap;
    box.titleFont=13;box.titleMin=boxTitleWidth(box.name,box.items.length,box.titleFont);box.slots=[];
    const startX=Math.round(box.x+(box.w-box.gridWidth)/2),startY=y+titleH+10;
    for(let index=0;index<box.items.length;index++){
      const task=box.items[index],col=index%cols,row=Math.floor(index/cols);
      const slot={x:startX+col*(slotSize+slotGap),y:startY+row*(slotSize+slotGap),w:slotSize,h:slotSize,task};box.slots.push(slot);
      positions.set(task.id,{x:slot.x,y:slot.y,size:slotSize,...spritePlacement(slotSize,zoom,10.5),box:box.name,bucket:task.bucket});
    }
    y+=box.h+gap;
  }
  const usedHeight=boxes.length?y-gap+outer:0;
  return {boxes,positions,slotSize,W,H,scale:1,fits:usedHeight<=H,usedHeight,order};
}
async function report(...args) {
  const result = await exec("/usr/bin/python3", [appHome() + "/" + folder + "report", ...args]);
  if (result.code !== 0) throw new Error(result.stderr.trim() || "Report failed");
  return JSON.parse(result.stdout);
}
const hash = value => { let h = 0; for (const c of value) h = (Math.imul(h, 31) + c.charCodeAt(0)) >>> 0; return h; };
const button = (id, label, click, active = false) => div().id(id).rounded(6).px(10).py(5)
  .bg(active ? ink : "#ecebdf").text_color(active ? paper : ink).text_size(12)
  .cursor_pointer().hover(s => s.bg(active ? "#476353" : "#dedfce")).on_click(click).child(label);

// Liveness belongs to the reporter. Null explicitly means hc is unavailable.
function liveTask(task, live) {
  return { inFlight: task.bucket === "in_flight", stalled: task.bucket === "stalled", needsYou: ["needs_you", "ready_for_review"].includes(task.bucket),
    workers: (task.workers || []).map(w => ({ ...w, terminal: live.find(t => w.name && t.name === w.name) })) };
}
function shortTitle(title) {
  const words = title.split(/\s+/); let result = "";
  for (const word of words) { if (result && (result + " " + word).length > 26) break; result += (result ? " " : "") + word; }
  return result || title.slice(0, 26);
}
function taskHoverText(task) {
  const reason=task.bucket==="waiting"&&typeof task.waiting_on==="string"?task.waiting_on.trim():"";
  return task.title+(reason?"\n"+reason:"");
}
function detailKey(id) { return "task-pasture:detail:" + id; }
function inspect(task) {
  const key = detailKey(task.id), now = Date.now(), existing = shared(key);
  // Native keys deduplicate windows, but dialogs need their own live owner.
  if (existing?.overlay && now - existing.lastSeen < 5000) {
    setShared(key, { ...existing, request: (existing.request || 0) + 1 });
    return existing.overlay;
  }
  if (existing?.overlay) closeOverlay(existing.overlay);
  const overlay = openOverlay({ mod: "task-pasture", kind: "dialog", key, width: 580,
    props: { role: "detail", task: task.id, detailKey: key } });
  setShared(key, { overlay, lastSeen: now, request: 0 });
  return overlay;
}
function historySentence(event) {
  if (/^(worker|link)-/.test(event.action)) {
    try {
      const data = JSON.parse(event.message), item = data.after || data.before || {};
      if (event.action.startsWith("worker-")) return ({ "worker-attach": "Joined", "worker-update": "Updated", "worker-stop": "Stopped" }[event.action] || "Updated") + " worker " + (item.name || item.address || "record") + (item.role ? " · " + item.role : "") + ".";
      return (event.action === "link-remove" ? "Removed" : "Added") + " " + (item.type || "reference") + " link: " + (item.label || item.url || "reference");
    } catch (_) { return "Updated task metadata."; }
  }
  if (event.action === "import") return "Imported the existing task.";
  return ({ create: "Planned", progress: "Progress", blocker: "Needs you", resume: "Resumed", reopen: "Reopened", complete: "Completed", close: "Closed" }[event.action] || "Updated") + ": " + event.message.replace(/\s+/g, " ");
}
export default class TaskPasture extends View {
  init(_props, cx) {
    this.width = 1100; this.height = 237; this.preview=Array.isArray(props()?.wallpaperPreview); this.tasks=this.preview?props().wallpaperPreview:[]; this.recency = {}; this.reportSignatures = {}; this.boxWallpapers = shared("task-pasture.boxWallpapers") || {}; this.boxOrder = shared(boxOrderKey) || []; this.spriteFiles = []; this.assignments = {}; this.spriteFolder = fallback; this.names = {}; this.metrics = {}; this.spriteTypes = {}; this.scaleCaches = {}; this.boxTypes = shared(boxTypeStateKey) || {};
    this.taskId = props()?.task; this.error = ""; this.historyOpen = false; this.copiedTask = null; this.copyHovered = null;
    this.message = InputState.new({ placeholder: "Message this worker…" });
    this.message.on("submit", (_e, cx) => this.sendMessage(cx));
    if (checking()) return;
    // Older callers (including the sidebar) enter without a key. Canonicalize
    // before rendering, so repeated requests share the same native dialog.
    if (props()?.role === "detail" && this.taskId && props()?.detailKey !== detailKey(this.taskId)) {
      closeOverlay(props().overlay);
      inspect({ id: this.taskId });
      this.redirected = true;
      return;
    }
    if(this.preview){this.boxOrder=reconcileBoxOrder(this.tasks,this.boxOrder);this.reconcileWallpapers();this.reconcileTypes();this.loadSprites(cx);return;}
    if (this.taskId && props()?.role === "detail") this.ownDetail(cx);
    this.loadSprites(cx); this.refresh(cx); this.startPolling(cx);
    if (this.taskId || props()?.role === "closed") return;
    cx.spawn(async cx => { for (;;) {
      const command = await nextCommand();
      if (command === "closed") this.openClosed();
      if(command==="wallpaper-preview")this.openWallpaperPreview();
      if(command==="clear-hover"){this.hovered=null;this.copyHovered=null;}
      const move=/^move-box-(left|right)-(.+)$/.exec(command);
      if(move)this.moveBox(move[2],move[1]==="left"?-1:1,cx);
      if (/^inspect[:-][a-z0-9][a-z0-9_-]{0,95}$/.test(command)) inspect({ id: command.slice(8) });
      cx.notify();
    } });
  }
  ownDetail(cx) {
    this.detailOverlay = props().overlay;
    this.detailFocus = cx.focus_handle();
    this.detailFocus.focus();
    const key = detailKey(this.taskId), record = shared(key);
    this.focusRequest = record?.request || 0;
    setShared(key, { overlay: this.detailOverlay, lastSeen: Date.now(), request: this.focusRequest });
    this.detailTimer = cx.timer.every(200, () => {
      const current = shared(key);
      if (current?.overlay !== this.detailOverlay) return;
      if (current.request !== this.focusRequest) {
        this.focusRequest = current.request;
        this.detailFocus.focus();
      }
      const now = Date.now();
      if (now - current.lastSeen >= 1000) setShared(key, { ...current, lastSeen: now });
    });
  }
  close() {
    this.detailTimer?.cancel();
    if (this.detailOverlay && shared(detailKey(this.taskId))?.overlay === this.detailOverlay)
      setShared(detailKey(this.taskId), null);
  }
  startPolling(cx) {
    if (this.preview || this.poll || checking() || window()?.visible === false) return;
    this.poll = cx.timer.every(5000, cx => {
      if (window()?.visible === false) { this.poll.cancel(); this.poll = null; return; }
      this.refresh(cx);
    });
  }
  refresh(cx) {
    if (this.preview || this.loading) return;
    this.loading = true;
    cx.spawn(async cx => {
      try {
        if (this.taskId) this.task = await report("show", this.taskId);
        else {
          const next=await report("list");
          await this.updateRecency(next);
          this.tasks=next;
          this.reconcileBoxes();
        }
        this.allocateSprites();
        this.error = "";
      } catch (error) { this.error = String(error); }
      finally { this.loading = false; cx.notify(); }
    });
  }
  openClosed() { openOverlay({ mod: "task-pasture", kind: "dialog", width: 500, props: { role: "closed" } }); }
  sendMessage(cx) {
    const text = this.message.value().trim(), target = this.messageTarget;
    if (!text || !target || this.sending) return;
    this.sending = true; this.messageStatus = "";
    cx.spawn(async cx => {
      try {
        const result = await hc(["send", target, text]);
        if (result.code !== 0) throw new Error(result.stderr || "Send failed");
        this.message.set_value(""); this.messageStatus = "Sent to " + target;
      } catch (error) { this.messageStatus = String(error); }
      finally { this.sending = false; cx.notify(); }
    });
  }
  changeState(action, cx) {
    if (this.changing) return;
    this.changing = true;
    cx.spawn(async cx => {
      try {
        await report(action, this.task.id, action === "reopen" ? "Reopened for follow-up from the farm" : "Closed after review");
        this.task = await report("show", this.task.id);
      } catch (error) { this.error = String(error); }
      finally { this.changing = false; cx.notify(); }
    });
  }
  copyTask(task,cx) {
    try{cx.write_to_clipboard(task.id);}catch(_){this.error="Couldn’t copy task ID";cx.notify();return;}
    this.copiedTask=task.id;this.taskCopyTimer?.cancel();
    this.taskCopyTimer=cx.timer.after(1500,cx=>{this.copiedTask=null;cx.notify();});cx.notify();
  }
  copyControl(task,suffix) {
    const copied=this.copiedTask===task.id;
    return h_flex().id("task-copy-"+suffix+"-"+task.id).size(20).flex_none().items_center().justify_center().rounded(3)
      .bg("#fff9ea99").hover(el=>el.bg("#fff9eadd")).cursor_pointer()
      .tooltip(copied?"Copied":"Copy task ID: "+task.id).accessibility_label(copied?"Copied task ID "+task.id:"Copy task ID "+task.id)
      .on_hover((hovered,cx)=>{this.copyHovered=hovered?task.id:(this.copyHovered===task.id?null:this.copyHovered);cx.notify();})
      .on_mouse_down("left",(_e,cx)=>cx.stop_propagation())
      .on_click((_e,cx)=>{cx.stop_propagation();this.copyTask(task,cx);})
      .child(svg(folder+(copied?"check":"copy")+".svg").size(13).flex_none().text_color(copied?"#3d7c55":muted));
  }
  detail(live) {
    const task = this.task;
    const box = v_flex().p(22).gap(14).bg(paper).text_color(ink).text_size(13)
      .when(!!this.detailFocus, el => el.track_focus(this.detailFocus));
    if (!task) return box.child(this.error || "Loading task…");
    const status = liveTask(task, live);
    const heading=h_flex().gap(10).items_center()
      .child(image(this.spritePath(task.id)).w(this.spriteMetric(task.id).width).h(this.spriteMetric(task.id).height));
    heading.child(v_flex().flex_1().min_w(0).gap(3)
      .child(div().text_size(20).font_semibold().child(task.title))
      .child(div().text_color(muted).text_size(11).child(task.id+" · "+task.state+(status.stalled?" · Idle, no worker in flight":""))));
    heading.child(this.copyControl(task,"detail"));box.child(heading);
    const content = v_flex().id("task-detail-content").max_h(480).overflow_y_scrollbar().gap(14);
    const lead = task.blocker ? ["What it needs from you", task.blocker] : task.result ? [task.state === "Closed" ? "Result · reviewed" : "Result · ready for review", task.result] : [status.stalled ? "Idle · no worker in flight" : "Latest progress", task.progress || "Planned. No work has been reported yet."];
    content.child(v_flex().p(12).gap(5).rounded(8).bg(task.blocker ? "#f7ddcf" : "#e5eadb")
      .child(div().font_semibold().child(lead[0])).child(div().child(lead[1])));
    content.child(div().font_semibold().child("Workers"));
    if (!status.workers.length) content.child(div().text_color(muted).child("No workers attached."));
    for (const worker of status.workers) {
      const t = worker.terminal;
      const liveStatus = worker.live_status || "unknown";
      const active = liveStatus === "working" || liveStatus === "idle";
      const mismatch = liveStatus !== "unknown" && (worker.status === "active") !== active;
      const row = v_flex().gap(5).pb(8).border_b(1).border_color("#dedfcf")
        .child(h_flex().gap(8).items_center().child(div().flex_1().font_semibold().child(worker.name || worker.address))
          .child(div().text_color(liveStatus === "working" ? "#3c6e45" : liveStatus === "blocked" ? "#a0442e" : muted).child("Live: " + liveStatus)))
        .child(div().text_size(11).text_color(mismatch ? "#a0442e" : muted).child([worker.role, "reported: " + worker.status, mismatch ? "status mismatch" : null].filter(Boolean).join(" · ")));
      if (active && t?.state === "live") row.child(h_flex().gap(6)
        .child(button("peek-" + worker.name, "Peek terminal ↗", () => run("terminal.peek", { terminal: t.address })))
        .child(button("message-" + worker.name, "Message…", (_e, cx) => { this.messageTarget = t.address; this.message.focus(); cx.notify(); })));
      if (worker.session_id) row.child(div().text_size(10).text_color(muted).child("Session " + worker.session_id));
      content.child(row);
    }
    if (this.messageTarget) content.child(v_flex().gap(6).child(div().text_size(11).text_color(muted).child("To " + this.messageTarget))
      .child(h_flex().gap(6).child(Input.new(this.message).flex_1().bg("#ffffff").rounded(6))
        .child(button("send-message", this.sending ? "Sending…" : "Send", (_e, cx) => this.sendMessage(cx), true)))
      .when(!!this.messageStatus, el => el.child(div().text_size(11).child(this.messageStatus))));
    if (task.links?.length) {
      content.child(div().font_semibold().child("Links"));
      for (const [i, link] of task.links.entries()) content.child(div().id("task-link-" + i).text_color("#376c79").cursor_pointer().tooltip(link.url)
        .on_click((_e, cx) => { if (/^https?:\/\//.test(link.url)) cx.open_url(link.url); }).child((link.label || link.url) + " ↗"));
    }
    content.child(h_flex().gap(6)
      .when(task.state !== "Closed", el => el.child(button("close-task", this.changing ? "Saving…" : "Close task", (_e, cx) => this.changeState("close", cx), task.state === "Completed")))
      .when(["Closed", "Completed"].includes(task.state), el => el.child(button("reopen-task", "Reopen", (_e, cx) => this.changeState("reopen", cx)))));
    content.child(button("history-toggle", (this.historyOpen ? "▾" : "▸") + " History · " + (task.history?.length || 0), (_e, cx) => { this.historyOpen = !this.historyOpen; cx.notify(); }));
    if (this.historyOpen) for (const event of (task.history || []).slice().reverse()) content.child(div().text_size(11).text_color(muted).tooltip(historySentence(event)).child(event.at + " UTC · " + historySentence(event)));
    if (this.error) content.child(div().text_color("#a0442e").child(this.error));
    return box.child(content).child(h_flex().justify_end().child(button("dismiss", "Done", () => closeOverlay(props().overlay), true)));
  }
  closedList() {
    const closed = this.tasks.filter(t => t.state === "Closed");
    return v_flex().p(20).gap(12).bg(paper).text_color(ink).child(div().text_size(18).font_semibold().child("Closed"))
      .child(v_flex().id("closed-list").max_h(400).overflow_y_scrollbar().gap(5)
        .children(closed.map(t => div().id("closed-" + t.id).p(10).rounded(6).bg("#eeeee3").cursor_pointer().on_click(() => inspect(t))
          .child(div().text_size(13).child(t.title)).child(div().text_size(11).text_color(muted).child(t.result || "Closed after review"))))
        .when(!closed.length, el => el.child(div().text_size(13).text_color(muted).child(this.error || "No closed tasks yet."))))
      .child(h_flex().justify_end().child(button("dismiss", "Done", () => closeOverlay(props().overlay))));
  }
  loadSprites(cx) {
    cx.spawn(async cx => {
      try {
        let config = {};
        try { config = JSON.parse(await fs.readFile(appHome() + "/" + folder + "settings.json", "utf8")); } catch (_) {}
        const requested = appPath(props()?.sprites || config.sprites || fallback);
        let entries = [];
        try { entries = await fs.readdir(appHome() + "/" + requested); } catch (_) {}
        this.spriteFolder = requested;
        this.spriteFiles = entries.filter(n => /^[^/\\]+\.png$/i.test(n)).sort();
        if (!this.spriteFiles.length) {
          this.spriteFolder = fallback;
          this.spriteFiles = (await fs.readdir(appHome() + "/" + fallback).catch(() => [])).filter(n => /^[^/\\]+\.png$/i.test(n)).sort();
        }
        this.pixelCache=null;
        if(this.spriteFolder===requested&&config.pixel_cache){try{const cache=appPath(config.pixel_cache);await fs.readdir(appHome()+"/"+cache);this.pixelCache=cache;}catch(_){}}
        if (config.names && this.spriteFolder === requested) {
          try {
            const data = JSON.parse(await fs.readFile(appHome() + "/" + appPath(config.names), "utf8"));
            const eligible=new Set();
            for (const [dex,entry] of Object.entries(data)) {
              const number=Number(dex),slug=entry?.slug?.eng;
              if(!Number.isSafeInteger(number)||number<1||number>649||typeof slug!=="string"||!/^[a-z0-9-]+$/.test(slug))continue;
              const file=slug+".png";eligible.add(file);this.names[file]=entry.name.eng;
            }
            this.spriteFiles=this.spriteFiles.filter(file=>eligible.has(file));
          } catch (_) {}
        }
        this.spriteTypes={};this.scaleCaches={};
        if(this.spriteFolder===requested&&config.types){try{
          const data=JSON.parse(await fs.readFile(appHome()+"/"+appPath(config.types),"utf8"));
          for(const [file,list]of Object.entries(data?.pokemon||{}))if(Array.isArray(list)&&list.every(t=>typeNames.includes(t)))this.spriteTypes[file]=list;
        }catch(_){}}
        if(this.spriteFolder===requested&&config.scale_caches){try{
          const root=appPath(config.scale_caches);
          for(const scale of spriteScales){const dir=root+"/"+Math.round(scale*100);try{await fs.readdir(appHome()+"/"+dir);this.scaleCaches[scale]=dir;}catch(_){}}
        }catch(_){}}
        const saved = shared("task-pasture.spriteAssignments");
        this.assignments = saved?.folder === this.spriteFolder ? Object.fromEntries(Object.entries(saved.tasks||{}).filter(([,file])=>this.spriteFiles.includes(file))) : {};
        this.allocateSprites();
      } catch (error) { this.spriteError = String(error); }
      cx.notify();
    });
  }
  allocateSprites() {
    if (!this.spriteFiles.length || this.taskId) return;
    const used = new Set(), next = { ...this.assignments };
    const open = this.tasks.filter(t => t.state !== "Closed").slice().sort((a,b) => a.id.localeCompare(b.id));
    const typed=Object.keys(this.spriteTypes).length>0;
    const typeOf=task=>typed?this.boxTypes[boxKey(taskBoxName(task))]:null;
    const fits=(file,type)=>!type||(this.spriteTypes[file]||[]).includes(type);
    // Keep existing creatures first, so adding a task never shuffles its neighbors.
    for (const task of open) if (this.spriteFiles.includes(next[task.id]) && fits(next[task.id],typeOf(task)) && !used.has(next[task.id])) used.add(next[task.id]); else delete next[task.id];
    for (const task of open) if (!next[task.id]) {
      const type=typeOf(task);
      // Primary-type matches first, then secondary, then anything if the type runs out.
      const pools=type?[this.spriteFiles.filter(f=>this.spriteTypes[f]?.[0]===type),this.spriteFiles.filter(f=>this.spriteTypes[f]?.[1]===type),this.spriteFiles]:[this.spriteFiles];
      for(const pool of pools){
        if(!pool.length)continue;
        const start=hash(task.id)%pool.length,file=Array.from({length:pool.length},(_,n)=>pool[(start+n)%pool.length]).find(f=>!used.has(f));
        if(file){next[task.id]=file;used.add(file);break;}
      }
    }
    if (JSON.stringify(next) !== JSON.stringify(this.assignments)) {
      this.assignments = next;
      if(!this.preview)setShared("task-pasture.spriteAssignments", { folder: this.spriteFolder, tasks: next });
    }
  }
  spriteFile(id) {
    const saved=shared("task-pasture.spriteAssignments");
    const candidates=[this.assignments[id],saved?.folder===this.spriteFolder?saved.tasks?.[id]:null];
    return candidates.find(file=>this.spriteFiles.includes(file)) || this.spriteFiles[hash(id)%Math.max(1,this.spriteFiles.length)] || "creature-01.png";
  }
  spritePath(id,scale=1) {
    return (this.scaleCaches[scale]||this.pixelCache||this.spriteFolder)+"/"+this.spriteFile(id);
  }
  spriteMetric() { return {width:68,height:56}; }
  async updateRecency(tasks) {
    const changed=[];
    for(const task of tasks) {
      if(task.state==="Closed")continue;
      const signature=JSON.stringify([task.state,task.title,task.box,task.progress,task.blocker,task.result,task.waiting_on,task.wake_conditions,task.links,(task.workers||[]).map(({live_status,...worker})=>worker)]);
      if(task.latest_report_at||Number.isSafeInteger(task.latest_report_seq)) {
        this.recency[task.id]={at:task.latest_report_at||"",seq:task.latest_report_seq||0};
        this.reportSignatures[task.id]=signature;
      } else if(this.reportSignatures[task.id]!==signature)changed.push({task,signature});
    }
    for(let start=0;start<changed.length;start+=4)await Promise.all(changed.slice(start,start+4).map(async({task,signature})=>{
      try {
        const detail=await report("show",task.id),last=detail.history?.[detail.history.length-1];
        if(last)this.recency[task.id]={at:last.at,seq:last.seq};
        this.reportSignatures[task.id]=signature;
      } catch(_){ /* Keep last known report order when a history read fails. */ }
    }));
  }
  reconcileBoxes() {
    if(this.preview||this.taskId||props()?.role==="closed")return;
    const saved=shared(boxOrderKey),next=reconcileBoxOrder(this.tasks,saved);
    this.boxOrder=next;
    if(JSON.stringify(saved)!==JSON.stringify(next))setShared(boxOrderKey,next);
    this.reconcileWallpapers();this.reconcileTypes();
  }
  reconcileTypes() {
    const saved=shared(boxTypeStateKey)||{},next=assignBoxTypes(this.tasks,saved);this.boxTypes=next;
    if(!this.preview&&JSON.stringify(saved)!==JSON.stringify(next))setShared(boxTypeStateKey,next);
  }
  reconcileWallpapers() {
    const saved=shared(wallpaperStateKey)||{assignments:shared("task-pasture.boxWallpapers")||{},visible:[]};
    const next=assignBoxWallpapers(this.tasks,saved);this.boxWallpapers=next.assignments;
    if(!this.preview&&JSON.stringify(saved)!==JSON.stringify(next))setShared(wallpaperStateKey,next);
  }
  openWallpaperPreview() {
    const names=["Herdr","Backend","Design","Docs","AI","Cost","Security","Support"];
    const wallpaperPreview=names.map((box,index)=>({id:"wallpaper-preview-"+index,title:["Needs a decision","Implementation","Ready to review","Waiting for reply","Planned work","Budget follow-up","Review findings","Support notes"][index],box,
      state:index===2?"Completed":"Working",bucket:bucketOrder[index%bucketOrder.length],latest_report_seq:8-index,workers:[],links:[],waiting_on:index===3?"Preview only":null}));
    openOverlay({mod:"task-pasture",kind:"dialog",width:Math.max(240,Math.min(1320,this.width-16)),height:237,props:{wallpaperPreview}});
  }
  boxes() {
    const zoom=this.scaleCaches[spriteZoom]?spriteZoom:1;
    return (props()?.vertical===true?layoutBoxesVertical:layoutBoxes)(this.tasks,this.width,this.height,Object.fromEntries(this.tasks.map(t=>[t.id,this.spriteMetric(t.id)])),this.recency,this.preview?this.boxOrder:shared(boxOrderKey)||this.boxOrder,this.boxTypes,zoom);
  }
  moveBox(name,step,cx) {
    if(step!==-1&&step!==1)return;
    const next=reconcileBoxOrder(this.tasks,this.preview?this.boxOrder:shared(boxOrderKey)||this.boxOrder),index=next.indexOf(boxKey(name)),target=index+step;
    if(!canMoveBox(next,index,step))return;
    [next[index],next[target]]=[next[target],next[index]];
    this.boxOrder=next;if(!this.preview)setShared(boxOrderKey,next);cx.notify();
  }
  render(cx) {
    if (this.redirected) return div();
    this.startPolling(cx);
    if(props()?.role==="detail")return this.detail(terminals());
    if(props()?.role==="closed")return this.closedList();
    const vertical=props()?.vertical===true,select=props()?.select===true,selected=shared("three-columns.task");
    const {boxes,positions,W,H,scale,order,usedHeight}=this.boxes(),contentH=vertical?Math.max(H,usedHeight):H;
    const viewport=div().id("pc-boxes").relative().size_full().overflow_hidden().bg("#243e43").text_color("#e5ebe2")
      .on_size_change((size,cx)=>{const z=Number(settings()?.zoom)||1,w=size.width/z,h=size.height/z;if(this.width!==w||this.height!==h){this.width=w;this.height=h;cx.notify();}});
    const board=vertical?div().id("pc-boxes-content").relative().w_full().h(contentH).flex_none():viewport;
    const open=this.tasks.filter(t=>t.state!=="Closed"),badges=[];
    for(const [boxIndex,box]of boxes.entries()) {
      const wallpaperIndex=this.boxWallpapers[box.key]??hash(box.key)%wallpapers.length;
      const palette=box.key==="misc"?miscWallpaper:wallpapers[wallpaperIndex];box.palette=palette;
      const tileFile=box.key==="misc"?"pc-tile-misc.svg":"pc-tile-"+wallpaperIndex+".svg";
      const bar=palette.bar,edge=palette.dark;
      const art=div().id("box-"+box.key).absolute().left(box.x).transition("left",{duration:500,easing:"ease-in-out"}).top(box.y).w(box.w).h(box.h).rounded(4).bg(palette.bg).border(2).border_color(edge).overflow_hidden();
      const tileSize=palette.repeat||24,tileStep=palette.repeat||28;
      for(let x=4;x<box.w;x+=tileStep)for(let y=29;y<box.h;y+=tileStep)art.child(image(folder+tileFile).absolute().left(x).top(y).w(tileSize).h(tileSize).opacity(.24));
      art.child(div().absolute().left(4).right(4).top(27).h(2).bg(palette.tile));
      const arrow=(direction,label)=>{
        const enabled=canMoveBox(order,boxIndex,direction);
        return h_flex().id("box-arrow-"+hash(box.key)+"-"+direction).w(17).h(25).flex_none().items_center().justify_center()
          .text_size(10).opacity(enabled?1:.25).tooltip(enabled?"Move "+box.name+" "+label:box.key==="misc"?"Misc stays last":direction<0?"First box":"Last movable box")
          .when(enabled,el=>el.cursor_pointer().hover(s=>s.bg("#ffffff22")).on_click((_e,cx)=>this.moveBox(box.name,direction,cx)))
          .child(direction<0?"◀":"▶");
      };
      art.child(h_flex().id("box-header-"+box.key).absolute().left(0).right(0).top(0).h(25).px(2).items_center().bg(bar).text_color("#fffbea")
        .child(arrow(-1,"left"))
        .child(h_flex().flex_1().min_w(0).gap(5).items_center().justify_center()
          .child(div().min_w(0).text_size(box.titleFont).font_semibold().truncate().tooltip(box.name).child(box.name))
          .child(div().flex_none().px(4).py(1).rounded(3).bg("#ffffff20").text_color("#f2f1dc").text_size(10).child(String(box.items.length))))
        .child(arrow(1,"right")));
      board.child(art);
      for(const slot of box.slots) {
        const task=slot.task;if(!task)continue;
        const style=slotStyles[task.bucket]||slotStyles.waiting;
        const cell=div().id("slot-"+task.id).absolute().left(slot.x).transition("left",{duration:500,easing:"ease-in-out"}).top(slot.y).w(slot.w).h(slot.h).rounded(4)
          .bg(["waiting","stalled"].includes(task.bucket)?"#ffffff30":style.fill+"e8")
          .border(select&&selected===task.id?2:task.bucket==="in_flight"?2:1).border_color(select&&selected===task.id?"#f2d36b":style.edge);
          // Badges paint above the zoomed sprites (see the badge layer below).
          if(style.badge)badges.push(div().absolute().left(slot.x).top(slot.y).w(slot.w).h(18).child(h_flex().absolute().right(3).top(2).min_w(14).h(14).px(3).items_center().justify_center().rounded(2)
            .bg(task.bucket==="needs_you"?"#ad3942":task.bucket==="ready_for_review"?"#658eaf":task.bucket==="waiting"?"#d1dfd0":"#a4b0a5")
            .text_color(["stalled","waiting"].includes(task.bucket)?"#4f6557":"#fffbea").text_size(task.bucket==="stalled"?9:11).font_semibold()
            .child(style.badge==="clock"?svg(folder+"clock.svg").size(11).text_color("#4f7059"):style.badge)));
        board.child(cell);
      }
    }
    // Fixed library framing inside identical square slots; only slot positions animate.
    for(const task of open){
      const p=positions.get(task.id);if(!p)continue;
      const pose=div().id("pose-"+task.id).absolute().left(p.spriteX).top(p.spriteY).w(p.w).h(p.h)
        .when(task.bucket==="in_flight",el=>el.loop("top",{from:p.spriteY-1,to:p.spriteY+1,period:2100+hash(task.id)%800}))
        .opacity(task.bucket==="stalled"?.55:1).child(image(this.spritePath(task.id,p.spriteScale)).w(p.w).h(p.h));
      const activate=(_e,cx)=>{cx.stop_propagation();if(!this.preview){if(select)setShared("three-columns.task",task.id);else inspect(task);}};
      board.child(div().id("creature-"+task.id).absolute().left(p.x).top(p.y).w(p.size).h(p.size)
        .transition("left",{duration:650,easing:"ease-in-out"}).transition("top",{duration:650,easing:"ease-in-out"})
        .overflow_hidden().rounded(4).cursor_pointer().tooltip(taskHoverText(task)).on_click(activate)
        .on_hover((hovered,cx)=>{this.hovered=hovered?task.id:(this.hovered===task.id?null:this.hovered);cx.notify();})
        .child(pose).child(div().absolute().left(3).top(p.labelY).w(p.width).h(15).text_center().text_size(p.font)
          .text_color(task.bucket==="stalled"?"#627668":"#30464b").font_semibold().whitespace_nowrap().truncate().child(shortTitle(task.title))));
    }
    for(const badge of badges)board.child(badge);
    // Paint the copy target above the sprite layer so its click cannot reach the slot.
    for(const box of boxes)for(const slot of box.slots){const task=slot.task;
      if(task&&!this.preview&&(this.hovered===task.id||this.copyHovered===task.id||this.copiedTask===task.id))board.child(
        div().absolute().left(slot.x+3).top(slot.y+3).child(this.copyControl(task,"slot")));
    }
    if(!open.length)board.child(div().absolute().left(12).top(50).text_size(13).text_color("#d3e2d7").child(this.loading?"Loading boxes…":"No open tasks"));
    if(this.hovered&&positions.has(this.hovered)) {
      const task=open.find(t=>t.id===this.hovered),p=positions.get(this.hovered);
      const reason=task.bucket==="waiting"&&typeof task.waiting_on==="string"?task.waiting_on.trim():"";
      const look=boxes.find(b=>b.name===p.box)?.palette||miscWallpaper;
      const hoverH=reason?86:44,hoverY=p.y>=hoverH+30?p.y-hoverH-4:Math.min(contentH-hoverH-4,p.y+p.size+4);
      // Neutral card in the box's own wallpaper color, so it reads as part of the box.
      board.child(v_flex().absolute().left(Math.max(8,Math.min(W-280,p.x+p.size/2-140))).top(Math.max(26,hoverY)).w(280).px(9).py(8).gap(4).rounded(4)
        .bg(look.bg).border(1).border_color(look.dark+"55").shadow_sm().text_color(ink)
        .child(div().text_size(12).font_semibold().child(task.title))
        .when(!!reason,el=>el.child(div().text_size(11).text_color(muted).child(reason))));
    }
    if(this.error||this.spriteError)board.child(div().absolute().left(180).top(6).text_size(10).text_color("#ffc1b1").tooltip(this.error||this.spriteError).child(this.error?"Reports unavailable":"Sprite pack unavailable"));
    // Adding an element consumes it; attach only after all drawing layers are built.
    return vertical?viewport.overflow_y_scrollbar().child(board):viewport;
  }
}
