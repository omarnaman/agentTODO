import { App, Modal, Notice, normalizePath, Plugin, PluginSettingTab, Setting, TFile } from 'obsidian'

import { ListSync, type SyncStatus } from './engine'
import { parse, type ListState } from './format'

interface Settings {
  serverUrl: string
  folder: string
  actor: string
  lists: string[]
}

interface Data {
  settings: Settings
  /** per list: the state its note was last rendered from (lets offline edits be diffed) */
  bases: Record<string, ListState>
  /** per list: the note's path, so renames and custom names keep working */
  paths: Record<string, string>
}

const DEFAULTS: Settings = { serverUrl: 'http://localhost:8080', folder: 'Agent Todo', actor: 'obsidian', lists: [] }
const ID_RE = /^[a-z]+-[a-z]+-[a-z]+$/

function normalizeId(raw: string): string {
  const id = raw.trim().replace(/^.*\//, '').replace(/\.(md|json|csv)$/, '')
  return id.toLowerCase().replace(/[\s_.\-]+/g, '-').replace(/^-+|-+$/g, '')
}

export default class AgentTodoSync extends Plugin {
  data!: Data
  syncs = new Map<string, ListSync>()
  statusEl!: HTMLElement

  async onload(): Promise<void> {
    const stored = (await this.loadData()) as Partial<Data> | null
    this.data = {
      settings: { ...DEFAULTS, ...(stored?.settings ?? {}) },
      bases: stored?.bases ?? {},
      paths: stored?.paths ?? {},
    }
    this.statusEl = this.addStatusBarItem()
    this.addSettingTab(new SettingsTab(this.app, this))

    this.addCommand({
      id: 'sync-list',
      name: 'Sync a list into a note…',
      callback: () => new IdModal(this.app, id => void this.addList(id)).open(),
    })
    this.addCommand({
      id: 'create-list-from-note',
      name: 'Create a list from the current note',
      checkCallback: checking => {
        const file = this.app.workspace.getActiveFile()
        if (!file || file.extension !== 'md') return false
        if (!checking) void this.createFromNote(file)
        return true
      },
    })
    this.addCommand({
      id: 'stop-syncing',
      name: 'Stop syncing the current note',
      checkCallback: checking => {
        const id = this.listOfActive()
        if (!id) return false
        if (!checking) void this.removeList(id)
        return true
      },
    })
    this.addCommand({
      id: 'open-in-browser',
      name: 'Open the current list in the browser',
      checkCallback: checking => {
        const id = this.listOfActive()
        if (!id) return false
        if (!checking) window.open(`${this.server}/${id}`)
        return true
      },
    })

    this.registerEvent(this.app.vault.on('modify', file => {
      if (!(file instanceof TFile)) return
      for (const [id, path] of Object.entries(this.data.paths)) {
        if (path === file.path) this.syncs.get(id)?.noteChanged()
      }
    }))
    this.registerEvent(this.app.vault.on('rename', (file, oldPath) => {
      for (const [id, path] of Object.entries(this.data.paths)) {
        if (path === oldPath) {
          this.data.paths[id] = file.path
          void this.persist()
        }
      }
    }))

    this.app.workspace.onLayoutReady(() => {
      for (const id of this.data.settings.lists) this.startSync(id)
      this.showStatus()
    })
  }

  async onunload(): Promise<void> {
    await Promise.all([...this.syncs.values()].map(s => s.stop()))
  }

  get server(): string {
    return this.data.settings.serverUrl.replace(/\/+$/, '')
  }

  async persist(): Promise<void> {
    await this.saveData(this.data)
  }

  listOfActive(): string | null {
    const file = this.app.workspace.getActiveFile()
    if (!file) return null
    return Object.entries(this.data.paths).find(([, p]) => p === file.path)?.[0] ?? null
  }

  notePath(id: string): string {
    return this.data.paths[id] ?? normalizePath(`${this.data.settings.folder}/${id}.md`)
  }

  startSync(id: string): void {
    if (this.syncs.has(id)) return
    const path = this.notePath(id)
    this.data.paths[id] = path
    const vault = this.app.vault
    const io = {
      read: async () => {
        const f = vault.getAbstractFileByPath(this.data.paths[id] ?? path)
        return f instanceof TFile ? vault.read(f) : null
      },
      write: async (content: string) => {
        const p = this.data.paths[id] ?? path
        const f = vault.getAbstractFileByPath(p)
        if (f instanceof TFile) {
          await vault.process(f, () => content)
          return
        }
        const dir = p.split('/').slice(0, -1).join('/')
        if (dir && !vault.getAbstractFileByPath(dir)) await vault.createFolder(dir)
        await vault.create(p, content)
      },
    }
    const sync = new ListSync(this.server, id, this.data.settings.actor || 'obsidian', io, {
      fetch: (input, init) => fetch(input, init),
      notice: message => new Notice(message, 8000),
      saveBase: async (listId, state) => {
        if (state) this.data.bases[listId] = state
        else delete this.data.bases[listId]
        await this.persist()
      },
      onStatus: () => this.showStatus(),
    }, this.data.bases[id] ?? null)
    this.syncs.set(id, sync)
    void sync.start()
  }

  async addList(raw: string): Promise<void> {
    const id = normalizeId(raw)
    if (!ID_RE.test(id)) {
      new Notice(`"${raw}" is not a list id. Ids are three words, like amber-falcon-river.`)
      return
    }
    if (!this.data.settings.lists.includes(id)) this.data.settings.lists.push(id)
    await this.persist()
    this.startSync(id)
    new Notice(`Agent Todo: syncing ${id} into ${this.notePath(id)}`)
  }

  async removeList(id: string): Promise<void> {
    await this.syncs.get(id)?.stop()
    this.syncs.delete(id)
    this.data.settings.lists = this.data.settings.lists.filter(l => l !== id)
    delete this.data.bases[id]
    delete this.data.paths[id]
    await this.persist()
    this.showStatus()
    new Notice(`Agent Todo: stopped syncing ${id}; the note is kept.`)
  }

  /** Turn a note of checkboxes into a new list, and keep that note synced with it. */
  async createFromNote(file: TFile): Promise<void> {
    const text = await this.app.vault.read(file)
    if (parse(text).id) {
      new Notice('This note is already synced with a list.')
      return
    }
    const tasks = parse(text).tasks.map(t => ({ task: t.task, status: t.status ?? 'todo', owner: t.owner, area: t.area }))
    const title = /^# (.+)$/m.exec(text)?.[1]?.trim() || file.basename
    try {
      const res = await fetch(`${this.server}/api/lists`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Actor': this.data.settings.actor || 'obsidian' },
        body: JSON.stringify({ title, tasks }),
      })
      const body = await res.json()
      if (!res.ok) throw new Error(body?.error?.message ?? `HTTP ${res.status}`)
      this.data.paths[body.id] = file.path
      this.data.settings.lists.push(body.id)
      await this.persist()
      this.startSync(body.id)
      new Notice(`Agent Todo: created ${body.id} with ${tasks.length} tasks; this note now stays in sync.`)
    } catch (err) {
      new Notice(`Agent Todo: could not create the list: ${(err as Error).message}`)
    }
  }

  showStatus(): void {
    const states = [...this.syncs.values()].map(s => s.status)
    if (!states.length) {
      this.statusEl.setText('')
      return
    }
    const count = (s: SyncStatus) => states.filter(x => x === s).length
    const live = count('live')
    this.statusEl.setText(live === states.length ? `Todo: ${live} live` : `Todo: ${live}/${states.length} live`)
    this.statusEl.setAttr('title', [...this.syncs.entries()].map(([id, s]) => `${id}: ${s.status}`).join('\n'))
  }

  async restartAll(): Promise<void> {
    const ids = [...this.syncs.keys()]
    await Promise.all([...this.syncs.values()].map(s => s.stop()))
    this.syncs.clear()
    for (const id of ids) this.startSync(id)
    this.showStatus()
  }
}

class IdModal extends Modal {
  constructor(app: App, private done: (id: string) => void) {
    super(app)
  }

  onOpen(): void {
    this.titleEl.setText('Sync an Agent Todo list')
    let value = ''
    new Setting(this.contentEl)
      .setName('List id')
      .setDesc('Three words, like amber-falcon-river, or the list\'s web link.')
      .addText(t => {
        t.setPlaceholder('amber-falcon-river').onChange(v => (value = v))
        t.inputEl.addEventListener('keydown', e => {
          if (e.key === 'Enter') {
            this.close()
            this.done(value)
          }
        })
        window.setTimeout(() => t.inputEl.focus(), 0)
      })
    new Setting(this.contentEl).addButton(b => b.setButtonText('Sync').setCta().onClick(() => {
      this.close()
      this.done(value)
    }))
  }

  onClose(): void {
    this.contentEl.empty()
  }
}

class SettingsTab extends PluginSettingTab {
  constructor(app: App, private plugin: AgentTodoSync) {
    super(app, plugin)
  }

  display(): void {
    const { containerEl } = this
    const s = this.plugin.data.settings
    containerEl.empty()
    new Setting(containerEl)
      .setName('Service URL')
      .setDesc('Where the Agent Todo service runs, e.g. http://todo.lan:8080')
      .addText(t => t.setValue(s.serverUrl).onChange(async v => {
        s.serverUrl = v.trim()
        await this.plugin.persist()
      }))
      .addButton(b => b.setButtonText('Reconnect').onClick(() => void this.plugin.restartAll()))
    new Setting(containerEl)
      .setName('Folder')
      .setDesc('Where new list notes are created.')
      .addText(t => t.setValue(s.folder).onChange(async v => {
        s.folder = v.trim() || 'Agent Todo'
        await this.plugin.persist()
      }))
    new Setting(containerEl)
      .setName('Your name')
      .setDesc('Recorded in the list\'s activity log for edits made from Obsidian.')
      .addText(t => t.setValue(s.actor).onChange(async v => {
        s.actor = v.trim()
        await this.plugin.persist()
      }))
    containerEl.createEl('h3', { text: 'Synced lists' })
    for (const id of s.lists) {
      const sync = this.plugin.syncs.get(id)
      new Setting(containerEl)
        .setName(id)
        .setDesc(`${this.plugin.notePath(id)} · ${sync?.status ?? 'stopped'}`)
        .addButton(b => b.setButtonText('Stop syncing').onClick(async () => {
          await this.plugin.removeList(id)
          this.display()
        }))
    }
    new Setting(containerEl).addButton(b => b.setButtonText('Sync a list…').setCta().onClick(() =>
      new IdModal(this.app, async id => {
        await this.plugin.addList(id)
        this.display()
      }).open()))
  }
}
