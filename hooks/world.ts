import type { Steps } from './acp/steps'
import type { Adapter } from './adapter'
import type { Children } from './children'
import type { Installs } from './install'
import type { AgentRecord, Records } from './record'
import type { Asking, Handed, Inbox } from './steer'

export type Turn = { prompt: string; done?: true; wake?: true; failure?: string }
export type Launch = {
  record: AgentRecord
  prompt: string
  background: boolean
  nestedKey?: string
  bound?: string
}
type Started = { harness: string; mode?: string; cwd: string }

export type World = Steps<Handed> &
  Children &
  Records &
  Installs &
  Asking & {
    adapters: ReadonlyMap<string, Adapter>
    defaultModel: string
    latest: ReadonlySet<string>
    timeoutMinutes: number
    turns: Map<string, Turn>
    seeds: Map<string, string>
    launches: Map<string, Launch>
    started: Map<string, Started>
    others: Set<string>
    inboxes: Map<string, Inbox>
  }
