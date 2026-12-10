/**
 * Add newly suggested folders without discarding participant-controlled state.
 *
 * Returning the original Set when no change is needed also avoids a redundant
 * render after a repository/session poll.
 */
export function mergeSuggestedExpanded(
  current: Set<string>,
  suggested: ReadonlySet<string>,
): Set<string> {
  let next: Set<string> | undefined
  for (const path of suggested) {
    if (current.has(path)) continue
    next ??= new Set(current)
    next.add(path)
  }
  return next ?? current
}
