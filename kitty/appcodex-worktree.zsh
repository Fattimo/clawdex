# Sourced by the appcodex pane so its shell stays in the resumed worktree.
() {
  local name=kitty-appcodex
  local -i suffix=1
  local repo=$(git rev-parse --path-format=absolute --git-common-dir)
  [[ -n $repo ]] || return 1

  while true; do
    local target="../$name"
    if [[ -f "$target/.git" && $(git -C "$target" rev-parse --path-format=absolute --git-common-dir) == "$repo" ]]; then
      cd "$target" && claude --continue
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
