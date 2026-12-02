// Turns a pull request into plain facts about where it is. Nothing here judges what the
// reader should do, and a check that does not exist is reported as missing, never as passed.

const FAILED_CONCLUSIONS = new Set(['FAILURE', 'TIMED_OUT', 'CANCELLED', 'ACTION_REQUIRED', 'STARTUP_FAILURE', 'STALE']);
const FAILED_STATES = new Set(['FAILURE', 'ERROR']);
// AI review often runs as a CI job. Its result says nothing about whether the code builds.
const AI_CHECK = /(claude|copilot|coderabbit|codex|gemini|cursor|greptile|\bai\b)[-_ /]*(code[-_ ]*)?review|review[-_ /]*(claude|copilot|codex|gemini|\bai\b)/i;

export function checkState(check) {
  if (check.__typename === 'StatusContext' || check.state) {
    if (FAILED_STATES.has(check.state)) return 'failed';
    return check.state === 'SUCCESS' ? 'passed' : 'running';
  }
  if (check.status !== 'COMPLETED') return 'running';
  if (FAILED_CONCLUSIONS.has(check.conclusion)) return 'failed';
  if (check.conclusion === 'SUCCESS') return 'passed';
  if (['NEUTRAL', 'SKIPPED'].includes(check.conclusion)) return 'neutral';
  return 'running';
}

export function isAiCheck(check, settings) {
  const name = String(check.name ?? check.context ?? '').toLowerCase();
  return AI_CHECK.test(name) || settings.aiChecks.includes(name);
}

function describeCheck(check, settings) {
  return {
    name: check.name ?? check.context ?? 'check',
    state: checkState(check),
    at: check.completedAt ?? check.startedAt ?? null,
    ai: isAiCheck(check, settings),
    url: check.detailsUrl ?? check.targetUrl ?? '',
  };
}

export function ciSummary(pr, ctx, settings) {
  const checks = (pr.statusCheckRollup ?? []).map((c) => describeCheck(c, settings));
  const ci = checks.filter((c) => !c.ai);
  const failed = ci.filter((c) => c.state === 'failed');
  const passed = ci.filter((c) => c.state === 'passed').length;
  let kind;
  if (!ci.length) kind = ctx.now - ctx.headSeenAt < settings.ciWaitMs ? 'running' : 'none';
  else if (failed.length) kind = 'failed';
  else kind = ci.some((c) => c.state === 'running') ? 'running' : passed ? 'passed' : 'neutral';
  return { kind, checks: ci, ai: checks.filter((c) => c.ai), failed, passed, total: ci.length };
}

export function reviewSummary(pr, ci) {
  const aiRunning = ci.ai.some((c) => c.state === 'running');
  const reviewed = (pr.latestReviews ?? []).length > 0 || ci.ai.some((c) => c.state === 'passed');
  if (pr.reviewDecision === 'APPROVED') return 'approved';
  if (pr.reviewDecision === 'CHANGES_REQUESTED') return 'changes';
  if (aiRunning) return 'ai_running';
  if (pr.reviewDecision === 'REVIEW_REQUIRED') return 'required';
  return reviewed ? 'reviewed' : 'none';
}
