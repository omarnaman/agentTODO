// The note format: render a list to Markdown, and read a person's edits back as API operations.
//
//   ---
//   agent-todo: amber-falcon-river
//   agent-todo-version: 7
//   ---
//   # Ship v1
//   > [!info] Agent Todo · 3/8 done · 1 in progress · 1 blocked · v7
//   - [x] Write tests [owner:: amy] [area:: QA] ^t1
//       - notes, read-only
//   - [/] Deploy [owner:: claude] ^t2
//
// Checkboxes: [ ] To do, [/] In progress, [!] Blocked, [x] Done. The ^tN block id carries
// the task number. A new checkbox line without one is a new task. Notes are shown indented
// and are not read back; neither are deleted lines (delete tasks in the web UI).

export type Status = 'todo' | 'in_progress' | 'blocked' | 'done'

export interface Task {
  num: number
  task: string
  status: Status
  owner: string
  area: string
  notes: string
  version: number
}

export interface ListState {
  id: string
  title: string
  description: string
  version: number
  archived: boolean
  counts: Record<Status | 'total', number>
  tasks: Task[]
}

export const BOX: Record<Status, string> = { todo: ' ', in_progress: '/', blocked: '!', done: 'x' }
const FROM_BOX: Record<string, Status> = { ' ': 'todo', '/': 'in_progress', '!': 'blocked', x: 'done', X: 'done' }

const FIELD_RE = /\s*\[(owner|area)::\s*([^\]]*)\]/g
const TASK_RE = /^- \[(.)\] (.*?)(?:\s+\^t(\d+))?\s*$/

function clean(text: string): string {
  // Keep a task on one line and keep our markers out of its text.
  return text.replace(/\s+/g, ' ').replace(/\[(owner|area)::/g, '[$1:').replace(/\^t(\d+)/g, '^ t$1').trim()
}

export function render(list: ListState, webUrl: string): string {
  const c = list.counts
  const lines = [
    '---',
    `agent-todo: ${list.id}`,
    `agent-todo-version: ${list.version}`,
    `agent-todo-url: ${webUrl}`,
    '---',
    `# ${clean(list.title)}`,
    '',
    `> [!info] Agent Todo · ${c.done}/${c.total} done · ${c.in_progress} in progress · ${c.blocked} blocked · v${list.version}${list.archived ? ' · archived' : ''}`,
    '> Edit checkboxes ([ ] [/] [!] [x]), task text, owner:: and area:: here, or add `- [ ] new task` lines. Notes are read-only.',
    '',
  ]
  if (list.description.trim()) lines.push(list.description.trim(), '')
  for (const t of list.tasks) {
    let line = `- [${BOX[t.status]}] ${clean(t.task)}`
    if (t.owner) line += ` [owner:: ${clean(t.owner)}]`
    if (t.area) line += ` [area:: ${clean(t.area)}]`
    lines.push(`${line} ^t${t.num}`)
    for (const n of t.notes.split('\n').filter(n => n.trim())) lines.push(`    - ${n.trim()}`)
  }
  if (!list.tasks.length) lines.push('_No tasks yet._')
  return lines.join('\n') + '\n'
}

export interface ParsedTask {
  num: number | null // null: a new task
  task: string
  status: Status | null // null: a checkbox character we do not map; leave status alone
  owner: string
  area: string
}

export function parse(text: string): { id: string | null; version: number | null; tasks: ParsedTask[] } {
  const id = /^agent-todo:\s*([a-z]+-[a-z]+-[a-z]+)\s*$/m.exec(text)?.[1] ?? null
  const v = /^agent-todo-version:\s*(\d+)\s*$/m.exec(text)?.[1]
  const tasks: ParsedTask[] = []
  for (const line of text.split('\n')) {
    const m = TASK_RE.exec(line) // top-level checkbox lines only: indented lines are notes
    if (!m) continue
    const [, box, rest, num] = m
    const fields: Record<string, string> = {}
    const body = rest!.replace(FIELD_RE, (_, k: string, val: string) => {
      fields[k] = val.trim()
      return ''
    }).trim()
    if (!body) continue
    tasks.push({
      num: num ? Number(num) : null,
      task: body,
      status: FROM_BOX[box!] ?? null,
      owner: fields.owner ?? '',
      area: fields.area ?? '',
    })
  }
  return { id, version: v ? Number(v) : null, tasks }
}

export type Op =
  | { op: 'update'; num: number; expected_version: number; task?: string; status?: Status; owner?: string; area?: string }
  | { op: 'add'; task: string; status: Status; owner: string; area: string; after?: number; position?: number }
  | { op: 'move'; num: number; after?: number; before?: number }

/** The operations that turn `base` (what the note was rendered from) into what the note says now. */
export function diff(base: ListState, edited: ReturnType<typeof parse>): { ops: Op[]; ignoredDeletes: number[] } {
  const byNum = new Map(base.tasks.map(t => [t.num, t]))
  const ops: Op[] = []
  const seen: number[] = []
  let lastKnown: number | null = null
  let leadingNew = 0
  for (const p of edited.tasks) {
    const t = p.num === null ? undefined : byNum.get(p.num)
    if (p.num !== null && t && !seen.includes(p.num)) {
      seen.push(p.num)
      lastKnown = p.num
      const up: Op & { op: 'update' } = { op: 'update', num: p.num, expected_version: t.version }
      if (p.task !== clean(t.task)) up.task = p.task
      if (p.status && p.status !== t.status) up.status = p.status
      if (p.owner !== clean(t.owner)) up.owner = p.owner
      if (p.area !== clean(t.area)) up.area = p.area
      if (Object.keys(up).length > 3) ops.push(up)
    } else if (p.num === null) {
      const add: Op & { op: 'add' } = { op: 'add', task: p.task, status: p.status ?? 'todo', owner: p.owner, area: p.area }
      if (lastKnown !== null) add.after = lastKnown
      else add.position = leadingNew++
      ops.push(add)
    }
    // a ^tN that is not in the list (deleted elsewhere, or mistyped) is ignored
  }
  // Reorder known tasks to the note's order, anchored on neighbours (tasks missing from the
  // note keep their place). Moves go after the edits and adds.
  const current = base.tasks.map(t => t.num).filter(n => seen.includes(n))
  for (let i = 0; i < seen.length; i++) {
    const num = seen[i]!
    if (current[i] === num) continue
    current.splice(current.indexOf(num), 1)
    current.splice(i, 0, num)
    ops.push(i === 0 ? { op: 'move', num, before: current[1]! } : { op: 'move', num, after: seen[i - 1]! })
  }
  const ignoredDeletes = base.tasks.map(t => t.num).filter(n => !seen.includes(n))
  return { ops, ignoredDeletes }
}
