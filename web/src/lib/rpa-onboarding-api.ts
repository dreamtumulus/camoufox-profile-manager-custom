import { ApiRequestError, apiRequest } from './api'
import { FIREFOX_ERRORS, RECORDS_PAGE, type FirefoxState, type OnboardingRecord, type RowsProgress, type ScopeGroup, type ScopeRow, type RpaSystem as SystemRules } from './rpa-onboarding'

const PREFIX = '/api/v1/rpa-onboarding'

/** The saved address and key as the server reports them. The key itself never reaches the browser. */
export interface RpaConnection {
  saved: boolean
  /** The platform's address; the usual one while nothing is saved. */
  url: string
  /** The key's first twelve characters and its last four; less of a short key. */
  preview: string | null
  /** What the platform calls the key, when it says. */
  key_name: string | null
  read_at: string | null
  /** The platform refused the key when last asked. */
  refused: boolean
  refused_at: string | null
  /** False when the installation has no encryption key and keeps the key as typed. */
  encrypted: boolean | null
}

/** A system of the RPA platform that accounts can be onboarded to, with what this installation keeps for it. */
export interface RpaSystem extends SystemRules {
  /** The version that has the two onboarding flows. */
  version: string
  /** Ticked on this installation, to be onboarded to. */
  picked: boolean
  /** What is filled in for it on this installation. */
  values: Record<string, string>
}

/** The platform's systems as it has them now. `problem` says why there are none to show. */
export interface RpaSystems {
  connection: RpaConnection
  systems: RpaSystem[]
  /** `rpa_key_refused`, `rpa_unavailable` or `rpa_response_invalid`; the list is then empty. */
  problem: string | null
}

/** The configuration scope: the groups of the account library, and the accounts of the one that is chosen. */
export interface RpaScope {
  groups: ScopeGroup[]
  /** The group whose accounts `rows` are; null when there is no group to choose. */
  group: string | null
  rows: ScopeRow[]
}

/** A page of the onboarding records, newest first. */
export interface RpaRecords {
  records: OnboardingRecord[]
  /** Every record the caller may see, whatever the page. */
  total: number
  /** How many are older than the last of `records`. */
  left: number
}

export const rpaOnboardingAPI = {
  connection: () => apiRequest<RpaConnection>(`${PREFIX}/connection`),
  /** The platform is asked first; the address and key are saved only if it accepts the key. */
  saveConnection: (url: string, key: string) =>
    apiRequest<{ connection: RpaConnection; replaced: boolean }>(`${PREFIX}/connection`, { method: 'PUT', body: JSON.stringify({ url, key }) }),
  /** Asks the platform whether it still accepts the saved key. A refusal is the answer, not an error. */
  refreshConnection: () => apiRequest<RpaConnection>(`${PREFIX}/connection/refresh`, { method: 'POST' }),
  /** Asks the platform anew each time. Needs a saved connection. */
  systems: () => apiRequest<RpaSystems>(`${PREFIX}/systems`),
  /** Kept on this installation; the platform is not asked. */
  setPicked: (code: string, picked: boolean) =>
    apiRequest<{ code: string; picked: boolean }>(`${PREFIX}/systems/${encodeURIComponent(code)}/picked`, { method: 'PUT', body: JSON.stringify({ picked }) }),
  /** Takes the place of what was saved for this system. */
  saveParams: (code: string, values: Record<string, string>) =>
    apiRequest<{ code: string; values: Record<string, string> }>(`${PREFIX}/systems/${encodeURIComponent(code)}/params`, { method: 'PUT', body: JSON.stringify({ values }) }),
  /** The account library's groups and accounts; the platform is not asked. */
  scope: () => apiRequest<RpaScope>(`${PREFIX}/scope`),
  /** One scope for every system, kept by the server. Answers with the chosen group's accounts. */
  chooseScope: (group: string) => apiRequest<RpaScope>(`${PREFIX}/scope`, { method: 'PUT', body: JSON.stringify({ group }) }),
  /** Whether the built-in browser for casual use is open. One for the whole installation. */
  firefox: () => apiRequest<{ state: FirefoxState }>(`${PREFIX}/firefox`),
  /** Answers once it is open; an error when it is not installed or does not start. */
  openFirefox: () => apiRequest<{ state: FirefoxState }>(`${PREFIX}/firefox/open`, { method: 'POST' }),
  /** Answers once it is closed and its data removed. */
  closeFirefox: () => apiRequest<{ state: FirefoxState }>(`${PREFIX}/firefox/close`, { method: 'POST' }),
  /**
   * Onboarding, step one: the row's own browser, started as Run starts it or
   * used as it is when it runs already, on claude.ai. Answers once it is open.
   * `systems` are the ones the browser is watched for from then on.
   */
  openRow: (profileId: string) =>
    apiRequest<{ profile_id: string; browser: 'launched' | 'already_running'; url: string; systems: string[] }>(
      `${PREFIX}/rows/${encodeURIComponent(profileId)}/open`, { method: 'POST' }),
  /**
   * After a failed result: open the row's own browser, have it load
   * claude.ai/new, then take a new order and link for the failed systems.
   * Answers once the page work has started; progress says how it goes.
   */
  retryRow: (profileId: string) =>
    apiRequest<{ profile_id: string; browser: 'launched' | 'already_running'; url: string; systems: string[] }>(
      `${PREFIX}/rows/${encodeURIComponent(profileId)}/retry`, { method: 'POST' }),
  /**
   * How far the rows being onboarded have come: step two, in which a row's
   * browser going from the sign-in page to onboarding has an authorize link
   * opened for each system.
   */
  progress: () => apiRequest<{ rows: RowsProgress }>(`${PREFIX}/progress`),
  /** The newest records, or those older than the record with the id `before`. */
  records: (before?: number) =>
    apiRequest<RpaRecords>(`${PREFIX}/records?limit=${RECORDS_PAGE}${before === undefined ? '' : `&before=${before}`}`),
}

/**
 * Why the connection could not be saved or refreshed, by the server's code.
 * Every text is an English source string for the catalogs.
 */
export const CONNECTION_ERRORS: Record<string, string> = {
  rpa_url_invalid: 'The address should look like http://127.0.0.1:18000.',
  rpa_https_required: 'An RPA platform that is not on this computer must use HTTPS.',
  rpa_key_missing: 'Enter the API key.',
  rpa_key_malformed: 'A key has no spaces or line breaks in it.',
  rpa_key_refused: 'The RPA platform refused this key: it is invalid or was disabled.',
  rpa_unavailable: 'The RPA platform could not be reached at this address.',
  rpa_response_invalid: 'This address did not answer like an RPA platform.',
  rpa_connection_missing: 'Save an address and a key first.',
}

/** What to say of a failed save or refresh: the catalog's words for a code it knows, the server's own otherwise. */
export function connectionErrorSaid(error: unknown): { text: string; known: boolean } {
  const code = error instanceof ApiRequestError ? error.code : undefined
  if (code && CONNECTION_ERRORS[code]) return { text: CONNECTION_ERRORS[code], known: true }
  return { text: String(error instanceof Error ? error.message : error), known: false }
}

/** What to say of the built-in browser not opening or closing: as `connectionErrorSaid` does for the connection. */
export function firefoxErrorSaid(error: unknown): { text: string; known: boolean } {
  const code = error instanceof ApiRequestError ? error.code : undefined
  if (code && FIREFOX_ERRORS[code]) return { text: FIREFOX_ERRORS[code], known: true }
  return { text: String(error instanceof Error ? error.message : error), known: false }
}

/** One row of the auto-onboarding queue, as the server reports it. */
export interface RpaAutoRow {
  position: number
  profile_id: string
  email: string
  /** queued / running / done / failed / timeout / interrupted / skipped. */
  state: string
  reason: string | null
}

/** The queue and how far it has come; `run` is null when none was ever started. */
export interface RpaAuto {
  /** idle / running / paused / done / cancelled. */
  state: string
  pause_reason: string | null
  run: {
    id: string
    state: string
    pause_reason: string | null
    scope_group_id: string
    created_at: string | null
    started_at: string | null
    finished_at: string | null
    last_error: string | null
  } | null
  rows: RpaAutoRow[]
}

/** The auto-onboarding queue: the whole configuration scope, one row at a time. */
export const HUMAN_LEVELS = ['off', 'basic', 'realistic'] as const
export type HumanLevel = typeof HUMAN_LEVELS[number]

/** What the app does inside an account's browser on its own, as the page's first block shows it. */
export interface RpaAutomation {
  /** The master switch. */
  enabled: boolean
  /** CPM_AUTOMATION_ENABLED decides the switch; it is shown without being offered. */
  locked: boolean
  human_level: HumanLevel
  /** Whether the shared Authentik password is saved. The password itself never reaches the browser. */
  password_saved: boolean
}

/** Each change answers with all three settings as they are afterwards. Open to operators, unlike Settings. */
export const rpaAutomationAPI = {
  read: () => apiRequest<RpaAutomation>(`${PREFIX}/automation`),
  /** 409 `rpa_automation_locked` while the environment decides the switch. */
  setEnabled: (enabled: boolean) => apiRequest<RpaAutomation>(`${PREFIX}/automation`, { method: 'PUT', body: JSON.stringify({ enabled }) }),
  setHumanLevel: (level: HumanLevel) => apiRequest<RpaAutomation>(`${PREFIX}/automation/human-level`, { method: 'PUT', body: JSON.stringify({ level }) }),
  setPassword: (password: string) => apiRequest<RpaAutomation>(`${PREFIX}/automation/authentik-password`, { method: 'PUT', body: JSON.stringify({ password }) }),
}

export const rpaAutoAPI = {
  read: () => apiRequest<RpaAuto>(`${PREFIX}/auto`),
  /** Needs automation on and a connection the platform answers; 409 otherwise. */
  start: () => apiRequest<RpaAuto>(`${PREFIX}/auto`, { method: 'POST' }),
  pause: () => apiRequest<RpaAuto>(`${PREFIX}/auto/pause`, { method: 'POST' }),
  resume: () => apiRequest<RpaAuto>(`${PREFIX}/auto/resume`, { method: 'POST' }),
  stop: () => apiRequest<RpaAuto>(`${PREFIX}/auto/stop`, { method: 'POST' }),
}
