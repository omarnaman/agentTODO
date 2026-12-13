import assert from 'node:assert/strict'
import { test } from 'node:test'

import { diff, parse, render, type ListState } from '../src/format'

const LIST: ListState = {
  id: 'amber-falcon-river', title: 'Ship v1', description: 'The goal.', version: 7, archived: false,
  counts: { todo: 1, in_progress: 1, blocked: 0, done: 1, total: 3 },
  tasks: [
    { num: 1, task: 'Write tests', status: 'done', owner: 'amy', area: 'QA', notes: 'line one\nline two', version: 2 },
    { num: 2, task: 'Deploy | fast', status: 'in_progress', owner: 'claude', area: '', notes: '', version: 4 },
    { num: 3, task: 'Announce', status: 'todo', owner: '', area: '', notes: '', version: 1 },
  ],
}

test('render then parse round-trips', () => {
  const md = render(LIST, 'http://x/amber-falcon-river')
  assert.match(md, /^agent-todo: amber-falcon-river$/m)
  assert.match(md, /^- \[x\] Write tests \[owner:: amy\] \[area:: QA\] \^t1$/m)
  assert.match(md, /^ {4}- line two$/m)
  const p = parse(md)
  assert.equal(p.id, 'amber-falcon-river')
  assert.equal(p.version, 7)
  assert.deepEqual(p.tasks.map(t => [t.num, t.status, t.owner]), [[1, 'done', 'amy'], [2, 'in_progress', 'claude'], [3, 'todo', '']])
  assert.deepEqual(diff(LIST, p).ops, [])
})

test('edits become guarded updates, new lines become adds, reorders become moves', () => {
  let md = render(LIST, 'u')
  md = md.replace('- [ ] Announce ^t3', '- [!] Announce loudly [owner:: bob] ^t3')
  md = md.replace('- [/] Deploy | fast [owner:: claude] ^t2', '- [x] Deploy | fast [owner:: claude] ^t2\n- [ ] Brand new [area:: Docs]')
  const { ops, ignoredDeletes } = diff(LIST, parse(md))
  assert.deepEqual(ops, [
    { op: 'update', num: 2, expected_version: 4, status: 'done' },
    { op: 'add', task: 'Brand new', status: 'todo', owner: '', area: 'Docs', after: 2 },
    { op: 'update', num: 3, expected_version: 1, task: 'Announce loudly', status: 'blocked', owner: 'bob' },
  ])
  assert.deepEqual(ignoredDeletes, [])

  const lines = render(LIST, 'u').split('\n')
  const t1 = lines.findIndex(l => l.endsWith('^t1'))
  const t3 = lines.findIndex(l => l.endsWith('^t3'))
  ;[lines[t1], lines[t3]] = [lines[t3]!, lines[t1]!]
  const moved = diff(LIST, parse(lines.join('\n'))).ops
  assert.deepEqual(moved, [{ op: 'move', num: 3, before: 1 }, { op: 'move', num: 2, after: 3 }].slice(0, moved.length))
  assert.equal(moved[0]!.op, 'move')
})

test('deleted lines are reported, not sent', () => {
  const md = render(LIST, 'u').replace(/^- \[ \] Announce \^t3\n/m, '')
  const { ops, ignoredDeletes } = diff(LIST, parse(md))
  assert.deepEqual(ops, [])
  assert.deepEqual(ignoredDeletes, [3])
})

test('our markers in task text cannot forge a field or an id', () => {
  const list = { ...LIST, tasks: [{ ...LIST.tasks[0]!, task: 'evil [owner:: x] ^t9' }] }
  const p = parse(render(list, 'u'))
  assert.equal(p.tasks.length, 1)
  assert.equal(p.tasks[0]!.num, 1)
  assert.equal(p.tasks[0]!.owner, 'amy')
})
