/**
 * RPA onboarding: what the page shows, and the rules of the page that need no server.
 *
 * Every text here is an English source string for the catalogs; the screen
 * passes it through t() with the values given beside it.
 */

/** A parameter a system needs filled in before an account can be onboarded to it. */
export interface SystemOption {
  value: string
  label: string
  /** For a group: the node it belongs to. */
  node?: string | null
  /** For an organization: the node/group preselected for it. */
  default_node?: string | null
  default_group?: string | null
}

export interface SystemParam {
  key: string
  /** The platform's own title for it, or the key: shown as given, not translated. */
  label: string
  type: 'text' | 'number' | 'select'
  required: boolean
  /** For a select: live choices from the platform. */
  options: SystemOption[] | null
  /** The platform's own description of it. */
  hint: string | null
  /** The platform's own text for an empty choice, when it gives one. */
  placeholder?: string | null
}

/** What the rules below need to know of a system of the RPA platform that accounts can be onboarded to. */
export interface RpaSystem {
  code: string
  name: string
  /** Whether the platform has it open. Only the platform opens or closes one. */
  open: boolean
  params: SystemParam[]
  /** False when the system asks for a parameter the page cannot show yet. */
  params_supported: boolean
}

/** One thing a platform's flow does with every account, whatever is filled in. `value` is translated unless `literal`. */
export interface FixedSetting {
  label: string
  value: string
  literal?: boolean
}

/**
 * What the platform's own flow fixes for a system: shown, never changed here.
 *
 * The platform has no route that tells these; they are in its flow's code. So
 * they are written here by hand, by system code, and have to follow the
 * platform when its flow changes. A system not named here shows none.
 */
export const FIXED_SETTINGS: Record<string, FixedSetting[]> = {
  // ClaudeGateway, as rpa-platform's app/systems/iwz/flows does it.
  iwz: [
    { label: 'Authentication', value: 'OAuth + Anthropic', literal: true },
    { label: 'Outbound proxy', value: 'Automatic' },
    { label: 'Template', value: 'General slow template' },
    { label: 'Group', value: 'default', literal: true },
    { label: 'Account name', value: 'Left empty; ClaudeGateway detects it' },
  ],
}

/** What the rules below need to know of the connection: whether one is saved, and whether its key is refused. */
export type RpaConnection = Pick<import('./rpa-onboarding-api').RpaConnection, 'saved' | 'refused'>

/** A group of the account library, told by its name: `id` and `name` are the same. */
export interface ScopeGroup {
  id: string
  name: string
  /** How many accounts the group has. */
  size: number
}

/** An account of the account library, as a row to onboard. */
export interface ScopeRow {
  /** The id of the account's row in the account library, named as the server names it. */
  profile_id: string
  email: string
  /** Where the account's proxy came out when last checked. */
  exit_ip: string | null
  /** Whether that check passed. An account whose proxy failed can be onboarded all the same. */
  proxy_ok: boolean
  /** The systems this account is on already. */
  onboarded: string[]
  /** The newest record for each system, when there is one. */
  last_results?: Record<string, RecordResult>
  /** Why that record says what it says, when it kept a reason. */
  last_reasons?: Record<string, string>
}

export type RecordResult = 'done' | 'failed' | 'unknown'

/** One onboarding of one account to one system, and what came of it. */
export interface OnboardingRecord {
  /** Runs in the order the onboardings happened. */
  id: number
  at: string
  profile_id: string
  /** Empty for an account of the account library; for a record from before it, what the profile was called then. */
  profile_name: string
  email: string
  system: string
  system_name: string
  /** The platform's number for the order; null when it failed before one was given. */
  order_no: string | null
  result: RecordResult
  /** The platform's own words when it failed or gave no clear result; null when the account was created. */
  reason: string | null
}

/** What is filled in for each system: { system: { parameter: value } }. */
export type ParamValues = Record<string, Record<string, string>>

/** How many records the drawer shows when opened, and how many each press of its button adds. */
export const RECORDS_PAGE = 100
const LOCAL_HOSTS = new Set(['127.0.0.1', 'localhost', '[::1]'])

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

/**
 * What is wrong with a typed key, or null. Judged before anything is sent.
 *
 * Only what no key can be is refused here. The platform's own keys start with
 * rpa_, but its initial key is whatever its administrator set, so the form is
 * the platform's to judge.
 */
export function keyProblem(value: string): 'empty' | 'malformed' | null {
  const key = value.trim()
  if (!key) return 'empty'
  return /\s/.test(key) ? 'malformed' : null
}

export const ADDRESS_PROBLEMS: Record<'format' | 'https', string> = {
  format: 'The address should look like http://127.0.0.1:18000.',
  https: 'An RPA platform that is not on this computer must use HTTPS.',
}

/** Whether the systems can be read at all: an address and a key the platform accepts. */
export function usable(connection: RpaConnection): boolean {
  return connection.saved && !connection.refused
}

/**
 * Whether a system can be ticked: only one the platform has open, only while
 * its state can be read, and only when every parameter it asks for can be
 * shown, so that no account is sent there with one missing unseen.
 */
export function canPick(connection: RpaConnection, system: RpaSystem): boolean {
  return usable(connection) && system.open && system.params_supported
}

/**
 * The systems to onboard to now: ticked, and open on the platform.
 *
 * A tick is kept while the platform has the system closed, so it comes back
 * when the platform opens it again; it just does not count meanwhile.
 */
export function chosenSystems<S extends RpaSystem>(connection: RpaConnection, systems: S[], picked: ReadonlySet<string>): S[] {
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
export function defaultOpen(systems: Pick<RpaSystem, 'code' | 'open'>[]): string | null {
  return (systems.find(system => system.open) ?? systems[0])?.code ?? null
}

/** Why a row's Onboard button is what it is, said on hover: nothing is written under the button. */
export type RowAction<S extends RpaSystem = RpaSystem> =
  | { enabled: true; systems: S[]; retry: boolean }
  | { enabled: false; reason: 'not_connected' | 'key_refused' | 'systems_unread' | 'none_chosen' | 'onboarded' }
  | { enabled: false; reason: 'params_missing'; system: S }

/**
 * What pressing Onboard on a row would do: onboard its account to every
 * chosen system it is not on yet. Refused while a system it would go to still
 * lacks a required parameter; a row that does not go to that system is not held up by it.
 * `unread` is for a platform whose systems could not be read just now.
 */
export function rowAction<S extends RpaSystem>(row: ScopeRow, connection: RpaConnection, chosen: S[], values: ParamValues, unread = false): RowAction<S> {
  if (!connection.saved) return { enabled: false, reason: 'not_connected' }
  if (connection.refused) return { enabled: false, reason: 'key_refused' }
  if (unread) return { enabled: false, reason: 'systems_unread' }
  if (!chosen.length) return { enabled: false, reason: 'none_chosen' }
  const todo = chosen.filter(system => !row.onboarded.includes(system.code))
  if (!todo.length) return { enabled: false, reason: 'onboarded' }
  const lacking = todo.find(system => missingParams(system, values) > 0)
  if (lacking) return { enabled: false, reason: 'params_missing', system: lacking }
  const retry = todo.some(system => {
    const last = row.last_results?.[system.code]
    return last === 'failed' || last === 'unknown'
  })
  return { enabled: true, systems: todo, retry }
}

export const ROW_REASONS: Record<'not_connected' | 'key_refused' | 'systems_unread' | 'none_chosen' | 'onboarded', string> = {
  not_connected: 'Shown once the RPA platform is connected',
  key_refused: 'Key invalid, systems unknown',
  systems_unread: 'The systems could not be read',
  none_chosen: 'No system chosen yet',
  onboarded: 'Already onboarded',
}

/** What the systems column of a row says when there is no chosen system to list. */
export function nothingChosen(connection: RpaConnection, unread = false): string {
  if (!connection.saved) return ROW_REASONS.not_connected
  if (connection.refused) return ROW_REASONS.key_refused
  return unread ? ROW_REASONS.systems_unread : ROW_REASONS.none_chosen
}

export const RESULTS: Record<RecordResult, { text: string; tone: 'ok' | 'danger' | 'warn' }> = {
  done: { text: 'Onboarded', tone: 'ok' },
  failed: { text: 'Creation failed', tone: 'danger' },
  unknown: { text: 'Result unknown, to be verified', tone: 'warn' },
}

/** How many records the drawer's button would add: a page, or what is left of one. */
export function nextRecords(left: number): number {
  return Math.min(RECORDS_PAGE, Math.max(0, left))
}

/** How far one row has come with one system since Onboard was pressed on it. */
export interface SystemProgress {
  state: 'waiting' | 'waiting_page' | 'waiting_login' | 'applying' | 'fetching' | 'queued' | 'opened' | 'awaiting_copy' | 'submitting' | 'onboarded' | 'unknown' | 'failed'
  /** Why it failed, by the server's code. */
  reason: string | null
  /** The platform's own words: its code and message when it refused, or why the system did not create the account. */
  message: string | null
  order_no: string | null
}

/** { profile id: { system code: how far it has come } }, for the rows whose browser is watched. */
export type RowsProgress = Record<string, Record<string, SystemProgress>>

/** What the row says of a system while it is on its way: the words, and their tone. */
export const PROGRESS: Record<Exclude<SystemProgress['state'], 'failed'>, { text: string; tone: 'dim' | 'ok' | 'warn' }> = {
  waiting: { text: 'Waiting for sign-in…', tone: 'dim' },
  waiting_page: { text: 'Waiting for claude.ai/new to load…', tone: 'dim' },
  waiting_login: { text: 'Waiting for you to sign in (up to 10 minutes)…', tone: 'dim' },
  applying: { text: 'Getting the authorize link…', tone: 'dim' },
  fetching: { text: 'Getting the authorize link…', tone: 'dim' },
  queued: { text: 'Queued…', tone: 'dim' },
  opened: { text: 'Authorize link opened', tone: 'ok' },
  awaiting_copy: { text: 'Waiting for Copy code…', tone: 'dim' },
  submitting: { text: 'Submitting the code…', tone: 'dim' },
  onboarded: { text: 'Already onboarded', tone: 'ok' },
  // The account may exist: it is to be looked for in the system itself.
  unknown: { text: 'Result unknown, to be verified', tone: 'warn' },
}

/** Why no authorize link was opened, by the server's code. */
export const PROGRESS_FAILURES: Record<string, string> = {
  rpa_key_refused: 'The RPA platform refused the key.',
  rpa_unavailable: 'The RPA platform could not be reached.',
  rpa_response_invalid: 'The RPA platform did not answer as expected.',
  rpa_connection_missing: 'No connection to the RPA platform is saved.',
  rpa_queue_timeout: 'Still queued after 10 minutes.',
  rpa_order_settled: 'The order already has its result.',
  rpa_link_invalid: 'The platform’s link is not one that can be opened.',
  rpa_browser_gone: 'The browser was closed.',
  rpa_code_not_found: 'The page shows no code for this link.',
  rpa_create_failed: 'The account was not created.',
  rpa_page_not_ready: 'The page did not load claude.ai/new.',
  rpa_login_timeout: 'Sign-in did not finish in 10 minutes.',
  rpa_tab_closed: 'The tab was closed.',
  rpa_wrong_account: 'The browser is signed in as another account.',
}

/**
 * What to say of a system that failed: the platform's own words when it was
 * the platform that refused, which are shown as given; else this app's words
 * for the code, to be translated.
 */
export function failureSaid(progress: Pick<SystemProgress, 'reason' | 'message'>): { text: string; own: boolean } {
  // Refused by the platform, or not created by the system: either way it said why itself.
  if ((progress.reason === 'rpa_platform_refused' || progress.reason === 'rpa_create_failed') && progress.message) return { text: progress.message, own: false }
  return { text: PROGRESS_FAILURES[progress.reason ?? ''] ?? 'The authorize link was not opened.', own: true }
}

/** The states nothing follows by itself: asked for again only when Onboard is pressed. */
const SETTLED: ReadonlySet<SystemProgress['state']> = new Set(['onboarded', 'unknown', 'failed'])

/** Whether anything is still on its way, so that it is worth asking again. */
export function progressMoving(rows: RowsProgress): boolean {
  // A link that is open is on its way too: its code is still to be handed over.
  return Object.values(rows).some(systems => Object.values(systems).some(item => !SETTLED.has(item.state)))
}

/** How often the page asks how far the watched rows have come, while any is on its way. */
export const PROGRESS_WATCH_MS = 2000

/** The built-in browser for casual use: closed, open, or on its way to either. */
export type FirefoxState = 'closed' | 'opening' | 'open' | 'closing'

/** What the Firefox button says in each state, and what a press would do, said on hover. */
export const FIREFOX_BUTTON: Record<FirefoxState, { label: string; title: string }> = {
  closed: { label: 'Firefox', title: 'Open the built-in Firefox browser' },
  opening: { label: 'Opening…', title: 'Opening the built-in Firefox browser' },
  open: { label: 'Close Firefox', title: 'The built-in Firefox browser is open; press to close it' },
  closing: { label: 'Closing…', title: 'Closing the built-in Firefox browser' },
}

/** On its way to open or closed: the button waits. */
export function firefoxBusy(state: FirefoxState): boolean {
  return state === 'opening' || state === 'closing'
}

/** Why the built-in browser was not opened or closed, by the server's code. */
export const FIREFOX_ERRORS: Record<string, string> = {
  rpa_firefox_not_installed: 'The built-in browser is not installed yet. Install it in Settings first.',
  rpa_firefox_failed: 'The built-in browser could not be started.',
  rpa_firefox_not_closed: 'The built-in browser could not be closed. Close its window by hand.',
}

/** How often the page asks whether the browser is still open, while it is: its window may be closed by hand. */
export const FIREFOX_WATCH_MS = 3000

/** Why the platform's systems are not listed, by the server's code, in words for the block itself. */
export const SYSTEMS_PROBLEMS: Record<string, string> = {
  rpa_key_refused: 'Key invalid, systems cannot be read.',
  rpa_unavailable: 'The RPA platform cannot be reached, so its systems cannot be read.',
  rpa_response_invalid: 'This address does not answer like an RPA platform, so its systems cannot be read.',
}

/** Every source string this module can hand to t(), for the catalogs to be checked against. */
export const RPA_TEXTS: string[] = [
  ...Object.values(ADDRESS_PROBLEMS),
  ...Object.values(SYSTEMS_PROBLEMS),
  ...Object.values(FIREFOX_BUTTON).flatMap(item => [item.label, item.title]),
  ...Object.values(FIREFOX_ERRORS),
  ...Object.values(PROGRESS).map(item => item.text),
  ...Object.values(PROGRESS_FAILURES),
  'The authorize link was not opened.',
  ...Object.values(FIXED_SETTINGS).flatMap(items => items.flatMap(item => [item.label, ...(item.literal ? [] : [item.value])])),
  ...Object.values(ROW_REASONS),
  ...Object.values(RESULTS).map(result => result.text),
]
