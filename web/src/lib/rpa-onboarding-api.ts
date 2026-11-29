import { ApiRequestError, apiRequest } from './api'
import type { RpaSystem as SystemRules } from './rpa-onboarding'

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
