// Runs the sync engine against a live service with an in-memory note. Skipped without AGENT_TODO_TEST_URL.
import assert from 'node:assert/strict'
import { test } from 'node:test'

import { ListSync } from '../src/engine'
import type { ListState } from '../src/format'

const URL = process.env.AGENT_TODO_TEST_URL
const skip = !URL && 'AGENT_TODO_TEST_URL not set'

async function api(method: string, path: string, body?: unknown) {
  const res = await fetch(URL + path, {
    method, headers: { 'Content-Type': 'application/json', 'X-Actor': 'engine-test' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  return res.status === 204 ? null : res.json()
}

async function until(check: () => boolean | Promise<boolean>, what: string, ms = 5000) {
  const end = Date.now() + ms
  while (Date.now() < end) {
    if (await check()) return
    await new Promise(r => setTimeout(r, 50))
  }
  assert.fail(`timed out waiting for ${what}`)
}

function harness(listId: string, base: ListState | null = null, initial: string | null = null) {
  const note = { text: initial as string | null, writes: 0 }
  const notices: string[] = []
  const saved: { base: ListState | null } = { base }
  const sync = new ListSync(URL!, listId, 'obsidian-test', {
    read: async () => note.text,
    write: async c => { note.text = c; note.writes++ },
  }, {
    fetch: (i, init) => fetch(i, init),
    notice: m => notices.push(m),
    saveBase: async (_, s) => { saved.base = s },
  }, base)
  return { sync, note, notices, saved }
}

test('server changes reach the note live, both ways', { skip }, async () => {
  const list = await api('POST', '/api/lists', { title: 'Obsidian sync test', tasks: [{ task: 'alpha' }, { task: 'beta', owner: 'amy' }] })
  const { sync, note, notices } = harness(list.id)
  void sync.start()
  await until(() => note.text?.includes('- [ ] alpha ^t1') ?? false, 'first render')
  assert.equal(sync.status, 'live')

  // server -> note
  await api('PATCH', `/api/lists/${list.id}/tasks/1`, { status: 'done', notes_append: 'shipped' })
  await until(() => note.text!.includes('- [x] alpha ^t1'), 'remote change rendered')
  assert.match(note.text!, /^ {4}- \[.*engine-test\] shipped$/m)

  // note -> server: tick a box, rename, add a line
  note.text = note.text!
    .replace('- [ ] beta [owner:: amy] ^t2', '- [/] beta renamed [owner:: amy] [area:: Docs] ^t2')
    .replace('_No tasks yet._', '') + '- [ ] gamma from obsidian\n'
  await sync.push()
  await until(async () => (await api('GET', `/api/lists/${list.id}`)).tasks.length === 3, 'server got the add')
  const server = await api('GET', `/api/lists/${list.id}`)
  const beta = server.tasks.find((t: { num: number }) => t.num === 2)
  assert.equal(beta.status, 'in_progress')
  assert.equal(beta.task, 'beta renamed')
  assert.equal(beta.area, 'Docs')
  assert.equal(beta.updated_by, 'obsidian-test')
  // ...and the event re-renders the note with the new task's id
  await until(() => note.text!.includes('- [ ] gamma from obsidian ^t3'), 'new task got its id in the note')

  // deleting a line is not synced: it comes back, with a notice
  note.text = note.text!.replace(/^- \[ \] gamma from obsidian \^t3\n/m, '')
  await sync.push()
  assert.match(note.text!, /\^t3/)
  assert.ok(notices.some(n => n.includes('not synced')))

  await sync.stop()
  await api('DELETE', `/api/lists/${list.id}`)
})

test('offline edits are pushed on start, then the stream resumes from the held version', { skip }, async () => {
  const list = await api('POST', '/api/lists', { title: 'Offline test', tasks: [{ task: 'one' }, { task: 'two' }] })
  const first = harness(list.id)
  void first.sync.start()
  await until(() => first.note.text?.includes('^t2') ?? false, 'first render')
  await first.sync.stop()

  // While "Obsidian is closed": the person ticks #1, a teammate blocks #2.
  const edited = first.note.text!.replace('- [ ] one ^t1', '- [x] one ^t1')
  await api('PATCH', `/api/lists/${list.id}/tasks/2`, { status: 'blocked' })

  const second = harness(list.id, first.saved.base, edited)
  void second.sync.start()
  await until(() => second.note.text!.includes('- [x] one ^t1') && second.note.text!.includes('- [!] two ^t2'),
    'both changes in the note')
  const server = await api('GET', `/api/lists/${list.id}`)
  assert.deepEqual(server.tasks.map((t: { status: string }) => t.status), ['done', 'blocked'])
  await second.sync.stop()
  await api('DELETE', `/api/lists/${list.id}`)
})

test('a conflicting edit is refused and the note shows the latest list', { skip }, async () => {
  const list = await api('POST', '/api/lists', { title: 'Conflict test', tasks: [{ task: 'one' }] })
  const h = harness(list.id)
  void h.sync.start()
  await until(() => h.note.text?.includes('^t1') ?? false, 'first render')
  await h.sync.stop() // freeze our view at v1
  await api('PATCH', `/api/lists/${list.id}/tasks/1`, { task: 'one (renamed elsewhere)' })
  const stale = harness(list.id, h.saved.base, h.note.text!.replace('- [ ] one ^t1', '- [ ] one (renamed here) ^t1'))
  await stale.sync.push()
  assert.ok(stale.notices.some(n => n.includes('same time')))
  await api('DELETE', `/api/lists/${list.id}`)
})
