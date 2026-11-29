'use client'

import { useCallback, useEffect, useState } from 'react'
import { Workflow } from 'lucide-react'

import { EmptyState } from '@/components/empty-state'
import { useI18n } from '@/components/i18n-provider'
import { ConnectionRow } from '@/components/rpa-onboarding/connection-row'
import { RecordsDrawer } from '@/components/rpa-onboarding/records-drawer'
import { ScopeTable } from '@/components/rpa-onboarding/scope-table'
import { SystemPanels } from '@/components/rpa-onboarding/system-panels'
import { useToast } from '@/components/toast'
import { chosenSystems, defaultOpen, type ParamValues } from '@/lib/rpa-onboarding'
import { connectionErrorSaid, rpaOnboardingAPI, type RpaConnection } from '@/lib/rpa-onboarding-api'
import { SAMPLE_GROUPS, SAMPLE_PICKED, SAMPLE_RECORDS, SAMPLE_ROWS, SAMPLE_SYSTEMS } from '@/lib/rpa-onboarding-sample'

/** The server's codes for a failure in which the platform, not the form, had the last word. */
const PLATFORM_SAID = new Set(['rpa_key_refused', 'rpa_unavailable', 'rpa_response_invalid'])

/**
 * RPA onboarding.
 *
 * Three blocks, in this order: the RPA platform's address and key; the
 * systems accounts can be onboarded to, one panel each, ticked to choose
 * them; and the configuration scope with its profiles, whose heading carries
 * the button that opens the records in a drawer on the right.
 *
 * The first block is real: the address and key are kept by the server, which
 * asks the platform whether it accepts the key before saving and again on
 * Refresh. The rest is not connected yet. The systems, profiles and records
 * are sample data, what is ticked, opened, filled in or chosen lives only as
 * long as the page does, and onboarding a row says that it is not connected.
 */
export default function RpaOnboardingPage() {
  const { t } = useI18n()
  const toast = useToast()
  const [connection, setConnection] = useState<RpaConnection | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [refreshing, setRefreshing] = useState(false)
  const systems = SAMPLE_SYSTEMS
  const [picked, setPicked] = useState<ReadonlySet<string>>(() => new Set(SAMPLE_PICKED))
  const [open, setOpen] = useState<string | null>(() => defaultOpen(SAMPLE_SYSTEMS))
  const [values, setValues] = useState<ParamValues>({})
  const [group, setGroup] = useState<string | null>(SAMPLE_GROUPS[0]?.id ?? null)
  const [records, setRecords] = useState(false)

  const load = useCallback(async () => {
    try {
      setError(null)
      setConnection(await rpaOnboardingAPI.connection())
    } catch (err) {
      setError(String(err instanceof Error ? err.message : err))
    }
  }, [])

  useEffect(() => {
    // Clears the previous error synchronously before awaiting; see the note
    // on the profiles page.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    load()
  }, [load])

  if (error) {
    return (
      <EmptyState
        icon={<Workflow size={18} />}
        title={t('Cannot reach the API')}
        body={error}
        action={<button className="btn btn-default" onClick={load}>{t('Retry')}</button>}
      />
    )
  }
  if (!connection) return <p className="px-5 py-8 text-ink-faint">{t('Loading…')}</p>

  const said = (err: unknown) => {
    const told = connectionErrorSaid(err)
    return told.known ? t(told.text) : told.text
  }

  async function refresh() {
    setRefreshing(true)
    try {
      // A key the platform no longer accepts comes back as `refused`, not as an error.
      setConnection(await rpaOnboardingAPI.refreshConnection())
    } catch (err) {
      toast('error', t('The connection was not refreshed'), said(err))
    } finally {
      setRefreshing(false)
    }
  }

  async function save(url: string, key: string): Promise<string | null> {
    const had = connection?.saved ?? false
    try {
      setConnection((await rpaOnboardingAPI.saveConnection(url, key)).connection)
      return null
    } catch (err) {
      const told = connectionErrorSaid(err)
      if (!told.known) return told.text
      // Only what the platform accepts is saved: say what became of what was there.
      const kept = PLATFORM_SAID.has((err as { code?: string }).code ?? '')
        ? ` ${had ? t('The saved connection was not changed.') : t('Nothing was saved.')}`
        : ''
      return t(told.text) + kept
    }
  }

  const rows = SAMPLE_ROWS.filter(row => row.group === group)
  const chosen = chosenSystems(connection, systems, picked)

  return (
    <div className="flex max-w-[1120px] flex-col gap-5 p-5">
      <h1 className="sr-only">{t('RPA onboarding')}</h1>
      <p className="rounded-md border border-dashed border-warn/40 bg-warn/10 px-3 py-2 text-[12px] text-warn" role="note" data-testid="rpa-sample-note">
        {t('The connection to the RPA platform is real. The systems, profiles and records below are still sample data, and nothing here onboards an account yet.')}
      </p>

      <section aria-labelledby="rpa-block-connection">
        <BlockHead number={1} id="rpa-block-connection" title={t('RPA platform connection')} />
        <ConnectionRow connection={connection} refreshing={refreshing} onRefresh={refresh} onSave={save} />
      </section>

      <section aria-labelledby="rpa-block-systems">
        <BlockHead number={2} id="rpa-block-systems" title={t('Systems to onboard to')} />
        <SystemPanels
          connection={connection}
          systems={systems}
          picked={picked}
          open={open}
          values={values}
          rows={rows}
          onPick={(system, on) => {
            const next = new Set(picked)
            if (on) next.add(system)
            else next.delete(system)
            setPicked(next)
          }}
          // Opening one closes the other; pressing the open one closes it.
          onToggle={system => setOpen(open === system ? null : system)}
          onParam={(system, key, value) => setValues({ ...values, [system]: { ...values[system], [key]: value } })}
        />
      </section>

      <section aria-labelledby="rpa-block-scope">
        <BlockHead number={3} id="rpa-block-scope" title={t('Configuration scope')}>
          <button type="button" className="btn btn-default ml-auto whitespace-nowrap" aria-haspopup="dialog" onClick={() => setRecords(true)}>
            {t('View onboarding records')}
          </button>
        </BlockHead>
        <ScopeTable
          connection={connection}
          groups={SAMPLE_GROUPS}
          group={group}
          rows={rows}
          chosen={chosen}
          values={values}
          onGroup={setGroup}
          onOnboard={() => toast('info', t('Not connected yet'), t('Onboarding is not connected yet: this does nothing for now.'))}
        />
      </section>

      <RecordsDrawer open={records} records={SAMPLE_RECORDS} systems={systems} onClose={() => setRecords(false)} />
    </div>
  )
}

function BlockHead({ number, id, title, children }: { number: number; id: string; title: string; children?: React.ReactNode }) {
  return (
    <div className="mb-2.5 flex flex-wrap items-center gap-x-3 gap-y-1.5">
      <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-signal-shade text-[11px] text-signal" aria-hidden>{number}</span>
      <h2 id={id} className="text-[15px] font-semibold">{title}</h2>
      {children}
    </div>
  )
}
