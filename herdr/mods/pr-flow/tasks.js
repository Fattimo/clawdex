// The reporter owns classification and worker liveness; the UI only labels buckets.
const GROUPS = [
  ["needs_you", "Needs attention"],
  ["in_flight", "In flight"],
  ["waiting", "Waiting"],
  ["stalled", "Stalled"],
  ["ready_for_review", "Ready for review"],
];
const COUNTS = ["working", "idle", "stopped", "unknown"];

export function validTaskMetadata(task) {
  return Boolean(task && typeof task.id === "string" && typeof task.title === "string"
    && typeof task.state === "string" && (GROUPS.some(([bucket]) => bucket === task.bucket)
      || (task.state === "Closed" && task.bucket === "closed"))
    && (task.box == null || typeof task.box === "string")
    && COUNTS.every((key) => Number.isSafeInteger(task.worker_counts?.[key]) && task.worker_counts[key] >= 0));
}

export function taskGroups(tasks) {
  const groups = GROUPS.map(([bucket, title]) => ({ bucket, title, tasks: [] }));
  for (const task of tasks) {
    if (task.state === "Closed") continue;
    groups.find((group) => group.bucket === task.bucket)?.tasks.push(task);
  }
  return groups.filter((group) => group.tasks.length);
}
