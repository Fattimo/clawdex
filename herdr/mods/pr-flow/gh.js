// Authored open PRs and their complete review-thread counts, through configured gh auth.
export const PR_LIMIT = 30;
const FIELDS = [
  "number", "title", "isDraft", "headRefName", "baseRefName", "updatedAt",
  "statusCheckRollup", "reviewDecision", "mergeStateStatus", "mergeable", "latestReviews",
].join(",");
const PROJECTION = `[
  .[] | .statusCheckRollup |= ((. // []) | map({name,context,status,conclusion,state}))
      | .latestReviews |= ((. // []) | map({state}))
]`;
const THREAD_FIELDS = `reviewThreads(first:100, after:$cursor) {
  totalCount nodes { id isResolved } pageInfo { hasNextPage endCursor }
}`;

async function graphql(exec, repo, selection, cursor = null) {
  const [owner, name] = repo.split("/");
  const result = await exec("gh", [
    "api", "graphql", "-f", `query=query($owner:String!, $name:String!, $cursor:String) {
      repository(owner:$owner, name:$name) { ${selection} }
    }`, "-f", `owner=${owner}`, "-f", `name=${name}`,
    ...(cursor === null ? [] : ["-f", `cursor=${cursor}`]),
  ], { timeout: 20_000 });
  if (result.code !== 0) throw new Error("Review threads unavailable");
  const response = JSON.parse(result.stdout);
  if (response.errors?.length || !response.data?.repository) throw new Error("Review threads unavailable");
  return response.data.repository;
}

async function threadCounts(exec, repo, number, firstPage) {
  let page = firstPage;
  let unresolved = 0;
  const threads = new Set();
  const cursors = new Set();
  for (;;) {
    if (!Array.isArray(page?.nodes) || !Number.isSafeInteger(page.totalCount)
      || page.totalCount < 0 || typeof page.pageInfo?.hasNextPage !== "boolean") {
      throw new Error("Incomplete review threads");
    }
    for (const thread of page.nodes) {
      if (typeof thread?.id !== "string" || typeof thread.isResolved !== "boolean") {
        throw new Error("Incomplete review thread");
      }
      if (!threads.has(thread.id)) {
        threads.add(thread.id);
        if (!thread.isResolved) unresolved++;
      }
    }
    if (!page.pageInfo.hasNextPage) {
      if (threads.size !== page.totalCount) throw new Error("Review threads changed during pagination");
      return { unresolved, total: threads.size };
    }
    const cursor = page.pageInfo.endCursor;
    if (typeof cursor !== "string" || !cursor || cursors.has(cursor)) {
      throw new Error("Invalid review thread cursor");
    }
    cursors.add(cursor);
    const data = await graphql(exec, repo, `pullRequest(number:${number}) { ${THREAD_FIELDS} }`, cursor);
    page = data.pullRequest?.reviewThreads;
  }
}

export function validRepo(repo) {
  return typeof repo === "string" && /^[a-z0-9][a-z0-9-]*\/[a-z0-9_][a-z0-9_.-]*$/i.test(repo);
}

export function prUrl(repo, number) {
  if (!validRepo(repo) || !Number.isSafeInteger(number) || number < 1) return null;
  return `https://github.com/${repo}/pull/${number}`;
}

export function createGh(exec) {
  return {
    async myOpenPrs(repo) {
      if (!validRepo(repo)) throw new Error("Invalid repository");
      const result = await exec("gh", [
        "pr", "list", "-R", repo, "--state", "open", "--author", "@me", "--limit", String(PR_LIMIT),
        "--json", FIELDS, "--jq", PROJECTION,
      ], { timeout: 20_000 });
      if (result.code !== 0) throw new Error("GitHub CLI request failed");
      const prs = JSON.parse(result.stdout);
      if (!Array.isArray(prs)) throw new Error("Expected a pull request list");
      const filtered = prs.filter((pr) => prUrl(repo, pr?.number))
        .sort((a, b) => Date.parse(b.updatedAt) - Date.parse(a.updatedAt));
      for (const pr of filtered) pr.reviewThreads = null;
      if (!filtered.length) return filtered;
      try {
        const selection = filtered.map((pr) => `pr${pr.number}: pullRequest(number:${pr.number}) {
          ${THREAD_FIELDS}
        }`).join("\n");
        const data = await graphql(exec, repo, selection);
        await Promise.all(filtered.map(async (pr) => {
          try {
            pr.reviewThreads = await threadCounts(exec, repo, pr.number, data[`pr${pr.number}`]?.reviewThreads);
          } catch {
            pr.reviewThreads = null;
          }
        }));
      } catch {
        // Keep the authored PR list usable when thread data is unavailable.
      }
      return filtered;
    },
  };
}
