'use client'

import { useEffect, useId, useState } from 'react'

import { useI18n } from '@/components/i18n-provider'
import {
  DEFAULT_OPTIONS,
  MAX_LINES,
  OS_NAMES,
  SOURCES,
  SOURCE_LABELS,
  WEBRTC_LABELS,
  WEBRTC_MODES,
  canCheck,
  groupNames,
  groupProxyOrders,
  lastAdded,
  nonEmptyLines,
  optionsForGroup,
  type Account,
  type AddOptions,
  type CheckedEmail,
  type CheckedProxy,
  type Submission,
} from '@/lib/account-library'
import { accountLibraryAPI } from '@/lib/account-library-api'
import { ApiRequestError, OS_LABELS } from '@/lib/api'
import { translateProxyDiagnostic } from '@/lib/diagnostics'
import type { Translator } from '@/lib/i18n'

interface Props {
  accounts: Account[]
  /** The group the list was narrowed to when Add was pressed, if any. */
  initialGroup: string
  onCancel: () => void
  /** Back to the list on this group; rows numbered after `freshAfter` are the ones just added. */
  onDone: (group: string, freshAfter: number | null) => void
}

const PROXY_SAMPLE = 'socks5://user:pass@1.2.3.4:1080\nhttp://user:pass@5.6.7.8:8000'
const EMAIL_SAMPLE = 'alice@example.com\nbob@example.com'
/** How often the server is asked how a submission stands, while it is checking or adding. */
const POLL_MS = 700

/** Why a request was refused, in words for the form. */
function failure(error: unknown, t: Translator): string {
  const code = error instanceof ApiRequestError ? error.code : undefined
  if (code === 'account_options_invalid') return t('Check the languages and the timezone.')
  if (code === 'account_browser_missing') return t('The browser is not installed yet: Settings → Browser setup.')
  if (code === 'account_check_not_found') return t('This check was not kept. Check the proxies again.')
  return t('The request failed. Try again.')
}

/**
 * The one form that adds accounts: a group, the emails, the proxies, and the
 * options every account of the submission gets. Check proxies locks the form
 * and shows what will happen; Add does it.
 *
 * Both are the server's work (lib/account-library-api): the form sends what
 * was typed, then asks how the submission stands until it has come to rest,
 * and shows what the server reports — which lines are refused, each proxy's
 * result, and which email gets which proxy.
 */
export function AddForm({ accounts, initialGroup, onCancel, onDone }: Props) {
  const { t } = useI18n()
  const listId = useId()
  const [group, setGroup] = useState(initialGroup)
  const [emailsText, setEmailsText] = useState('')
  const [proxiesText, setProxiesText] = useState('')
  const [options, setOptions] = useState<AddOptions>(() => lastAdded(accounts, initialGroup)?.options ?? DEFAULT_OPTIONS)
  // The group the options were brought from, until one is changed by hand.
  const [optionsFrom, setOptionsFrom] = useState<string | null>(() => (lastAdded(accounts, initialGroup) ? initialGroup : null))
  const [submission, setSubmission] = useState<Submission | null>(null)
  // A request is on its way: nothing else is sent until it has answered.
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const moving = submission?.stage === 'checking' || submission?.stage === 'adding'
  useEffect(() => {
    if (!submission || !moving) return
    let stopped = false
    const timer = window.setTimeout(async () => {
      try {
        const next = await accountLibraryAPI.get(submission.id)
        if (!stopped) setSubmission(next)
      } catch (failed) {
        if (stopped) return
        if (failed instanceof ApiRequestError && failed.status === 404) {
          // The server no longer has it, as after a restart: back to what was typed.
          setSubmission(null)
          setError(failure(failed, t))
        } else {
          // Not heard this time: ask again.
          setSubmission(current => current && { ...current })
        }
      }
    }, POLL_MS)
    return () => {
      stopped = true
      window.clearTimeout(timer)
    }
  }, [submission, moving, t])

  const stage = !submission ? 'edit' : submission.stage === 'checking' || submission.stage === 'checked' ? 'check' : 'done'
  const name = group.trim()
  const own = groupProxyOrders(accounts, name).length
  const emailCount = nonEmptyLines(emailsText).length
  const proxyCount = nonEmptyLines(proxiesText).length
  const proxies = submission?.proxies ?? []
  const emails = submission?.emails ?? []
  const checking = submission?.stage === 'checking'
  const passed = proxies.filter(proxy => proxy.state === 'ok')
  const good = emails.filter(email => !email.problem).length
  const left = emails.length - good
  const ready = canCheck(accounts, group, emailsText, proxiesText)

  function changeGroup(value: string) {
    setGroup(value)
    const next = optionsForGroup(accounts, value.trim(), options, optionsFrom)
    setOptions(next.options)
    setOptionsFrom(next.from)
  }

  function changeOption<K extends keyof AddOptions>(key: K, value: AddOptions[K]) {
    setOptions(current => ({ ...current, [key]: value }))
    setOptionsFrom(null)
  }

  async function startCheck() {
    if (!ready || sending) return
    setSending(true)
    setError(null)
    try {
      setSubmission(await accountLibraryAPI.check(name, emailsText, proxiesText, options))
    } catch (failed) {
      setError(failure(failed, t))
    } finally {
      setSending(false)
    }
  }

  /** Leave a submission that has added nothing: the server stops its checks and forgets it. */
  function forget() {
    if (submission && (submission.stage === 'checking' || submission.stage === 'checked')) {
      void accountLibraryAPI.discard(submission.id).catch(() => undefined)
    }
  }

  function backToEdit() {
    forget()
    setSubmission(null)
    setError(null)
  }

  function cancel() {
    forget()
    onCancel()
  }

  async function add() {
    if (!submission || submission.stage !== 'checked' || !good || sending) return
    setSending(true)
    setError(null)
    try {
      setSubmission(await accountLibraryAPI.add(submission.id))
    } catch (failed) {
      if (failed instanceof ApiRequestError && failed.status === 404) setSubmission(null)
      setError(failure(failed, t))
    } finally {
      setSending(false)
    }
  }

  return (
    <>
      <header className="sticky top-0 z-20 flex h-[52px] items-center gap-2 border-b border-line bg-canvas/85 px-5 text-[14px] font-semibold backdrop-blur">
        <button type="button" className="font-medium text-ink-dim hover:text-ink" onClick={cancel} data-testid="accounts-back">{t('Account library')}</button>
        <span className="font-normal text-ink-faint" aria-hidden>/</span>
        <h1>{t('Add')}</h1>
      </header>

      <div className="px-5 pb-8 pt-4" data-testid="accounts-add-form" data-stage={stage}>
        <fieldset disabled={stage !== 'edit' || sending} className="m-0 flex min-w-0 flex-col gap-4 border-0 p-0 disabled:opacity-60" data-testid="accounts-inputs">
          <div>
            <label className="field-label" htmlFor="al-group">{t('Group')}</label>
            <input
              id="al-group"
              className="field"
              list={listId}
              autoComplete="off"
              spellCheck={false}
              autoFocus
              value={group}
              onChange={event => changeGroup(event.target.value)}
            />
            <datalist id={listId}>
              {groupNames(accounts).map(item => <option key={item} value={item} />)}
            </datalist>
          </div>

          <div>
            <div className="flex items-baseline justify-between">
              <label className="field-label" htmlFor="al-emails">{t('Email')}</label>
              <Counter count={emailCount} testId="accounts-email-count" />
            </div>
            <textarea
              id="al-emails"
              className="field min-h-[150px] resize-y font-mono text-[12px] leading-[1.7]"
              spellCheck={false}
              placeholder={EMAIL_SAMPLE}
              value={emailsText}
              onChange={event => setEmailsText(event.target.value)}
            />
          </div>

          <div>
            <div className="flex items-baseline justify-between">
              <label className="field-label" htmlFor="al-proxies">{t('Proxy')}</label>
              <Counter count={proxyCount} testId="accounts-proxy-count" />
            </div>
            <textarea
              id="al-proxies"
              className="field min-h-[150px] resize-y font-mono text-[12px] leading-[1.7]"
              spellCheck={false}
              // An existing group may leave this empty; a new one cannot.
              placeholder={own ? t('Leave empty to use the group’s {count} proxies', { count: own }) : PROXY_SAMPLE}
              value={proxiesText}
              onChange={event => setProxiesText(event.target.value)}
            />
          </div>

          <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
            <div>
              <label className="field-label" htmlFor="al-os">{t('OS')}</label>
              <select id="al-os" className="field" value={options.os} onChange={event => changeOption('os', event.target.value as AddOptions['os'])}>
                {OS_NAMES.map(os => <option key={os} value={os}>{OS_LABELS[os]}</option>)}
              </select>
            </div>
            <div>
              <label className="field-label" htmlFor="al-source">{t('Fingerprint source')}</label>
              <select id="al-source" className="field" value={options.source} onChange={event => changeOption('source', event.target.value as AddOptions['source'])}>
                {SOURCES.map(source => <option key={source} value={source}>{t(SOURCE_LABELS[source])}</option>)}
              </select>
            </div>
            <div>
              <label className="field-label" htmlFor="al-languages">{t('Accept languages')}</label>
              <input id="al-languages" className="field" spellCheck={false} value={options.languages} onChange={event => changeOption('languages', event.target.value)} />
            </div>
            <div>
              <label className="field-label" htmlFor="al-timezone">{t('Timezone')}</label>
              <input id="al-timezone" className="field" spellCheck={false} placeholder={t('Follows the proxy')} value={options.timezone} onChange={event => changeOption('timezone', event.target.value)} />
            </div>
            <div>
              <label className="field-label" htmlFor="al-webrtc">WebRTC</label>
              <select id="al-webrtc" className="field" value={options.webrtc} onChange={event => changeOption('webrtc', event.target.value as AddOptions['webrtc'])}>
                {WEBRTC_MODES.map(mode => <option key={mode} value={mode}>{t(WEBRTC_LABELS[mode])}</option>)}
              </select>
            </div>
          </div>
        </fieldset>

        {stage !== 'edit' && (
          <div className="mt-5" data-testid="accounts-preview">
            <div className="mb-2.5 flex flex-wrap gap-1.5" data-testid="accounts-summary">
              {checking ? (
                <Chip tone="pulse" label={t('Checking')} value={proxies.filter(proxy => proxy.state === 'checking').length} />
              ) : (
                <>
                  <Chip tone="ok" label={t('Proxies passed')} value={passed.length} of={proxies.length} />
                  <Chip tone={stage === 'done' ? 'ok' : 'idle'} label={stage === 'done' ? t('Added') : t('Will be added')} value={good} />
                  <Chip tone="bad" label={t('Not added')} value={left} />
                </>
              )}
            </div>

            <div className="panel overflow-hidden">
              <table className="w-full border-collapse text-[12px]" aria-label={t('Proxy check')} data-testid="accounts-preview-proxies">
                <thead>
                  <tr className="border-b border-line text-left text-[11px] uppercase tracking-[0.05em] text-ink-faint">
                    <th className="w-10 py-2 pl-3.5 font-medium">#</th>
                    <th className="py-2 pr-4 font-medium">{t('Proxy')}</th>
                    <th className="py-2 pr-4 font-medium">{t('Check')}</th>
                    <th className="w-16 py-2 pr-4 font-medium">{t('Emails given')}</th>
                  </tr>
                </thead>
                <tbody>
                  {proxies.map(proxy => (
                    <tr key={proxy.n} className="border-b border-line/60 last:border-b-0" data-proxy={proxy.n} data-state={proxy.state}>
                      <td className="py-2 pl-3.5 text-ink-faint">{proxy.n}</td>
                      <td className={`break-all py-2 pr-4 font-mono text-ink-faint ${proxy.state === 'bad' ? 'opacity-50' : ''}`}>{proxy.display}</td>
                      <td className="py-2 pr-4"><ProxyResult proxy={proxy} rounds={submission?.rounds ?? 0} /></td>
                      <td className="py-2 pr-4 tabular-nums text-ink-faint">{checking || proxy.state !== 'ok' ? '—' : proxy.given}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="panel mt-3 overflow-hidden">
              <table className="w-full border-collapse text-[12px]" aria-label={t('Email assignment')} data-testid="accounts-preview-emails">
                <thead>
                  <tr className="border-b border-line text-left text-[11px] uppercase tracking-[0.05em] text-ink-faint">
                    <th className="w-10 py-2 pl-3.5 font-medium">#</th>
                    <th className="py-2 pr-4 font-medium">{t('Email')}</th>
                    <th className="py-2 pr-4 font-medium">{t('Proxy')}</th>
                    <th className="py-2 pr-4 font-medium">{t('Result')}</th>
                  </tr>
                </thead>
                <tbody>
                  {emails.map(email => {
                    const problem = email.problem
                    const proxy = problem ? undefined : proxies.find(item => item.n === email.proxy)
                    return (
                      <tr key={email.n} className="border-b border-line/60 last:border-b-0" data-email={email.n}>
                        <td className="py-2 pl-3.5 text-ink-faint">{email.n}</td>
                        <td className={`break-all py-2 pr-4 font-mono ${problem ? 'opacity-50' : ''}`}>{email.email}</td>
                        <td className="break-all py-2 pr-4 font-mono text-ink-faint" data-testid="email-proxy">
                          {proxy?.address ? <><span className="text-ink-dim">#{proxy.n}</span> {proxy.address}</> : '—'}
                        </td>
                        <td className="py-2 pr-4" data-testid="email-result"><EmailResult email={email} checking={checking} /></td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {error && <p className="mt-4 text-[12px] text-danger" role="alert" data-testid="accounts-error">{error}</p>}

        <div className="mt-5 flex justify-end gap-2 border-t border-line pt-3.5">
          {stage === 'edit' && (
            <>
              <button type="button" className="btn btn-default" onClick={cancel}>{t('Cancel')}</button>
              <button type="button" className="btn btn-primary" disabled={!ready || sending} onClick={startCheck} data-testid="accounts-check">{t('Check proxies')}</button>
            </>
          )}
          {stage === 'check' && (
            <>
              <button type="button" className="btn btn-default" onClick={backToEdit} data-testid="accounts-edit">{t('Back')}</button>
              <button type="button" className="btn btn-primary" disabled={checking || !good || sending} onClick={add} data-testid="accounts-confirm">
                {checking || !good ? t('Add') : t('Add {count}', { count: good })}
              </button>
            </>
          )}
          {stage === 'done' && (
            <button type="button" className="btn btn-primary" disabled={submission?.stage !== 'done'} onClick={() => submission && onDone(submission.group, submission.freshAfter)} data-testid="accounts-done">{t('Done')}</button>
          )}
        </div>
      </div>
    </>
  )
}

function Counter({ count, testId }: { count: number; testId: string }) {
  return (
    <span className={`text-[11px] tabular-nums ${count > MAX_LINES ? 'text-danger' : 'text-ink-faint'}`} data-testid={testId}>
      {count} / {MAX_LINES}
    </span>
  )
}

const DOTS = { ok: 'bg-ok', bad: 'bg-danger', idle: 'bg-ink-faint', pulse: 'signal-pulse bg-signal' }

function Dot({ tone }: { tone: keyof typeof DOTS }) {
  return <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${DOTS[tone]}`} />
}

function Chip({ tone, label, value, of }: { tone: keyof typeof DOTS; label: string; value: number; of?: number }) {
  return (
    <span className="inline-flex items-center gap-1.5 rounded-full border border-line px-2.5 py-0.5 text-[11px] tabular-nums text-ink-dim">
      <Dot tone={tone} />
      {label} <b className="font-medium text-ink">{value}</b>{of !== undefined && ` / ${of}`}
    </span>
  )
}

function ProxyResult({ proxy, rounds }: { proxy: CheckedProxy; rounds: number }) {
  const { t } = useI18n()
  if (proxy.state === 'checking') {
    return (
      <span className="inline-flex items-center gap-1.5 text-[11px] text-ink-faint">
        <Dot tone="pulse" />
        {proxy.round > 1 ? t('Retry {round}/{rounds}', { round: proxy.round, rounds }) : t('Checking')}
      </span>
    )
  }
  if (proxy.state === 'ok' && proxy.check) {
    return (
      <span className="inline-flex items-center gap-1.5 font-mono text-[11px]">
        <Dot tone="ok" />
        {proxy.check.ip} · {proxy.check.country} · {proxy.check.latencyMs} ms
      </span>
    )
  }
  const why = proxy.problem?.kind === 'format'
    ? t('Wrong format')
    : proxy.problem?.kind === 'repeated'
      ? t('Same as proxy {line}', { line: proxy.problem.line ?? 0 })
      : proxy.check?.error
        ? translateProxyDiagnostic(proxy.check.error, t)
        : t('Proxy down')
  return (
    <span className="inline-flex items-center gap-1.5 text-[11px] text-danger">
      <Dot tone="bad" />
      {why}
    </span>
  )
}

function EmailResult({ email, checking }: { email: CheckedEmail; checking: boolean }) {
  const { t } = useI18n()
  const problem = email.problem
  if (problem) {
    const why = problem.kind === 'invalid'
      ? t('Not an email address')
      : problem.kind === 'in_group'
        ? t('Already in this group')
        : problem.kind === 'repeated'
          ? t('Same as line {line}', { line: problem.line ?? 0 })
          : problem.kind === 'no_proxy'
            ? t('No proxy passed')
            : problem.kind === 'fingerprint'
              ? t('Could not generate a fingerprint')
              : t('Could not be added')
    return (
      <span className="inline-flex items-center gap-1.5 text-[11px] text-danger">
        <Dot tone="bad" />
        {why}
      </span>
    )
  }
  if (email.state === 'adding') return <span className="inline-flex items-center gap-1.5 text-[11px] text-ink-faint"><Dot tone="pulse" />{t('Generating fingerprint')}</span>
  if (email.state === 'added') return <span className="inline-flex items-center gap-1.5 text-[11px]"><Dot tone="ok" />{t('Added')}</span>
  if (checking) return <span className="text-ink-faint">—</span>
  return <span className="inline-flex items-center gap-1.5 text-[11px]"><Dot tone="idle" />{t('Will be added')}</span>
}
