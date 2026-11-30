# Sourced by the appcodex pane so its shell stays in the resumed worktree.
() {
  local name=kitty-appcodex
  local -i suffix=1
  local repo=$(git rev-parse --path-format=absolute --git-common-dir)
  [[ -n $repo ]] || return 1

  while true; do
    local target="../$name"
    if [[ -f "$target/.git" && $(git -C "$target" rev-parse --path-format=absolute --git-common-dir) == "$repo" ]]; then
      cd "$target" || return 1
      # `claude --continue` exits at once when this worktree has no saved
      # conversation, leaving the pane at a bare shell; start fresh instead.
      local -a sessions=(${CLAUDE_CONFIG_DIR:-$HOME/.claude}/projects/${PWD//[^A-Za-z0-9]/-}/*.jsonl(N))
      if (( $#sessions )); then
        claude --continue
      else
        claude
      fi
      return
    fi
    if [[ ! -e "$target" && ! -L "$target" ]] && ! git show-ref --verify --quiet "refs/heads/worktree-$name"; then
      claude --worktree "$name"
      return
    fi
    (( ++suffix ))
    name="kitty-appcodex-$suffix"
  done
}
