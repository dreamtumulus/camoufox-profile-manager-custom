'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { Workflow } from 'lucide-react'

import { EmptyState } from '@/components/empty-state'
import { useI18n } from '@/components/i18n-provider'
import { ConnectionRow } from '@/components/rpa-onboarding/connection-row'
import { RecordsDrawer } from '@/components/rpa-onboarding/records-drawer'
import { ScopeTable } from '@/components/rpa-onboarding/scope-table'
import { SystemPanels } from '@/components/rpa-onboarding/system-panels'
import { useToast } from '@/components/toast'
import { chosenSystems, defaultOpen, type ParamValues } from '@/lib/rpa-onboarding'
import { connectionErrorSaid, rpaOnboardingAPI, type RpaConnection, type RpaSystem } from '@/lib/rpa-onboarding-api'
import { SAMPLE_GROUPS, SAMPLE_RECORDS, SAMPLE_ROWS } from '@/lib/rpa-onboarding-sample'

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
 * The first two blocks are real. The address and key are kept by the server,
 * which asks the platform whether it accepts the key before saving. The
 * systems are the platform's own, read when the page is opened and again on
 * Refresh, never in between; which are ticked and what is filled in for each
 * is kept by the server. The third block is not connected yet: its profiles
 * and the records are sample data, and onboarding a row says so.
 */
export default function RpaOnboardingPage() {
  const { t } = useI18n()
  const toast = useToast()
  const [connection, setConnection] = useState<RpaConnection | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [refreshing, setRefreshing] = useState(false)
  // Null until they have been read once; `problem` says why there are none to show.
  const [systems, setSystems] = useState<RpaSystem[] | null>(null)
  const [problem, setProblem] = useState<string | null>(null)
  const [picked, setPicked] = useState<ReadonlySet<string>>(new Set())
  const [open, setOpen] = useState<string | null>(null)
  const [values, setValues] = useState<ParamValues>({})
  const [group, setGroup] = useState<string | null>(SAMPLE_GROUPS[0]?.id ?? null)
  const [records, setRecords] = useState(false)
  // What is filled in, as of now: a field's blur saves what was typed up to that moment.
  const valuesRef = useRef(values)
  useEffect(() => { valuesRef.current = values }, [values])

  /** Read the platform's systems, with what is ticked and filled in for each. */
  const readSystems = useCallback(async () => {
    try {
      const answer = await rpaOnboardingAPI.systems()
      // A key the platform refused while they were read is noted on the connection.
      setConnection(answer.connection)
      setSystems(answer.systems)
      setProblem(answer.problem)
      setPicked(new Set(answer.systems.filter(system => system.picked).map(system => system.code)))
      setValues(Object.fromEntries(answer.systems.map(system => [system.code, system.values])))
      // Keep the open panel when its system is still there; else open the first the platform has open.
      setOpen(current => (current && answer.systems.some(system => system.code === current) ? current : defaultOpen(answer.systems)))
    } catch {
      // This app's own server did not answer; the platform was not the one to fail.
      setSystems([])
      setProblem('unread')
    }
  }, [])

  const load = useCallback(async () => {
    try {
      setError(null)
      const saved = await rpaOnboardingAPI.connection()
      setConnection(saved)
      if (saved.saved) await readSystems()
    } catch (err) {
      setError(String(err instanceof Error ? err.message : err))
    }
  }, [readSystems])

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

  /** Ask the platform again: whether it still accepts the key, and what systems it has now. */
  async function refresh() {
    setRefreshing(true)
    try {
      // A key the platform no longer accepts comes back as `refused`, not as an error.
      const checked = await rpaOnboardingAPI.refreshConnection()
      setConnection(checked)
      if (checked.refused) {
        setSystems([])
        setProblem('rpa_key_refused')
      } else {
        await readSystems()
      }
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
    } catch (err) {
      const told = connectionErrorSaid(err)
      if (!told.known) return told.text
      // Only what the platform accepts is saved: say what became of what was there.
      const kept = PLATFORM_SAID.has((err as { code?: string }).code ?? '')
        ? ` ${had ? t('The saved connection was not changed.') : t('Nothing was saved.')}`
        : ''
      return t(told.text) + kept
    }
    // Another address is another platform, with systems of its own.
    setSystems(null)
    await readSystems()
    return null
  }

  async function pick(system: string, on: boolean) {
    const before = picked
    const next = new Set(picked)
    if (on) next.add(system)
    else next.delete(system)
    setPicked(next)
    try {
      await rpaOnboardingAPI.setPicked(system, on)
    } catch (err) {
      setPicked(before)
      toast('error', t('The choice was not saved'), String(err instanceof Error ? err.message : err))
    }
  }

  async function saveParams(system: string) {
    try {
      await rpaOnboardingAPI.saveParams(system, valuesRef.current[system] ?? {})
    } catch (err) {
      toast('error', t('The parameters were not saved'), String(err instanceof Error ? err.message : err))
    }
  }

  const rows = SAMPLE_ROWS.filter(row => row.group === group)
  const listed = systems ?? []
  const chosen = chosenSystems(connection, listed, picked)

  return (
    <div className="flex max-w-[1120px] flex-col gap-5 p-5">
      <h1 className="sr-only">{t('RPA onboarding')}</h1>
      <p className="rounded-md border border-dashed border-warn/40 bg-warn/10 px-3 py-2 text-[12px] text-warn" role="note" data-testid="rpa-sample-note">
        {t('The connection and the systems are the RPA platform’s own. The profiles and records below are still sample data, and nothing here onboards an account yet.')}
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
          problem={problem}
          picked={picked}
          open={open}
          values={values}
          rows={rows}
          onPick={pick}
          // Opening one closes the other; pressing the open one closes it.
          onToggle={system => setOpen(open === system ? null : system)}
          onParam={(system, key, value) => {
            const next = { ...values, [system]: { ...values[system], [key]: value } }
            valuesRef.current = next
            setValues(next)
          }}
          onParamSave={saveParams}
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
          unread={problem !== null || systems === null}
          onGroup={setGroup}
          onOnboard={() => toast('info', t('Not connected yet'), t('Onboarding is not connected yet: this does nothing for now.'))}
        />
      </section>

      <RecordsDrawer open={records} records={SAMPLE_RECORDS} systems={listed} onClose={() => setRecords(false)} />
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
