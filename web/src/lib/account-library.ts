/**
 * The account library: its types, and what the page decides by itself — which
 * options a group brings, whether the proxies can be checked, and how the list
 * is folded and selected.
 *
 * Which emails are refused, which proxies a submission uses and who gets
 * which are the server's to say (core/account_library.py): the page shows the
 * submission as the server reports it.
 *
 * The design is docs/superpowers/specs/2026-12-02-account-library-design.md.
 */

/** How many emails, and how many proxies, one submission may hold. */
export const MAX_LINES = 100

export type OsName = 'windows' | 'macos' | 'linux'
export type FingerprintSource = 'fpgen' | 'preset'
export type WebRtc = 'replace' | 'none' | 'real' | 'forward'

/** What is chosen once for every account of one submission. */
export type AddOptions = {
  os: OsName
  source: FingerprintSource
  languages: string
  /** Empty: the timezone follows the proxy. */
  timezone: string
  webrtc: WebRtc
}

export const DEFAULT_OPTIONS: AddOptions = { os: 'windows', source: 'fpgen', languages: 'en-US, en', timezone: '', webrtc: 'replace' }

export const OS_NAMES: readonly OsName[] = ['windows', 'macos', 'linux']
export const SOURCES: readonly FingerprintSource[] = ['fpgen', 'preset']
export const WEBRTC_MODES: readonly WebRtc[] = ['replace', 'none', 'real', 'forward']
/** English source texts; the page translates them. */
export const SOURCE_LABELS: Record<FingerprintSource, string> = { fpgen: 'fpgen automatic generation', preset: 'Real device preset' }
export const WEBRTC_LABELS: Record<WebRtc, string> = { replace: 'Replace', none: 'Disable', real: 'Real', forward: 'Forward' }

/** What the last check of a proxy came to. A failed one keeps the address it had. */
export type ProxyCheck = {
  ok: boolean
  ip: string | null
  country: string | null
  latencyMs: number | null
  error: string | null
}

export type Account = {
  id: string
  group: string
  email: string
  /** scheme://host:port. The user name and the password never leave the server. */
  proxy: string
  /** Where the proxy stands among its group's proxies; a later batch comes after the earlier ones. */
  proxyOrder: number
  /** Rows are numbered as they are added: the highest of a group is the one added last. */
  seq: number
  check: ProxyCheck
  options: AddOptions
  /** The real device preset the fingerprint is pinned to; null with fpgen. */
  presetId: string | null
  /** What is known of the machine its fingerprint is; a generated one may not say its memory. */
  device: { cores: number | null; memoryGb: number | null; browserMajor: number | null }
  addedAt: string
  /** RPA onboarding has its browser open: it can be neither selected nor deleted. */
  busy: boolean
}

/** The lines of a pasted list that say something. */
export function nonEmptyLines(text: string): string[] {
  return text.split(/\r?\n/).map(line => line.trim()).filter(Boolean)
}

/** The groups there are, the one added to last first. */
export function groupNames(accounts: readonly Account[]): string[] {
  const latest = new Map<string, number>()
  for (const account of accounts) latest.set(account.group, Math.max(latest.get(account.group) ?? -1, account.seq))
  return [...latest.entries()].sort((a, b) => b[1] - a[1]).map(([group]) => group)
}

/**
 * The places of a group's proxies, in order. A group's proxies are the ones
 * its accounts use: one none of them uses any more is no longer the group's.
 */
export function groupProxyOrders(accounts: readonly Account[], group: string): number[] {
  const orders = new Set<number>()
  for (const account of accounts) {
    if (account.group === group) orders.add(account.proxyOrder)
  }
  return [...orders].sort((a, b) => a - b)
}

/** The account a group was given last: the rotation goes on after its proxy, and its options are offered again. */
export function lastAdded(accounts: readonly Account[], group: string): Account | undefined {
  let last: Account | undefined
  for (const account of accounts) {
    if (account.group === group && (!last || account.seq > last.seq)) last = account
  }
  return last
}

/**
 * The options after the group field changed. An existing group brings the
 * options it was last added with; leaving it for a new name goes back to the
 * defaults, unless the options were changed by hand since (`from` is then null).
 */
export function optionsForGroup(
  accounts: readonly Account[],
  group: string,
  current: AddOptions,
  from: string | null,
): { options: AddOptions; from: string | null } {
  const last = lastAdded(accounts, group)
  if (last) return { options: last.options, from: group }
  if (from !== null) return { options: DEFAULT_OPTIONS, from: null }
  return { options: current, from: null }
}

/** Why a pasted line is left out. `line` is the earlier line a repeat repeats. */
export type LineProblem = { kind: string; line: number | null }

export type CheckedProxy = {
  /** Its place in the preview: the line it was pasted on, or its place among the group's proxies. */
  n: number
  /** The proxy with its password masked. */
  display: string
  /** scheme://host:port, when the line could be read. */
  address: string | null
  /** `format` or `repeated`. */
  problem: LineProblem | null
  state: 'checking' | 'ok' | 'bad'
  /** Which of its rounds it is on. */
  round: number
  check: ProxyCheck | null
  /** How many emails get it. */
  given: number
}

export type CheckedEmail = {
  n: number
  email: string
  /** `invalid`, `in_group`, `repeated`, `no_proxy`, `fingerprint` or `failed`. */
  problem: LineProblem | null
  /** The proxy line it gets, once every proxy has its result. */
  proxy: number | null
  state: 'waiting' | 'adding' | 'added'
}

/** A submission as the server has it: its proxies being checked, then its accounts being added. */
export type Submission = {
  id: string
  group: string
  stage: 'checking' | 'checked' | 'adding' | 'done'
  /** How many rounds a failing proxy is checked in all. */
  rounds: number
  /** Rows numbered after this are the ones this submission added. */
  freshAfter: number | null
  proxies: CheckedProxy[]
  emails: CheckedEmail[]
}

/** Whether the proxies can be checked: a new group needs proxies, an existing one may leave them empty. */
export function canCheck(accounts: readonly Account[], group: string, emailsText: string, proxiesText: string): boolean {
  const emails = nonEmptyLines(emailsText).length
  const proxies = nonEmptyLines(proxiesText).length
  if (!group.trim() || !emails || emails > MAX_LINES || proxies > MAX_LINES) return false
  return proxies > 0 || groupProxyOrders(accounts, group.trim()).length > 0
}

export type Section = {
  group: string
  /** Newest first. */
  rows: Account[]
  /** How many of its accounts have a proxy that failed its last check. */
  failing: number
  /** The accounts that can be selected and deleted. */
  free: Account[]
  latest: string
}

/** The list as it is folded: one section a group, of all groups or of the one filtered to. */
export function sectionsOf(accounts: readonly Account[], filter: string): Section[] {
  return groupNames(accounts)
    .filter(group => !filter || group === filter)
    .map(group => {
      const rows = accounts.filter(account => account.group === group).sort((a, b) => b.seq - a.seq)
      return { group, rows, failing: rows.filter(account => !account.check.ok).length, free: rows.filter(account => !account.busy), latest: rows[0].addedAt }
    })
}

/** A checkbox that stands for several rows: none, some or all of those that can be selected. */
export function selectionOf(rows: readonly Account[], selected: ReadonlySet<string>): 'none' | 'some' | 'all' {
  const free = rows.filter(account => !account.busy)
  const picked = free.filter(account => selected.has(account.id)).length
  if (!picked) return 'none'
  return picked === free.length ? 'all' : 'some'
}

/** Tick or clear several rows at once; one that is in use is left as it is. */
export function selectRows(selected: ReadonlySet<string>, rows: readonly Account[], on: boolean): Set<string> {
  const next = new Set(selected)
  for (const account of rows) {
    if (account.busy) continue
    if (on) next.add(account.id)
    else next.delete(account.id)
  }
  return next
}
