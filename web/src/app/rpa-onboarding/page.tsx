'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { Workflow } from 'lucide-react'

import { EmptyState } from '@/components/empty-state'
import { useI18n } from '@/components/i18n-provider'
import { AutomationBlock } from '@/components/rpa-onboarding/automation-block'
import { ConnectionRow } from '@/components/rpa-onboarding/connection-row'
import { FirefoxButton } from '@/components/rpa-onboarding/firefox-button'
import { RecordsDrawer } from '@/components/rpa-onboarding/records-drawer'
import { ScopeTable } from '@/components/rpa-onboarding/scope-table'
import { SystemPanels } from '@/components/rpa-onboarding/system-panels'
import { useToast } from '@/components/toast'
import { chosenSystems, defaultOpen, FIREFOX_WATCH_MS, PROGRESS_WATCH_MS, progressMoving, type FirefoxState, type ParamValues, type RowsProgress } from '@/lib/rpa-onboarding'
import { connectionErrorSaid, firefoxErrorSaid, rpaAutoAPI, rpaAutomationAPI, rpaOnboardingAPI, type RpaAuto, type RpaAutomation, type RpaConnection, type RpaScope, type RpaSystem } from '@/lib/rpa-onboarding-api'

/** The server's codes for a failure in which the platform, not the form, had the last word. */
const PLATFORM_SAID = new Set(['rpa_key_refused', 'rpa_unavailable', 'rpa_response_invalid'])

/**
 * RPA onboarding.
 *
 * Four blocks, in this order: what the app does inside an account's browser
 * on its own (the master switch, the human level and the shared Authentik
 * password, which administrators and operators alike may change); the RPA
 * platform's address and key; the systems accounts can be onboarded to, one
 * panel each, ticked to choose them; and the configuration scope with its
 * accounts, whose heading carries the button that opens the records in a
 * drawer on the right.
 *
 * All four blocks are real. The address and key are kept by the server,
 * which asks the platform whether it accepts the key before saving. The
 * systems are the platform's own, read when the page is opened and again on
 * Refresh, never in between; which are ticked and what is filled in for each
 * is kept by the server. The scope is this installation's own: the groups
 * of the account library, the one chosen, which the server
 * keeps, and its accounts. The records are the server's too, read by the
 * drawer when it is opened.
 *
 * Onboarding is built a step at a time. Pressing Onboard on a row does its
 * first step: the account's own browser is opened, from what its row in the
 * account library holds, on claude.ai. The rest happens on the server by itself: when that
 * browser goes from the sign-in page to onboarding, an authorize link is had
 * from the platform for each system and opened in a new tab; when the person
 * has authorized there and presses the page's Copy code button, the code is
 * handed to the platform, the account is created and the tab is closed. Each
 * system's line in the row says how far that has come, and each result is a
 * record in the drawer.
 *
 * The heading of the automation block, the first on the page, carries the
 * Firefox button, which opens the built-in browser for casual use and closes it
 * again. It has nothing to do with automation or the platform: it works
 * whatever the switch and the connection are.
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
  const [scope, setScope] = useState<RpaScope | null>(null)
  // The group whose accounts are being read, while they are.
  const [choosing, setChoosing] = useState<string | null>(null)
  const [records, setRecords] = useState(false)
  const [firefox, setFirefox] = useState<FirefoxState>('closed')
  // The rows whose browser is being opened: each one's button waits meanwhile.
  const [opening, setOpening] = useState<ReadonlySet<string>>(new Set())
  // How far the rows whose browser is watched have come with each system.
  const [progress, setProgress] = useState<RowsProgress>({})
  // The whole-group queue: how far it has come.
  const [auto, setAuto] = useState<RpaAuto | null>(null)
  // The first block's three settings; the switch also decides whether the queue may start.
  const [automation, setAutomation] = useState<RpaAutomation | null>(null)
  const passwordRef = useRef<HTMLInputElement | null>(null)
  const [autoActing, setAutoActing] = useState(false)
  // True while this page is itself opening or closing the browser: what is read meanwhile is not shown.
  const firefoxActing = useRef(false)
  // Each reading of the scope is numbered, so a slower answer to an earlier one is dropped.
  const scopeAsked = useRef(0)
  // What is filled in, as of now: a field's blur saves what was typed up to that moment.
  const valuesRef = useRef(values)
  useEffect(() => { valuesRef.current = values }, [values])

  // The queue is read while the page is open: another tab may have started it.
  useEffect(() => {
    let cancelled = false
    const read = async () => {
      try {
        const answer = await rpaAutoAPI.read()
        if (!cancelled) setAuto(answer)
      } catch { /* the queue is left as it was */ }
    }
    void read()
    const timer = window.setInterval(read, 2000)
    return () => { cancelled = true; window.clearInterval(timer) }
  }, [])

  /** Read the platform's systems, with what is ticked and filled in for each. */
  const readSystems = useCallback(async () => {
    try {
      const answer = await rpaOnboardingAPI.systems()
      // A key the platform refused while they were read is noted on the connection.
      setConnection(answer.connection)
      setSystems(answer.systems)
      setProblem(answer.problem)
      setPicked(new Set(answer.systems.filter(system => system.picked).map(system => system.code)))
      const loaded = Object.fromEntries(answer.systems.map(system => [system.code, system.values]))
      valuesRef.current = loaded
      setValues(loaded)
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
      const asked = ++scopeAsked.current
      // The scope is this installation's own, and is there whether or not a platform is connected.
      const [saved, read, settings] = await Promise.all([rpaOnboardingAPI.connection(), rpaOnboardingAPI.scope(), rpaAutomationAPI.read()])
      setConnection(saved)
      setAutomation(settings)
      if (asked === scopeAsked.current) setScope(read)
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

  /** Ask whether the built-in browser is open. Best effort: what is shown stays when it cannot be asked. */
  const readFirefox = useCallback(async () => {
    try {
      const read = await rpaOnboardingAPI.firefox()
      if (!firefoxActing.current) setFirefox(read.state)
    } catch { /* The button keeps saying what it said. */ }
  }, [])

  /** Ask how far the watched rows have come. Best effort: what is shown stays when it cannot be asked. */
  const readProgress = useCallback(async () => {
    try {
      setProgress((await rpaOnboardingAPI.progress()).rows)
    } catch { /* The rows keep saying what they said. */ }
  }, [])

  /** Read the scope again: a queue, a retry or another tab may have changed a row. */
  const refreshScope = useCallback(async () => {
    try {
      const asked = ++scopeAsked.current
      const read = await rpaOnboardingAPI.scope()
      if (asked === scopeAsked.current) setScope(read)
    } catch { /* The rows keep saying what they said. */ }
  }, [])

  useEffect(() => {
    // Whoever worked a row — this page, the queue, another tab — its result is
    // in the scope. Reading it again is what makes the list move by itself.
    const timer = window.setInterval(() => {
      void refreshScope()
      void readProgress()
    }, 5000)
    return () => window.clearInterval(timer)
  }, [refreshScope, readProgress])

  useEffect(() => {
    // A browser opened earlier, or by someone else, may be on its way already.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    readProgress()
  }, [readProgress])

  // What changes with a result is read again when one comes: the row's systems and the counts.
  const settledNow = Object.values(progress).flatMap(systems => Object.values(systems)).filter(
    item => item.state === 'onboarded' || item.state === 'failed' || item.state === 'unknown'
  ).length
  const settledBefore = useRef(0)
  useEffect(() => {
    if (settledNow === settledBefore.current) return
    settledBefore.current = settledNow
    const asked = ++scopeAsked.current
    rpaOnboardingAPI.scope().then(read => { if (asked === scopeAsked.current) setScope(read) }).catch(() => {})
  }, [settledNow])

  // A browser closed when its flow is done takes the row out of progress: what
  // it came to is read from the scope again.
  const watchedRows = Object.keys(progress).length
  const watchedBefore = useRef(0)
  useEffect(() => {
    if (watchedRows < watchedBefore.current) {
      const asked = ++scopeAsked.current
      rpaOnboardingAPI.scope().then(read => { if (asked === scopeAsked.current) setScope(read) }).catch(() => {})
    }
    watchedBefore.current = watchedRows
  }, [watchedRows])

  const moving = progressMoving(progress)
  useEffect(() => {
    // Only while something is on its way: a row that has its link, or failed, is not asked about.
    if (!moving) return
    const timer = setInterval(readProgress, PROGRESS_WATCH_MS)
    return () => clearInterval(timer)
  }, [moving, readProgress])

  useEffect(() => {
    // Someone else on this installation may have it open already.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    readFirefox()
  }, [readFirefox])

  useEffect(() => {
    // While it is open its window may be closed by hand, and only asking tells. Closed, nothing is asked.
    if (firefox === 'closed') return
    const timer = setInterval(readFirefox, FIREFOX_WATCH_MS)
    return () => clearInterval(timer)
  }, [firefox, readFirefox])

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
  if (!connection || !scope || !automation) return <p className="px-5 py-8 text-ink-faint">{t('Loading…')}</p>

  const said = (err: unknown) => {
    const told = connectionErrorSaid(err)
    return told.known ? t(told.text) : told.text
  }

  /** Ask the platform again: whether it still accepts the key, and what systems it has now. */
  /** Open the built-in browser, or close it when it is open. */
  async function toggleFirefox() {
    if (firefoxActing.current) return
    const opening = firefox === 'closed'
    firefoxActing.current = true
    setFirefox(opening ? 'opening' : 'closing')
    try {
      setFirefox((await (opening ? rpaOnboardingAPI.openFirefox() : rpaOnboardingAPI.closeFirefox())).state)
    } catch (err) {
      const told = firefoxErrorSaid(err)
      toast('error', t(opening ? 'Firefox did not open' : 'Firefox was not closed'), told.known ? t(told.text) : told.text)
      // What it is now is the server's to say; failing that, what it was.
      setFirefox(opening ? 'closed' : 'open')
      rpaOnboardingAPI.firefox().then(read => setFirefox(read.state)).catch(() => {})
    } finally {
      firefoxActing.current = false
    }
  }

  /** Onboarding, step one, or a retry of the systems that failed. */
  async function onboard(profileId: string, retry = false) {
    if (opening.has(profileId)) return
    setOpening(current => new Set(current).add(profileId))
    try {
      if (retry) await rpaOnboardingAPI.retryRow(profileId)
      else await rpaOnboardingAPI.openRow(profileId)
      // The browser is watched from now on: show where the row stands at once.
      await readProgress()
    } catch (err) {
      // What stood in the way is the launch's own sentence, as on the profiles page.
      toast('error', t(retry ? 'Could not retry' : 'Could not launch browser'), err instanceof Error ? t(err.message) : String(err))
      // The missing password is asked for where it is typed.
      if ((err as { code?: string }).code === 'rpa_sso_password_missing') passwordRef.current?.focus()
    } finally {
      setOpening(current => {
        const next = new Set(current)
        next.delete(profileId)
        return next
      })
    }
  }

  async function refresh() {
    setRefreshing(true)
    readFirefox()
    readProgress()
    // Someone else may have changed the first block meanwhile. Best effort, like the rest.
    rpaAutomationAPI.read().then(setAutomation).catch(() => {})
    // The accounts are read again too, whatever the platform answers. Best effort: what is shown stays otherwise.
    const asked = ++scopeAsked.current
    rpaOnboardingAPI.scope().then(read => { if (asked === scopeAsked.current) setScope(read) }).catch(() => {})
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

  /** Choose the group that is the scope. The server keeps it and answers with its accounts. */
  async function choose(group: string) {
    const asked = ++scopeAsked.current
    setChoosing(group)
    try {
      const read = await rpaOnboardingAPI.chooseScope(group)
      if (asked === scopeAsked.current) setScope(read)
    } catch (err) {
      if (asked !== scopeAsked.current) return
      toast('error', t('The group was not chosen'), String(err instanceof Error ? err.message : err))
      // The list may be out of date, a group emptied meanwhile: show what there is now.
      try {
        const read = await rpaOnboardingAPI.scope()
        if (asked === scopeAsked.current) setScope(read)
      } catch { /* What was shown before stays. */ }
    } finally {
      if (asked === scopeAsked.current) setChoosing(null)
    }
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

  // While another group's accounts are being read, the ones on screen are not shown under its name.
  const rows = choosing === null ? scope.rows : []
  const listed = systems ?? []
  const chosen = chosenSystems(connection, listed, picked)
  const autoRunning = auto?.state === 'running' || auto?.state === 'paused'
  const currentAutoRow = auto?.rows.find(row => row.state === 'running') ?? null
  const doneAutoRows = auto?.rows.filter(row => row.state === 'done').length ?? 0
  const failedAutoRows = auto?.rows.filter(row => ['failed', 'timeout', 'interrupted', 'challenge'].includes(row.state)).length ?? 0
  const finishedAutoRows = auto?.rows.filter(row => row.state !== 'queued').length ?? 0
  const currentAutoIndex = currentAutoRow
    ? currentAutoRow.position + 1
    : Math.min(auto?.rows.length ?? 0, finishedAutoRows + 1)
  // The queue signs every row in with the shared password: without one it cannot begin.
  const needPassword = automation.enabled && !automation.password_saved
  const canStartAuto = automation.enabled && !needPassword && problem === null && systems !== null && rows.length > 0
  const needAutomation = !automation.enabled
    ? t('Turn automation on to use auto onboarding.')
    : needPassword
      ? t('Set the Authentik password first')
      : undefined


  /** Start, pause, resume or stop the whole-group queue; the server decides whether it may. */
  async function actOnQueue(action: 'start' | 'pause' | 'resume' | 'stop') {
    if (autoActing) return
    setAutoActing(true)
    try {
      const answer = action === 'start'
        ? await rpaAutoAPI.start()
        : action === 'pause'
          ? await rpaAutoAPI.pause()
          : action === 'resume'
            ? await rpaAutoAPI.resume()
            : await rpaAutoAPI.stop()
      setAuto(answer)
    } catch (err) {
      toast('error', t('Could not change the auto onboarding queue'), err instanceof Error ? t(err.message) : String(err))
      // The button is disabled while automation is off or the password is missing;
      // the server is asked for the truth.
      try {
        setAutomation(await rpaAutomationAPI.read())
      } catch { /* leave the switch as it was read */ }
      if ((err as { code?: string }).code === 'rpa_sso_password_missing') passwordRef.current?.focus()
    } finally {
      setAutoActing(false)
    }
  }

  return (
    <div className="flex max-w-[1120px] flex-col gap-5 p-5">
      <h1 className="sr-only">{t('RPA onboarding')}</h1>
      <section aria-labelledby="rpa-block-automation">
        <BlockHead number={1} id="rpa-block-automation" title={t('Automation')}>
          <FirefoxButton state={firefox} onPress={toggleFirefox} />
        </BlockHead>
        <AutomationBlock automation={automation} onChange={setAutomation} passwordRef={passwordRef} />
      </section>

      <section aria-labelledby="rpa-block-connection">
        <BlockHead number={2} id="rpa-block-connection" title={t('RPA platform connection')} />
        <ConnectionRow connection={connection} refreshing={refreshing} onRefresh={refresh} onSave={save} />
      </section>

      <section aria-labelledby="rpa-block-systems">
        <BlockHead number={3} id="rpa-block-systems" title={t('Systems to onboard to')} />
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
            // Use the ref: one change may set organization, node and group in
            // the same event; the state captured by this closure is stale.
            const current = valuesRef.current
            const next = { ...current, [system]: { ...current[system], [key]: value } }
            valuesRef.current = next
            setValues(next)
          }}
          onParamSave={saveParams}
        />
      </section>

      <section aria-labelledby="rpa-block-scope">
        <BlockHead number={4} id="rpa-block-scope" title={t('Configuration scope')}>
          <button type="button" className="btn btn-default ml-auto whitespace-nowrap" aria-haspopup="dialog" onClick={() => setRecords(true)}>
            {t('View onboarding records')}
          </button>
          {autoRunning ? (
            <>
              {auto?.state === 'paused' ? (
                <button type="button" className="btn btn-default whitespace-nowrap" disabled={autoActing || !automation.enabled || needPassword} title={needAutomation} onClick={() => actOnQueue('resume')} data-testid="rpa-auto-resume">
                  {t('Resume')}
                </button>
              ) : (
                <button type="button" className="btn btn-default whitespace-nowrap" disabled={autoActing} onClick={() => actOnQueue('pause')} data-testid="rpa-auto-pause">
                  {t('Pause')}
                </button>
              )}
              <button type="button" className="btn btn-default whitespace-nowrap" disabled={autoActing} onClick={() => actOnQueue('stop')} data-testid="rpa-auto-stop">
                {t('Stop')}
              </button>
            </>
          ) : (
            <button
              type="button"
              className="btn btn-default whitespace-nowrap"
              disabled={!canStartAuto || autoActing}
              title={needAutomation}
              onClick={() => actOnQueue('start')}
              data-testid="rpa-auto-start"
            >
              {t('Auto onboarding')}
            </button>
          )}
        </BlockHead>
        {auto && auto.state !== 'idle' && (
          <p className="mb-2 px-1 text-[12px] text-ink-dim" data-testid="rpa-auto-status">
            {t('Row {index} of {total}', { index: currentAutoIndex, total: auto.rows.length })}
            {currentAutoRow && ` · ${currentAutoRow.email} · ${t(currentAutoRow.state)}`}
            {auto.state === 'paused' && ` · ${t('Paused')}`}
            {auto.state === 'done' && ` · ${t('Auto onboarding finished: {done} done, {failed} failed.', { done: doneAutoRows, failed: failedAutoRows })}`}
          </p>
        )}
        <ScopeTable
          connection={connection}
          groups={scope.groups}
          group={choosing ?? scope.group}
          rows={rows}
          chosen={chosen}
          values={values}
          unread={problem !== null || systems === null}
          loading={choosing !== null}
          opening={opening}
          locked={autoRunning}
          progress={progress}
          onGroup={choose}
          onOnboard={(row, _systems, retry) => onboard(row.profile_id, retry)}
        />
      </section>

      <RecordsDrawer open={records} onClose={() => setRecords(false)} />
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
