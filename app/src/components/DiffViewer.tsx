import { FileCode } from '@phosphor-icons/react'

import { parseDiff } from '@/lib/metrics'

type Props = {
  diff: string
  selectedPath?: string
}

export function DiffViewer({ diff, selectedPath }: Props) {
  const allSections = parseDiff(diff)
  const sections = selectedPath
    ? allSections.filter((section) => section.path === selectedPath)
    : allSections
  if (!sections.length) {
    return (
      <div className="diff-empty">
        <FileCode size={28} />
        <strong>{selectedPath ? 'No diff for this file' : 'No changes yet'}</strong>
        <span>
          {selectedPath
            ? 'The file is unchanged in the selected comparison. Open Current file to read it.'
            : 'The cumulative diff is measured against the frozen study baseline.'}
        </span>
      </div>
    )
  }
  return (
    <div className="diff-viewer">
      {sections.map((section) => (
        <section className="diff-file" key={section.path}>
          <header>
            <span>{section.path}</span>
            <em className="diff-file-state">modified</em>
          </header>
          <div className="diff-code">
            {section.lines.map((line, index) => (
              <div className={`diff-line ${line.type}`} key={`${section.path}-${index}`}>
                <span className="line-number">{line.oldNo ?? ''}</span>
                <span className="line-number">{line.newNo ?? ''}</span>
                <code>{line.value || ' '}</code>
              </div>
            ))}
          </div>
        </section>
      ))}
    </div>
  )
}
