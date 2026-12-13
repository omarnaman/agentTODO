import { expect, mock, test } from 'claude-code/testing'
import type { TestBody } from 'claude-code/testing'

const PANE = {
  plugin: 'agent-todo',
  component: 'Pane',
  requestId: 'agent-todo',
  props: {
    title: 'Todo',
    isFocused: false,
    bodyColumns: 60,
    placement: 'dock',
    scroll: { offset: 0, bodyRows: 30 },
    view: {},
  },
} as const

const COMPOSE = {
  model: 'claude-opus-5-5',
  promptModel: 'claude-opus-5-5',
  surfaces: ['terminal'],
  tools: [],
  outputStyle: null,
  traits: [],
} as const

const RUN = { origin: { kind: 'composer' }, presentation: { isFullscreen: false, columns: 120 } } as const

type On = Parameters<TestBody>[1]

const COUNTS = { todo: 1, in_progress: 1, blocked: 1, done: 1, total: 4 }
const TASKS = [
  { num: 1, task: 'Write tests', status: 'done', owner: 'amy', area: 'QA' },
  { num: 2, task: 'Ship the container', status: 'in_progress', owner: 'claude', area: 'Ops',
    notes: '[2026-12-13 10:00 claude] image builds\n[2026-12-13 11:30 amy] needs the healthcheck',
    updated_at: '2026-12-13T11:30:00+00:00', updated_by: 'amy' },
  { num: 3, task: 'Wait on legal', status: 'blocked', owner: '', area: '' },
  { num: 4, task: 'Announce release', status: 'todo', owner: '', area: '' },
]

function sse(event: string, version: number | null, data: unknown): string {
  return `${version === null ? '' : `id: ${version}\n`}event: ${event}\ndata: ${JSON.stringify(data)}\n\n`
}

function snapshotEvent(id: string, title = `List ${id}`) {
  return sse('snapshot', 3, {
    type: 'snapshot', list_id: id, version: 3,
    list: { id, title, version: 3, archived: false, counts: COUNTS, tasks: TASKS },
  })
}

function changeEvent(id: string) {
  // #4 done, #3 deleted, a new #5 first
  return sse('change', 4, {
    type: 'change', list_id: id, from_version: 3, version: 4,
    list: { id, title: `List ${id}`, version: 4, archived: false,
            counts: { todo: 1, in_progress: 1, blocked: 0, done: 2, total: 4 } },
    tasks: [
      { num: 4, task: 'Announce release', status: 'done', owner: 'bob', area: '' },
      { num: 5, task: 'Fresh task from a teammate', status: 'todo', owner: '', area: '' },
    ],
    deleted: [3],
    order: [5, 1, 2, 4],
    activity: [],
  })
}

/** The engine beneath the mod: a clock the test moves, and a server whose stream bodies the test queues. */
function engine(on: On, bodies: string[], urls: string[]) {
  const clock = mock.clock(on, { now: 1_700_000_000_000 })
  on('command.register', (_, e) => ({ value: { command: e.name } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('ui.close', () => ({ value: undefined }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('http.fetch', (_, e) => {
    urls.push(e.url)
    const body = bodies.shift()
    if (body === undefined) throw new Error('ECONNREFUSED')
    return { value: { status: 200, ok: true, headers: { 'content-type': 'text/event-stream' }, text: body } }
  })
  return clock
}

const start = ($: Parameters<TestBody>[0]) => $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

test('/todo <id> subscribes and draws the snapshot from the stream', async ($, on) => {
  const urls: string[] = []
  const clock = engine(on, [snapshotEvent('amber-falcon-river')], urls)
  await start($)

  const ran = await $.command.run({ ...RUN, command: 'todo', args: 'Amber Falcon River' })
  expect(ran.text).toMatch(/^Showing amber-falcon-river/)
  await clock.advance(1)
  expect(urls[0]).toBe('http://localhost:8080/api/lists/amber-falcon-river/events?max_seconds=240')

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...PANE, surface })
    expect((await ui.find({ type: 'Text', text: /List amber-falcon-river/ }))?.text).toBe('List amber-falcon-river')
    expect(await ui.find({ type: 'Text', text: /Ship the container/ })).toBeTruthy()
    expect(await ui.find({ type: 'Text', text: /1\/4 done/ })).toBeTruthy()
    await ui.unmount()
  }
})

test('change events are applied in place, and the reconnect resumes from the held version', async ($, on) => {
  const urls: string[] = []
  const id = 'amber-falcon-river'
  const clock = engine(on, [snapshotEvent(id) + ': ping\n\n' + changeEvent(id)], urls)
  await start($)
  await $.command.run({ ...RUN, command: 'todo', args: id })
  await clock.advance(1)

  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Text', text: /Fresh task from a teammate/ })).toBeTruthy()
  expect(await ui.find({ type: 'Text', text: /Wait on legal/ })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: /2\/4 done/ })).toBeTruthy()
  await ui.unmount()

  // The stream ended (max_seconds): one reconnect, asking only for what came after v4.
  await clock.advance(1000)
  expect(urls.length).toBe(2)
  expect(urls[1]).toBe(`http://localhost:8080/api/lists/${id}/events?max_seconds=240&since=4`)
})

test('/todo rejects something that is not a list id', async ($, on) => {
  engine(on, [], [])
  await start($)
  const ran = await $.command.run({ ...RUN, command: 'todo', args: 'hello' })
  expect(ran.text).toMatch(/not a list id/)
})

test('the pane follows the list Claude edits through the MCP tools', async ($, on) => {
  const urls: string[] = []
  const clock = engine(on, [snapshotEvent('brisk-otter-lake')], urls)
  on('tool.call', () => ({ result: {}, text: 'Updated #2 [Done]' }))
  await start($)

  await $.tool.call({ tool: 'mcp__plugin_agent-todo_agent-todo__todo_update_task', list_id: 'brisk-otter-lake', num: 2 })
  await clock.advance(1)
  expect(urls[0]).toMatch(/\/api\/lists\/brisk-otter-lake\/events/)

  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Text', text: /List brisk-otter-lake/ })).toBeTruthy()
  await ui.unmount()

  // A second edit to the same list opens no new stream: the open one brings the change.
  await $.tool.call({ tool: 'mcp__plugin_agent-todo_agent-todo__todo_update_task', list_id: 'brisk-otter-lake', num: 3 })
  await clock.settle()
  expect(urls.length).toBe(1)
})

test('the active list is named in the system prompt', async ($, on) => {
  const clock = engine(on, [snapshotEvent('amber-falcon-river')], [])
  on('prompt.compose', () => ({ sections: [{ id: 'intro', text: 'hi', scope: 'shared' as const }] }))
  await start($)

  expect((await $.prompt.compose(COMPOSE)).sections.length).toBe(1)
  await $.command.run({ ...RUN, command: 'todo', args: 'amber-falcon-river' })
  await clock.advance(1)
  const added = (await $.prompt.compose(COMPOSE)).sections.at(-1)
  expect(added?.id).toBe('agent-todo:active-list')
  expect(added?.text).toMatch(/amber-falcon-river \("List amber-falcon-river"\)/)
})

test('an unreachable service shows a warning and retries', async ($, on) => {
  const urls: string[] = []
  const clock = engine(on, [], urls)
  await start($)
  await $.command.run({ ...RUN, command: 'todo', args: 'amber-falcon-river' })
  await clock.advance(1)

  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: /cannot reach/ })).toBeTruthy()
  await ui.unmount()
  await clock.advance(1500)
  expect(urls.length).toBe(2)
})

test('a deleted list stops the stream', async ($, on) => {
  const urls: string[] = []
  const id = 'amber-falcon-river'
  const clock = engine(on, [snapshotEvent(id) + sse('list_deleted', null, { type: 'list_deleted', list_id: id })], urls)
  await start($)
  await $.command.run({ ...RUN, command: 'todo', args: id })
  await clock.advance(1)

  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: /deleted/ })).toBeTruthy()
  await ui.unmount()
  await clock.advance(60_000)
  expect(urls.length).toBe(1)
})

test('selecting a task opens its details; back returns to the list', async ($, on) => {
  const clock = engine(on, [snapshotEvent('amber-falcon-river')], [])
  await start($)
  await $.command.run({ ...RUN, command: 'todo', args: 'amber-falcon-river' })
  await clock.advance(1)

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...PANE, surface })
    await ui.press({ key: 't2' })
    expect(await ui.find({ type: 'Text', text: /^#2 Ship the container/ })).toBeTruthy()
    expect(await ui.find({ type: 'Text', text: /In progress/ })).toBeTruthy()
    expect(await ui.find({ type: 'Text', text: /^Ops$/ })).toBeTruthy()
    expect(await ui.find({ type: 'Text', text: /Dec 13 11:30 UTC by amy/ })).toBeTruthy()
    expect(await ui.find({ type: 'Text', text: /needs the healthcheck/ })).toBeTruthy()

    await ui.press({ key: 'next' })
    expect(await ui.find({ type: 'Text', text: /^#3 Wait on legal/ })).toBeTruthy()
    expect(await ui.find({ type: 'Text', text: /none/ })).toBeTruthy()

    await ui.press({ key: 'back' })
    expect(await ui.find({ type: 'Text', text: /1\/4 done/ })).toBeTruthy()
    await ui.unmount()
  }
})

test('details of a task deleted elsewhere fall back to the list', async ($, on) => {
  const id = 'amber-falcon-river'
  // first stream: the snapshot; after the renewal: a change that deletes #3
  const clock = engine(on, [snapshotEvent(id), changeEvent(id)], [])
  await start($)
  await $.command.run({ ...RUN, command: 'todo', args: id })
  await clock.advance(1)
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 't3' })
  expect(await ui.find({ type: 'Text', text: /^#3 Wait on legal/ })).toBeTruthy()

  await clock.advance(1000)
  expect(await ui.find({ type: 'Text', text: /^#3 Wait on legal/ })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: /2\/4 done/ })).toBeTruthy()
  await ui.unmount()
})
