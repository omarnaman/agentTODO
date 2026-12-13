// Keeps one Agent Todo list and one note in step, with no dependency on Obsidian.
//
// Server -> note: one Server-Sent Events stream per list. The first event is a snapshot (or,
// when we hold a version, only what changed since). Each change event carries the changed
// tasks, deleted numbers and the full order, applied to the held state with no refetch; the
// note is then re-rendered. Streams are renewed every few minutes from the held version.
//
// Note -> server: when the note changes (and the change is not our own write), the note is
// parsed and compared with the state it was rendered from; the differences go to the server
// as one batch, guarded per task by expected_version. The server's change event then comes
// back through the stream and re-renders the note.

import { diff, parse, render, type ListState, type Status, type Task } from './format'

export interface NoteIO {
  read(): Promise<string | null>
  write(content: string): Promise<void>
}

export interface Host {
  fetch: typeof fetch
  notice(message: string): void
  /** Persist the state the note was last rendered from, so offline edits can be diffed later. */
  saveBase(listId: string, state: ListState | null): Promise<void>
  onStatus?(listId: string, status: SyncStatus): void
}

export type SyncStatus = 'connecting' | 'live' | 'offline' | 'missing'

type Wire = Omit<Task, 'notes' | 'version'> & { notes: string; version: number }
type Event =
  | { type: 'snapshot'; version: number; list: ListState & { tasks: Wire[] } }
  | { type: 'change'; from_version: number; version: number; list: Omit<ListState, 'tasks'>;
      tasks: Wire[]; deleted: number[]; order: number[] }
  | { type: 'list_deleted'; list_id: string }

const STREAM_SECONDS = 300
const DEBOUNCE_MS = 1000

function task(t: Wire): Task {
  return { num: t.num, task: t.task, status: t.status as Status, owner: t.owner, area: t.area, notes: t.notes,
           version: t.version }
}

/** Apply one event; null means "cannot apply: start over from a snapshot". */
export function applyEvent(base: ListState | null, ev: Event): ListState | null | 'deleted' {
  if (ev.type === 'list_deleted') return 'deleted'
  if (ev.type === 'snapshot') return { ...ev.list, tasks: ev.list.tasks.map(task) }
  if (!base || base.version < ev.from_version) return null
  if (ev.version <= base.version) return base
  const byNum = new Map(base.tasks.map(t => [t.num, t]))
  for (const t of ev.tasks) byNum.set(t.num, task(t))
  for (const n of ev.deleted) byNum.delete(n)
  if (ev.order.some(n => !byNum.has(n))) return null
  const { id, title, description, version, archived, counts } = { ...base, ...ev.list, version: ev.version }
  return { id, title, description, version, archived, counts, tasks: ev.order.map(n => byNum.get(n)!) }
}

export class ListSync {
  status: SyncStatus = 'connecting'
  private stopped = false
  private ctrl: AbortController | null = null
  private lastWritten: string | null = null
  private lastPushed: string | null = null
  private timer: ReturnType<typeof setTimeout> | null = null
  private pushing: Promise<void> | null = null
  private backoff = 1000
  private loop: Promise<void> | null = null

  constructor(
    readonly server: string,
    readonly listId: string,
    private actor: string,
    private io: NoteIO,
    private host: Host,
    public base: ListState | null = null,
  ) {}

  get webUrl(): string {
    return `${this.server}/${this.listId}`
  }

  /** Push edits made while we were not running, then follow the stream. */
  start(): Promise<void> {
    this.loop = (async () => {
      if (this.base) {
        const text = await this.io.read()
        if (text !== null && text !== render(this.base, this.webUrl)) await this.push(text)
      }
      await this.follow()
    })()
    return this.loop
  }

  async stop(): Promise<void> {
    this.stopped = true
    if (this.timer) clearTimeout(this.timer)
    this.ctrl?.abort()
    await this.loop?.catch(() => {})
  }

  /** Call when the note changed on disk; our own writes are recognised and ignored. */
  noteChanged(): void {
    if (this.timer) clearTimeout(this.timer)
    this.timer = setTimeout(() => {
      this.timer = null
      void this.io.read().then(text => {
        if (text !== null && text !== this.lastWritten) return this.push(text)
      })
    }, DEBOUNCE_MS)
  }

  /** Send the note's edits now (tests call this; the debounce calls it in the app). */
  async push(text?: string): Promise<void> {
    while (this.pushing) await this.pushing
    this.pushing = this.doPush(text).finally(() => (this.pushing = null))
    return this.pushing
  }

  private async doPush(given?: string): Promise<void> {
    const text = given ?? (await this.io.read())
    if (text === null || !this.base || text === this.lastWritten) return
    const parsed = parse(text)
    if (parsed.id && parsed.id !== this.listId) return
    const { ops, ignoredDeletes } = diff(this.base, parsed)
    this.lastPushed = text
    if (ignoredDeletes.length) {
      this.host.notice(`Agent Todo: deleting tasks from the note is not synced (#${ignoredDeletes.join(', #')} restored). Delete them in the web UI.`)
    }
    if (!ops.length) {
      await this.writeNote() // put back anything the note cannot change (notes, deleted lines)
      return
    }
    try {
      const res = await this.host.fetch(`${this.server}/api/lists/${this.listId}/batch`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Actor': this.actor },
        body: JSON.stringify({ ops }),
      })
      if (!res.ok) {
        const err = (await res.json().catch(() => ({}))) as { error?: { message?: string; code?: string } }
        const conflict = res.status === 409
        this.host.notice(conflict
          ? `Agent Todo: someone changed ${this.listId} at the same time; your edit was not applied. The note shows the latest list.`
          : `Agent Todo: could not save ${this.listId}: ${err.error?.message ?? res.status}`)
        await this.writeNote()
      }
      // On success the change event comes back through the stream and re-renders the note.
    } catch {
      this.host.notice(`Agent Todo: ${this.server} is unreachable; your edit to ${this.listId} will be sent when it is back.`)
    }
  }

  private async writeNote(): Promise<void> {
    if (!this.base) return
    const content = render(this.base, this.webUrl)
    this.lastWritten = content
    if ((await this.io.read()) !== content) await this.io.write(content)
  }

  private setStatus(s: SyncStatus): void {
    if (this.status !== s) {
      this.status = s
      this.host.onStatus?.(this.listId, s)
    }
  }

  private async follow(): Promise<void> {
    while (!this.stopped) {
      this.ctrl = new AbortController()
      const since = this.base ? `&since=${this.base.version}` : ''
      try {
        const res = await this.host.fetch(
          `${this.server}/api/lists/${this.listId}/events?max_seconds=${STREAM_SECONDS}${since}`,
          { headers: { Accept: 'text/event-stream' }, signal: this.ctrl.signal },
        )
        if (res.status === 404) {
          this.setStatus('missing')
          await this.sleep(60_000)
          continue
        }
        if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`)
        this.setStatus('live')
        this.backoff = 1000
        if (await this.read(res.body)) continue // restart requested
      } catch {
        if (this.stopped) return
        this.setStatus('offline')
        await this.sleep(this.backoff)
        this.backoff = Math.min(this.backoff * 2, 30_000)
        // An unsent local edit goes out as soon as we are back.
        if (this.base) {
          const text = await this.io.read()
          if (text !== null && text !== this.lastWritten && text !== render(this.base, this.webUrl)) await this.push(text)
        }
      }
    }
  }

  /** Read one stream to its end. Returns true when we must reconnect from a snapshot. */
  private async read(body: ReadableStream<Uint8Array>): Promise<boolean> {
    const reader = body.getReader()
    const decoder = new TextDecoder()
    let buf = ''
    for (;;) {
      const { value, done } = await reader.read()
      if (done) return false
      buf += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n')
      let cut: number
      while ((cut = buf.indexOf('\n\n')) >= 0) {
        const block = buf.slice(0, cut)
        buf = buf.slice(cut + 2)
        const data = block.split('\n').filter(l => l.startsWith('data:')).map(l => l.slice(5).trimStart()).join('\n')
        if (!data) continue
        const next = applyEvent(this.base, JSON.parse(data) as Event)
        if (next === 'deleted') {
          this.host.notice(`Agent Todo: list ${this.listId} was deleted on the server; the note is kept as it is.`)
          this.setStatus('missing')
          this.stopped = true
          await this.host.saveBase(this.listId, null)
          return false
        }
        if (next === null) {
          this.base = null
          this.ctrl?.abort()
          return true
        }
        if (next === this.base) continue
        this.base = next
        await this.host.saveBase(this.listId, next)
        if (this.pushing) await this.pushing
        // If the person is mid-edit, send their edit first; the next event re-renders.
        const text = await this.io.read()
        const unsent = text !== null && text !== this.lastWritten && text !== this.lastPushed
        if (this.timer || (unsent && this.lastWritten !== null)) continue
        await this.writeNote()
      }
    }
  }

  private sleep(ms: number): Promise<void> {
    return new Promise(resolve => {
      const t = setTimeout(resolve, ms)
      this.ctrl?.signal.addEventListener('abort', () => {
        clearTimeout(t)
        resolve()
      }, { once: true })
    })
  }
}
