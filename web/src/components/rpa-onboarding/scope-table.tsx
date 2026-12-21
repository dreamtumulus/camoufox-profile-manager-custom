'use client'

import { SelectField } from '@/components/select-field'
import { useI18n } from '@/components/i18n-provider'
import {
  countsOf,
  failureSaid,
  nothingChosen,
  PROGRESS,
  rowAction,
  ROW_REASONS,
  type ParamValues,
  type RpaConnection,
  type RpaSystem,
  type RowsProgress,
  type ScopeGroup,
  type ScopeRow,
} from '@/lib/rpa-onboarding'

/**
 * The configuration scope, shared by every system, and the accounts in it.
 *
 * One group of the account library is chosen, among those the server offers;
 * its accounts are listed by their address,
 * with where each one's own proxy comes out, or that it failed its last check,
 * whether the account is on each
 * chosen system, and one Onboard button. Nothing is written under the button:
 * why it is disabled, or which systems it would onboard to, is its tooltip.
 * While a row's browser is being opened its button says so and waits. Once
 * it is open, each system's line says how far the row has come with it.
 */
export function ScopeTable({
  connection,
  groups,
  group,
  rows,
  chosen,
  values,
  unread,
  loading,
  opening,
  locked,
  progress,
  onGroup,
  onOnboard,
}: {
  connection: RpaConnection
  groups: ScopeGroup[]
  group: string | null
  rows: ScopeRow[]
  /** The systems to onboard to now: ticked, and open on the platform. */
  chosen: RpaSystem[]
  values: ParamValues
  /** The platform's systems could not be read just now. */
  unread: boolean
  /** The chosen group's accounts are being read; `rows` is empty meanwhile. */
  loading: boolean
  /** The rows whose browser is being opened just now. */
  opening: ReadonlySet<string>
  /** The auto-onboarding queue is running: every row's button waits, without saying it is opening. */
  locked?: boolean
  /** How far the rows whose browser is watched have come with each system. */
  progress: RowsProgress
  onGroup: (group: string) => void
  onOnboard: (row: ScopeRow, systems: RpaSystem[], retry: boolean) => void
}) {
  const { t } = useI18n()

  return (
    <div className="panel px-4 py-3" data-testid="rpa-scope">
      <SelectField
        hideLabel
        label={t('Group')}
        value={group}
        options={groups.map(item => ({
          value: item.id,
          label: t('{name} · {count} accounts', { name: item.name, count: item.size }),
        }))}
        emptyLabel={t('No accounts in the account library')}
        onChange={onGroup}
        testId="rpa-group"
      />

      <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-[12px] text-ink-dim" aria-live="polite" data-testid="rpa-counts">
        <span>{t('Accounts in scope')} <b className="font-medium tabular-nums text-ink">{rows.length}</b></span>
        {connection.saved && <span>{t('Systems to onboard to now')} <b className="font-medium tabular-nums text-ink">{chosen.length}</b></span>}
        {chosen.map(system => (
          <span key={system.code}>{t('{system} onboarded', { system: system.name })} <b className="font-medium tabular-nums text-ink">{countsOf(rows, system.code).done}</b></span>
        ))}
      </div>

      <div className="mt-1 overflow-x-auto">
        <table className="w-full min-w-80 table-fixed border-collapse text-[12px]" data-testid="rpa-rows">
          <thead>
            <tr className="border-b border-line text-left text-ink-dim">
              <th scope="col" className="w-8 py-2 pr-2 text-center font-normal sm:w-12 sm:pr-6">{t('No.')}</th>
              <th className="w-[34%] py-2 pr-2 font-normal sm:w-1/4">{t('Email')}</th>
              <th className="hidden w-[22%] px-2 py-2 font-normal sm:table-cell">{t('Own exit')}</th>
              <th className="px-2 py-2 font-normal">{t('Onboarding by system')}</th>
              {/* As wide as the buttons below and centred, so it sits right over them. */}
              <th className="w-[84px] py-2 pl-2 text-right font-normal"><span className="inline-block w-16 text-center">{t('Actions')}</span></th>
            </tr>
          </thead>
          <tbody>
            {loading && (
              <tr><td colSpan={5} className="px-2 py-5 text-center text-ink-dim">{t('Loading…')}</td></tr>
            )}
            {!loading && rows.length === 0 && (
              <tr><td colSpan={5} className="px-2 py-5 text-center text-ink-dim">{t('The account library has no accounts yet.')}</td></tr>
            )}
            {rows.map((row, index) => {
              const action = rowAction(row, connection, chosen, values, unread)
              const rowProgress = Object.values(progress[row.profile_id] ?? {})
              const retrying = action.enabled && action.retry && rowProgress.some(
                item => item.state !== 'onboarded' && item.state !== 'unknown' && item.state !== 'failed'
              )
              const busy = opening.has(row.profile_id) || retrying
              const retryNamed = action.enabled
                ? action.systems.filter(system => {
                    const last = row.last_results?.[system.code]
                    return last === 'failed' || last === 'unknown'
                  })
                : []
              const why = locked
                ? t('Auto onboarding is running')
                : busy
                ? t(retrying ? 'Retrying…' : 'Opening this account’s browser')
                : action.enabled
                ? action.retry
                  ? t('Will retry: {systems}', { systems: retryNamed.map(system => system.name).join(', ') })
                  : t('Will onboard to: {systems}', { systems: action.systems.map(system => system.name).join(', ') })
                : action.reason === 'params_missing'
                  ? t('Fill in the parameters of {system} first', { system: action.system.name })
                  : t(ROW_REASONS[action.reason])
              return (
                <tr key={row.profile_id} className="border-b border-line last:border-b-0" data-row={row.profile_id}>
                  <td className="py-2.5 pr-2 text-center align-top font-mono tabular-nums text-ink-dim sm:pr-6">{index + 1}</td>
                  <td className="py-2.5 pr-2 align-top font-mono [overflow-wrap:anywhere]" data-testid="rpa-email">{row.email}</td>
                  <td className="hidden px-2 py-2.5 align-top sm:table-cell" data-testid="rpa-exit">
                    {/* A proxy that failed its last check is said so, in place of where it came out. Onboard stays as it is. */}
                    {!row.proxy_ok
                      ? <span className="text-danger" data-down>{t('Proxy down')}</span>
                      : row.exit_ip ? <span className="font-mono">{row.exit_ip}</span> : <span className="text-ink-dim">{t('Not checked')}</span>}
                    <div className="mt-0.5 text-[11px] text-ink-dim">{t('proxy assigned by the platform')}</div>
                  </td>
                  <td className="px-2 py-2.5 align-top">
                    {chosen.length === 0 && <span className="text-ink-dim">{t(nothingChosen(connection, unread))}</span>}
                    {chosen.map(system => (
                      <div key={system.code} className="flex flex-wrap gap-x-2.5 [&+&]:mt-1" data-system={system.code}>
                        <span className="text-ink-dim sm:min-w-[96px]">{system.name}</span>
                        <SystemState
                          onboarded={row.onboarded.includes(system.code)}
                          progress={progress[row.profile_id]?.[system.code]}
                          last={row.last_results?.[system.code]}
                          lastReason={row.last_reasons?.[system.code]}
                        />
                      </div>
                    ))}
                  </td>
                  <td className="py-2.5 pl-2 text-right align-middle">
                    <button
                      type="button"
                      className="btn btn-default w-16 px-0"
                      title={why}
                      disabled={!action.enabled || busy || locked === true}
                      data-opening={busy || undefined}
                      onClick={() => action.enabled && !busy && locked !== true && onOnboard(row, action.systems, action.retry)}
                    >
                      {busy ? t(retrying ? 'Retrying…' : 'Opening…') : action.enabled && action.retry ? t('Retry') : t('Onboard')}
                    </button>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}

/** Where a row stands with one system: onboarded, on its way since Onboard was pressed, or neither. */
const LAST_REASONS: Record<string, string> = {
  rpa_no_seat: 'No seat',
  rpa_platform_refused: 'The platform refused',
  rpa_claude_code_unavailable: 'Claude Code unavailable',
  rpa_browser_closed: 'The browser was closed',
  rpa_browser_gone: 'The browser was closed',
  rpa_tab_closed: 'The tab was closed',
  rpa_login_timeout: 'Sign-in did not finish',
  rpa_sign_in_failed: 'Sign-in did not get through',
  rpa_page_not_ready: 'The page did not load',
  rpa_wrong_account: 'Signed in as another account',
  rpa_challenge: 'The challenge was not passed',
  rpa_row_timeout: 'Timed out',
  rpa_unavailable: 'The platform could not be reached',
  rpa_connection_missing: 'No connection is saved',
  rpa_key_refused: 'The platform refused the key',
}

function SystemState({
  onboarded,
  progress,
  last,
  lastReason,
}: {
  onboarded: boolean
  progress: RowsProgress[string][string] | undefined
  last?: 'done' | 'failed' | 'unknown'
  lastReason?: string
}) {
  const { t } = useI18n()
  if (onboarded) return <span className="text-ok">{t('Already onboarded')}</span>
  if (!progress) {
    // The browser is gone; what its last attempt came to is kept in the record.
    const said = lastReason ? t(LAST_REASONS[lastReason] ?? lastReason) : ''
    if (last === 'failed') {
      return (
        <span className="min-w-0 text-danger [overflow-wrap:anywhere]" data-last="failed" title={lastReason}>
          {said || t('Last attempt failed')}
        </span>
      )
    }
    if (last === 'unknown') {
      return (
        <span className="min-w-0 text-warn [overflow-wrap:anywhere]" data-last="unknown" title={lastReason}>
          {said || t('Last attempt unclear')}
        </span>
      )
    }
    return <span className="text-ink-dim">{t('Not onboarded yet')}</span>
  }
  if (progress.state === 'failed') {
    const said = failureSaid(progress)
    // The platform's own words are shown as it gave them.
    return <span className="min-w-0 text-danger [overflow-wrap:anywhere]" data-progress="failed">{said.own ? t(said.text) : said.text}</span>
  }
  const now = PROGRESS[progress.state]
  const tone = now.tone === 'ok' ? 'text-ok' : now.tone === 'warn' ? 'text-warn' : 'text-ink-dim'
  return <span className={tone} data-progress={progress.state}>{t(now.text)}</span>
}
