export type TaskStatus = 'todo' | 'in_progress' | 'blocked' | 'done'

export type TaskRow = {
  num: number
  task: string
  status: TaskStatus
  owner: string
  area: string
  /** shown in the task's details view; absent in snapshots stored by older versions */
  notes?: string
  updated_at?: string
  updated_by?: string
  created_at?: string
}

export type Counts = Record<TaskStatus | 'total', number>

/** The list the panel shows, as last fetched from the service. */
export type Snapshot = {
  id: string
  title: string
  version: number
  archived: boolean
  counts: Counts
  tasks: TaskRow[]
  /** epoch ms of the last successful fetch */
  fetchedAt: number
  /** set when the last refresh failed; the rest is the previous good copy */
  error?: string
}

declare module 'claude-code' {
  interface PluginState {
    'agent-todo': {
      /** three-word id of the list on show, or null */
      active: Shaped<string | null>
      snapshot: Shaped<Snapshot | null>
      /** number of the task whose details are open in the pane, or null for the list */
      selected: Shaped<number | null>
    }
  }
}
