import { apiRequest } from './api'
import type { Account, AddOptions, CheckedEmail, CheckedProxy, ProxyCheck, Submission } from './account-library'

const PREFIX = '/api/v1/account-library'

type ServerCheck = { ok: boolean; ip: string | null; country: string | null; latency_ms: number | null; error: string | null }

type ServerAccount = {
  id: string
  seq: number
  group: string
  email: string
  proxy: string
  proxy_order: number
  check: ServerCheck
  options: AddOptions
  preset_id: string | null
  cores: number | null
  memory_gb: number | null
  browser_major: number | null
  added_at: string
  busy: boolean
}

type ServerSubmission = Omit<Submission, 'freshAfter' | 'proxies' | 'emails'> & {
  fresh_after: number | null
  proxies: (Omit<CheckedProxy, 'check'> & { check: ServerCheck | null })[]
  emails: CheckedEmail[]
}

function toCheck(check: ServerCheck): ProxyCheck {
  return { ok: check.ok, ip: check.ip, country: check.country, latencyMs: check.latency_ms, error: check.error }
}

function toAccount(account: ServerAccount): Account {
  return {
    id: account.id,
    group: account.group,
    email: account.email,
    proxy: account.proxy,
    proxyOrder: account.proxy_order,
    seq: account.seq,
    check: toCheck(account.check),
    options: account.options,
    presetId: account.preset_id,
    device: { cores: account.cores, memoryGb: account.memory_gb, browserMajor: account.browser_major },
    addedAt: account.added_at,
    busy: account.busy,
  }
}

function toSubmission(submission: ServerSubmission): Submission {
  return {
    id: submission.id,
    group: submission.group,
    stage: submission.stage,
    rounds: submission.rounds,
    freshAfter: submission.fresh_after,
    proxies: submission.proxies.map(proxy => ({ ...proxy, check: proxy.check && toCheck(proxy.check) })),
    emails: submission.emails,
  }
}

/** What deleting came to: an account whose browser is open stays. */
export type Deleted = { deleted: string[]; skipped: { id: string; reason: 'not_found' | 'busy' }[] }

export const accountLibraryAPI = {
  /** Every account, in the order added. Never a proxy's user name or password. */
  list: async (): Promise<Account[]> => (await apiRequest<{ accounts: ServerAccount[] }>(PREFIX)).accounts.map(toAccount),
  /** Starts checking the proxies of a submission; answers at once, still checking. */
  check: async (group: string, emails: string, proxies: string, options: AddOptions): Promise<Submission> =>
    toSubmission(await apiRequest<ServerSubmission>(`${PREFIX}/checks`, { method: 'POST', body: JSON.stringify({ group, emails, proxies, options }) })),
  /** How a submission stands now. */
  get: async (id: string): Promise<Submission> => toSubmission(await apiRequest<ServerSubmission>(`${PREFIX}/checks/${encodeURIComponent(id)}`)),
  /** Starts adding the accounts of a checked submission; answers at once, still adding. */
  add: async (id: string): Promise<Submission> =>
    toSubmission(await apiRequest<ServerSubmission>(`${PREFIX}/checks/${encodeURIComponent(id)}/add`, { method: 'POST' })),
  /** Forgets a submission whose form was left, and stops its checks. */
  discard: (id: string) => apiRequest<void>(`${PREFIX}/checks/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  /** Deletes accounts and their browser data. */
  remove: (ids: string[]) => apiRequest<Deleted>(`${PREFIX}/delete`, { method: 'POST', body: JSON.stringify({ ids }) }),
}
