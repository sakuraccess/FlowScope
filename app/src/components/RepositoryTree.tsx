import { useEffect, useMemo, useState } from 'react'
import { CaretDown, CaretLeft, CaretRight, Files, TreeStructure } from '@phosphor-icons/react'

import { mergeSuggestedExpanded } from '@/lib/repositoryTreeState'

type TreeNode = {
  name: string
  path: string
  type: 'directory' | 'file'
  children: TreeNode[]
}

type MutableNode = Omit<TreeNode, 'children'> & { children: Map<string, MutableNode> }

type Props = {
  files: string[]
  changedFiles: Set<string>
  activePath?: string
  loading: boolean
  onOpen: (path: string) => void
  allChangesActive?: boolean
  onAllChanges?: () => void
  // Collapsed to a narrow strip on smaller screens, so the evidence gets the width.
  collapsed?: boolean
  onToggleCollapsed?: () => void
}

function sortNodes(nodes: TreeNode[]) {
  return nodes.sort((left, right) => {
    if (left.type !== right.type) return left.type === 'directory' ? -1 : 1
    return left.name.localeCompare(right.name)
  })
}

function buildRepositoryTree(files: string[]): TreeNode[] {
  const root = new Map<string, MutableNode>()

  for (const filePath of files) {
    const segments = filePath.split('/').filter(Boolean)
    let level = root
    let currentPath = ''
    segments.forEach((segment, index) => {
      currentPath = currentPath ? `${currentPath}/${segment}` : segment
      const type = index === segments.length - 1 ? 'file' : 'directory'
      let node = level.get(segment)
      if (!node) {
        node = { name: segment, path: currentPath, type, children: new Map() }
        level.set(segment, node)
      }
      level = node.children
    })
  }

  const convert = (nodes: Map<string, MutableNode>): TreeNode[] =>
    sortNodes(
      [...nodes.values()].map((node) => ({
        name: node.name,
        path: node.path,
        type: node.type,
        children: convert(node.children),
      })),
    )

  return convert(root)
}

function changedAncestors(paths: Set<string>) {
  const ancestors = new Set<string>()
  for (const path of paths) {
    const segments = path.split('/')
    for (let index = 1; index < segments.length; index += 1) {
      ancestors.add(segments.slice(0, index).join('/'))
    }
  }
  return ancestors
}

export function RepositoryTree({
  files,
  changedFiles,
  activePath,
  loading,
  onOpen,
  allChangesActive = false,
  onAllChanges,
  collapsed = false,
  onToggleCollapsed,
}: Props) {
  const tree = useMemo(() => buildRepositoryTree(files), [files])
  const suggestedExpanded = useMemo(() => changedAncestors(changedFiles), [changedFiles])
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set(suggestedExpanded))

  useEffect(() => {
    // Auto-open ancestors of changed files without erasing folders the
    // participant opened or closed manually. Repository polling must not
    // reapply the suggestion, because that would override either choice.
    setExpanded((current) => mergeSuggestedExpanded(current, suggestedExpanded))
  }, [suggestedExpanded])

  const toggle = (path: string) => {
    setExpanded((current) => {
      const next = new Set(current)
      if (next.has(path)) next.delete(path)
      else next.add(path)
      return next
    })
  }

  const renderNodes = (nodes: TreeNode[], depth = 0) =>
    nodes.map((node) => {
      const isDirectory = node.type === 'directory'
      const isExpanded = isDirectory && expanded.has(node.path)
      const isChanged = !isDirectory && changedFiles.has(node.path)
      return (
        <div role="treeitem" aria-expanded={isDirectory ? isExpanded : undefined} key={node.path}>
          <button
            type="button"
            className={`tree-row ${isDirectory ? 'folder-row' : 'file-row'} ${activePath === node.path ? 'active' : ''}`}
            style={{ paddingLeft: `${8 + depth * 15}px` }}
            onClick={() => (isDirectory ? toggle(node.path) : onOpen(node.path))}
            title={node.path}
          >
            {isDirectory ? (
              isExpanded ? <CaretDown className="tree-chevron" size={13} /> : <CaretRight className="tree-chevron" size={13} />
            ) : (
              <span
                className={`tree-mark ${isChanged ? 'modified' : ''}`}
                title={isChanged ? 'Changed relative to the study baseline' : undefined}
              >
                {isChanged ? 'M' : ''}
              </span>
            )}
            <span className="tree-name">{node.name}</span>
          </button>
          {isExpanded && node.children.length > 0 && <div role="group">{renderNodes(node.children, depth + 1)}</div>}
        </div>
      )
    })

  if (collapsed) {
    return (
      <aside className="file-tree-panel collapsed" aria-label="Repository tree (collapsed)">
        <button type="button" className="tree-toggle" onClick={onToggleCollapsed} aria-expanded={false} title="Show the repository files">
          <TreeStructure size={16} />
          <span>Files</span>
          {changedFiles.size > 0 && <span className="changed-count">{changedFiles.size}</span>}
        </button>
      </aside>
    )
  }

  return (
    <aside className="file-tree-panel" aria-label="Repository tree">
      <header>
        <span><TreeStructure size={14} /> Repository</span>
        <span className="repository-file-count">{files.length.toLocaleString()} files</span>
        {onToggleCollapsed && (
          <button type="button" className="tree-collapse" onClick={onToggleCollapsed} aria-expanded={true} aria-label="Hide the repository files" title="Hide the repository files">
            <CaretLeft size={14} />
          </button>
        )}
      </header>
      <div className="file-tree" role="tree">
        {onAllChanges && (
          <button
            type="button"
            className={`tree-row all-changes-row ${allChangesActive ? 'active' : ''}`}
            onClick={onAllChanges}
          >
            <Files className="tree-kind" size={14} />
            <span className="tree-name">All participant changes</span>
            <span className="changed-count">{changedFiles.size}</span>
          </button>
        )}
        {loading ? (
          <div className="loading-panel"><TreeStructure size={20} /> Building file tree…</div>
        ) : tree.length ? (
          renderNodes(tree)
        ) : (
          <p className="card-note">The repository is empty or not readable yet.</p>
        )}
      </div>
      <footer className="tree-legend">
        <span><i className="modified" /> modified in this task</span>
        <span><i /> repository context</span>
      </footer>
    </aside>
  )
}
