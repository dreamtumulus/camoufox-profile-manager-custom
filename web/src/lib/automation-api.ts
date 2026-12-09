// Client for the automation suite: engine, Claude flows, mail and monitoring.

export const AUTOMATION_BASE = '/api/v1/automation'

export interface EngineStatus {
  running: boolean
  port: number
  root: string
  pid: number | null
  error: string
}

export interface SuiteStatus {
  engine: EngineStatus
  mail: { base_url: string; has_api_key: boolean; worker: string; has_cf: boolean }
  telegram: { enabled: boolean; has_token: boolean }
}

export interface IdentityView {
  name: string
  email?: string | null
  group?: string | null
  note?: string | null
  proxy?: string | null
  proxy_display?: string
  locked?: boolean
  task?: { state?: string; message?: string; log?: string[] } | null
  platforms?: { platform: string; account_id: string; level: string; label: string; detail: string; usage?: { five?: { pct?: number }; week?: { pct?: number } } | null; money?: [string, string][] }[]
}

export interface GlobalStatus {
  id: string
  script: string
  title: string
  state: 'running' | 'done' | 'failed' | 'cancelled' | string
  message: string
  log: string[]
  params?: Record<string, unknown>
  instance?: string
  started_at?: number
  updated?: number
}

export interface TeamSummary {
  domain: string
  updated: string
  teams: number
  state: string
  admin: string
  seats: Record<string, number>
  members: string[]
  member_status: Record<string, { state?: string; at?: string }>
  sso: { ok?: boolean }
  join_mode: string
  spare_members: string[]
  member_source: string
}

export interface MonitorRow {
  email: string
  platform: string
  account_id: string
  level: string
  label: string
  detail: string
  five?: number | null
  week?: number | null
  money?: string
  archived?: boolean
  can_relogin?: boolean
  tag?: string
}

export interface MailDomain {
  name: string
  enabled: number
  status: string
  worker: string
  detail: string
  added_at: string
  checked_at: string
}

export interface SuiteSettings {
  mail: { base_url: string; api_key: string; worker: string; cf_token: string; cf_account: string }
  telegram: { enabled: boolean; bot_token: string; chat_id: string }
  monitor: { interval_seconds: number }
  domains_text: string
  platforms: { name: string; section: string; values: Record<string, string>; has_secret: boolean }[]
  secrets: Record<string, Record<string, string>>
  engine_root: string
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(AUTOMATION_BASE + path, {
    headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
    ...init,
  })
  if (!response.ok) {
    let detail = `${response.status}`
    try {
      const body = await response.json()
      detail = typeof body?.detail === 'string' ? body.detail : JSON.stringify(body?.detail ?? body)
    } catch {
      /* keep the status */
    }
    throw new Error(detail)
  }
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

export const automationAPI = {
  status: () => request<SuiteStatus>('/status'),
  startEngine: () => request<EngineStatus>('/engine/start', { method: 'POST' }),
  stopEngine: () => request<EngineStatus>('/engine/stop', { method: 'POST' }),
  restartEngine: () => request<EngineStatus>('/engine/restart', { method: 'POST' }),
  identities: () => request<IdentityView[]>('/identities'),
  scripts: () => request<{ name: string; title: string; global?: boolean }[]>('/scripts'),
  platforms: () => request<Record<string, unknown>[]>('/platforms'),
  scriptDefaults: (script: string) =>
    request<{ values: Record<string, unknown>; options?: Record<string, unknown> }>(`/script-defaults?script=${encodeURIComponent(script)}`),
  globalStatus: (script: string, instance = '') =>
    request<GlobalStatus | null>(`/global/status?script=${encodeURIComponent(script)}&instance=${encodeURIComponent(instance)}`),
  instances: (script: string) => request<GlobalStatus[]>(`/global/instances?script=${encodeURIComponent(script)}`),
  globalLog: (script: string, instance = '', offset = 0) =>
    request<{ text?: string; offset?: number; done?: boolean }>(
      `/global/log?script=${encodeURIComponent(script)}&instance=${encodeURIComponent(instance)}&offset=${offset}`,
    ),
  startGlobal: (script: string, params: Record<string, unknown>, instance = '') =>
    request<GlobalStatus>('/global/start', { method: 'POST', body: JSON.stringify({ script, params, instance }) }),
  cancelGlobal: (script: string, instance = '') =>
    request<unknown>('/global/cancel', { method: 'POST', body: JSON.stringify({ script, instance }) }),
  updateGlobal: (script: string, params: Record<string, unknown>, instance = '') =>
    request<unknown>('/global/update', { method: 'POST', body: JSON.stringify({ script, instance, params }) }),
  registerMothers: (body: {
    emails: string[]
    proxy_template: string
    captcha: 'browser' | 'nocaptcha'
    concurrency: number
    group: string
  }) => request<GlobalStatus>('/register-mothers', { method: 'POST', body: JSON.stringify(body) }),
  openTeam: (body: Record<string, unknown>) => request<GlobalStatus>('/team/open', { method: 'POST', body: JSON.stringify(body) }),
  teams: () => request<TeamSummary[]>('/teams'),
  teamStages: (domain: string) => request<{ domain: string; team: Record<string, unknown> | null; stages: { key: string; label: string; done: boolean; detail: string }[]; instance: GlobalStatus | null }>(`/teams/${encodeURIComponent(domain)}/stages`),
  runTeamStage: (domain: string, body: Record<string, unknown>) =>
    request<GlobalStatus>(`/teams/${encodeURIComponent(domain)}/stage`, { method: 'POST', body: JSON.stringify(body) }),
  team: (domain: string) => request<Record<string, unknown>>(`/teams/${encodeURIComponent(domain)}`),
  startRotate: (body: Record<string, unknown>) => request<GlobalStatus>('/rotate/start', { method: 'POST', body: JSON.stringify(body) }),
  stopRotate: (instance: string) => request<unknown>('/rotate/stop', { method: 'POST', body: JSON.stringify({ script: 'team_rotate', instance }) }),
  monitor: () => request<{ counts: Record<string, number>; rows: MonitorRow[]; changes: unknown[]; checked_at: string }>('/monitor'),
  monitorHistory: (email: string) => request<Record<string, unknown>[]>(`/monitor/history?email=${encodeURIComponent(email)}`),
  telegramTest: () => request<{ ok: boolean; result: unknown }>('/monitor/telegram/test', { method: 'POST' }),
  settings: () => request<SuiteSettings>('/settings'),
  saveSettings: (body: Record<string, unknown>) => request<SuiteSettings>('/settings', { method: 'PUT', body: JSON.stringify(body) }),
  mailDomains: () => request<{ domains: MailDomain[]; configured: boolean }>('/mail/domains'),
  addMailDomain: (name: string) => request<unknown>('/mail/domains', { method: 'POST', body: JSON.stringify({ name }) }),
  disableMailDomain: (name: string) => request<unknown>('/mail/domains/disable', { method: 'POST', body: JSON.stringify({ name }) }),
  refreshMailDomains: () => request<unknown>('/mail/domains/refresh', { method: 'POST' }),
  mailTest: (email: string, wait = 0) => request<{ health: Record<string, unknown>; latest: Record<string, unknown> | null }>('/mail/test', { method: 'POST', body: JSON.stringify({ email, wait }) }),
  mailInbox: (email: string, limit = 20) => request<Record<string, unknown>[]>(`/mail/inbox?email=${encodeURIComponent(email)}&limit=${limit}`),
  cards: () => request<{ cards: Record<string, unknown>[]; fallback: string }>('/cards'),
  addCard: (body: Record<string, unknown>) => request<unknown>('/cards', { method: 'POST', body: JSON.stringify(body) }),
  memberProxies: () => request<Record<string, unknown>>('/member-proxies'),
  memberProxyAction: (body: Record<string, unknown>) => request<unknown>('/member-proxies', { method: 'POST', body: JSON.stringify(body) }),
}

export function parseEmailList(text: string): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  for (const raw of text.split(/[\s,;]+/)) {
    const email = raw.trim().toLowerCase()
    if (!email.includes('@') || seen.has(email)) continue
    seen.add(email)
    out.push(email)
  }
  return out
}
