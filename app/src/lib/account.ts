// Claude's change summary and working model: a `[TAG]` header and `Key: value`
// lines. Claude may answer in the participant's language, so a key may be in
// any script and end in an ASCII or a full-width colon (e.g. `仓库：` or
// `Repository：`, which an English-only pattern would miss). A value that spills
// onto later lines is rejoined to its key; text with no recognisable key yields no fields, and the caller then
// shows it as written.
const HEADER = /^\[[A-Z0-9-]+\]$/
// A key starts with a letter, is short, and holds no sentence punctuation, so
// list items ("1. …"), URLs and prose with a colon stay continuation text.
const FIELD = /^(\p{L}[^:：`/.,，。;；]{0,31}?)\s*[:：](?!\/\/)\s*(.*)$/u

export function parseTaggedFields(text: string): { key: string; value: string }[] {
  if (!text) return []
  const fields: { key: string; value: string }[] = []
  for (const raw of text.replace(/\r/g, '').split('\n')) {
    const line = raw.trim()
    if (!line || HEADER.test(line)) continue
    const match = line.match(FIELD)
    if (match) {
      fields.push({ key: match[1].trim(), value: match[2].trim() })
    } else if (fields.length) {
      fields[fields.length - 1].value += ` ${line}`
    }
  }
  return fields
}

// The block's text without its `[TAG]` header, for showing it as written.
export function accountText(text: string): string {
  return (text || '').replace(/\r/g, '').split('\n').filter((line) => !HEADER.test(line.trim())).join('\n').trim()
}
