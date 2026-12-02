export const DIVIDER_HEIGHT = 10;
const MIN_SECTION_HEIGHT = 144;

export function splitSizing(height, requestedRatio) {
  const available = Math.max(0, Number.isFinite(height) ? Math.floor(height - DIVIDER_HEIGHT) : 0);
  const requested = typeof requestedRatio === "number" && Number.isFinite(requestedRatio)
    ? Math.max(0, Math.min(1, requestedRatio)) : 0.5;
  const minimum = Math.min(MIN_SECTION_HEIGHT, available / 2);
  const tasks = Math.round(Math.max(minimum, Math.min(available - minimum, available * requested)));
  return { available, tasks, ratio: available > 0 ? tasks / available : 0.5 };
}
