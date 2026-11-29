/**
 * RPA onboarding: what the page shows, and the rules of the page that need no server.
 *
 * Every text here is an English source string for the catalogs; the screen
 * passes it through t() with the values given beside it.
 */

/** A parameter a system needs filled in before an account can be onboarded to it. */
export interface SystemParam {
  key: string
  label: string
  type: 'text' | 'number' | 'select'
  required?: boolean
  /** For a select. */
  options?: string[]
  hint?: string
}

/** A system of the RPA platform that accounts can be onboarded to. */
export interface RpaSystem {
  code: string
  name: string
  /** Whether the platform has it open, and how many orders wait there. Only the platform opens or closes one. */
  open: boolean
  queued: number
  params: SystemParam[]
  /** What the platform's own flow fixes: shown, never changed here. `value` is translated unless `literal`. */
  fixed: { label: string; value: string; literal?: boolean }[]
}

/** The saved address and key as they may be shown: never the key itself. */
export interface RpaConnection {
  saved: boolean
  url: string
  /** The key's first twelve characters and its last four. */
  preview: string | null
  /** The platform refused the key when last asked. */
  refused: boolean
}

export interface ScopeGroup {
  id: string
  name: string
  /** Profiles of the group that have an email address. */
  size: number
}

export interface ScopeRow {
  profile_id: string
  group: string
  name: string
  email: string
  /** Where the profile's own proxy came out when last checked; null when it was never checked or the check failed. */
  exit_ip: string | null
  /** The systems this profile's account is on already. */
  onboarded: string[]
}

export type RecordResult = 'done' | 'failed' | 'unknown'

/** One onboarding of one profile's account to one system, and what came of it. */
export interface OnboardingRecord {
  at: string
  profile: string
  email: string
  system: string
  order: string
  result: RecordResult
}

/** What is filled in for each system: { system: { parameter: value } }. */
export type ParamValues = Record<string, Record<string, string>>

/** How many records the drawer shows when opened, and how many each press of its button adds. */
export const RECORDS_PAGE = 100
export const KEY_PREFIX = 'rpa_'
const LOCAL_HOSTS = new Set(['127.0.0.1', 'localhost', '[::1]'])

/** As a key is previewed: its first twelve characters and its last four. */
export function previewOf(key: string): string {
  return `${key.slice(0, 12)}…${key.slice(-4)}`
}

/** What is wrong with a typed platform address, or null. Only a platform on this computer may be reached without TLS. */
export function addressProblem(value: string): 'format' | 'https' | null {
  let url: URL
  try {
    url = new URL(value.trim())
  } catch {
    return 'format'
  }
  if (!['http:', 'https:'].includes(url.protocol) || !url.hostname || url.username || url.password) return 'format'
  if ((url.pathname !== '/' && url.pathname !== '') || url.search || url.hash) return 'format'
  if (url.protocol === 'http:' && !LOCAL_HOSTS.has(url.hostname)) return 'https'
  return null
}

/** What is wrong with a typed key, or null. Judged before anything is sent. */
export function keyProblem(value: string): 'empty' | 'malformed' | null {
  const key = value.trim()
  if (!key) return 'empty'
  return key.startsWith(KEY_PREFIX) && !/\s/.test(key) ? null : 'malformed'
}

export const ADDRESS_PROBLEMS: Record<'format' | 'https', string> = {
  format: 'The address should look like http://127.0.0.1:18000.',
  https: 'An RPA platform that is not on this computer must use HTTPS.',
}

/** Whether the systems can be read at all: an address and a key the platform accepts. */
export function usable(connection: RpaConnection): boolean {
  return connection.saved && !connection.refused
}

/** Whether a system can be ticked: only one the platform has open, and only while its state can be read. */
export function canPick(connection: RpaConnection, system: RpaSystem): boolean {
  return usable(connection) && system.open
}

/**
 * The systems to onboard to now: ticked, and open on the platform.
 *
 * A tick is kept while the platform has the system closed, so it comes back
 * when the platform opens it again; it just does not count meanwhile.
 */
export function chosenSystems(connection: RpaConnection, systems: RpaSystem[], picked: ReadonlySet<string>): RpaSystem[] {
  return systems.filter(system => picked.has(system.code) && canPick(connection, system))
}

/** How many of a system's required parameters are still empty. */
export function missingParams(system: RpaSystem, values: ParamValues): number {
  const filled = values[system.code] ?? {}
  return system.params.filter(param => param.required && !(filled[param.key] ?? '').trim()).length
}

/** A system's own counts over the rows of the scope: onboarding is told by system. */
export function countsOf(rows: ScopeRow[], system: string): { pending: number; done: number } {
  const done = rows.filter(row => row.onboarded.includes(system)).length
  return { pending: rows.length - done, done }
}

/**
 * The panel open when the page is opened: the first system the platform has
 * open, or the first one when none is. One panel is open at a time.
 */
export function defaultOpen(systems: RpaSystem[]): string | null {
  return (systems.find(system => system.open) ?? systems[0])?.code ?? null
}

/** Why a row's Onboard button is what it is, said on hover: nothing is written under the button. */
export type RowAction =
  | { enabled: true; systems: RpaSystem[] }
  | { enabled: false; reason: 'not_connected' | 'key_refused' | 'none_chosen' | 'onboarded' }
  | { enabled: false; reason: 'params_missing'; system: RpaSystem }

/**
 * What pressing Onboard on a row would do: onboard its account to every
 * chosen system it is not on yet. Refused while a system it would go to still
 * lacks a required parameter; a row that does not go to that system is not held up by it.
 */
export function rowAction(row: ScopeRow, connection: RpaConnection, chosen: RpaSystem[], values: ParamValues): RowAction {
  if (!connection.saved) return { enabled: false, reason: 'not_connected' }
  if (connection.refused) return { enabled: false, reason: 'key_refused' }
  if (!chosen.length) return { enabled: false, reason: 'none_chosen' }
  const todo = chosen.filter(system => !row.onboarded.includes(system.code))
  if (!todo.length) return { enabled: false, reason: 'onboarded' }
  const lacking = todo.find(system => missingParams(system, values) > 0)
  if (lacking) return { enabled: false, reason: 'params_missing', system: lacking }
  return { enabled: true, systems: todo }
}

export const ROW_REASONS: Record<'not_connected' | 'key_refused' | 'none_chosen' | 'onboarded', string> = {
  not_connected: 'Shown once the RPA platform is connected',
  key_refused: 'Key invalid, systems unknown',
  none_chosen: 'No system chosen yet',
  onboarded: 'Already onboarded',
}

/** What the systems column of a row says when there is no chosen system to list. */
export function nothingChosen(connection: RpaConnection): string {
  if (!connection.saved) return ROW_REASONS.not_connected
  return connection.refused ? ROW_REASONS.key_refused : ROW_REASONS.none_chosen
}

export const RESULTS: Record<RecordResult, { text: string; tone: 'ok' | 'danger' | 'warn' }> = {
  done: { text: 'Onboarded', tone: 'ok' },
  failed: { text: 'Creation failed', tone: 'danger' },
  unknown: { text: 'Result unknown, to be verified', tone: 'warn' },
}

/** The records the drawer shows, newest first as given, and how many more its button would add. */
export function recordsShown<T>(records: T[], shown: number): { rows: T[]; left: number; next: number } {
  const rows = records.slice(0, shown)
  const left = records.length - rows.length
  return { rows, left, next: Math.min(RECORDS_PAGE, left) }
}

/** Every source string this module can hand to t(), for the catalogs to be checked against. */
export const RPA_TEXTS: string[] = [
  ...Object.values(ADDRESS_PROBLEMS),
  ...Object.values(ROW_REASONS),
  ...Object.values(RESULTS).map(result => result.text),
]
