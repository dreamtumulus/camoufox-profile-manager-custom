'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { X } from 'lucide-react'

import { useI18n } from '@/components/i18n-provider'
import { RECORDS_PAGE, RESULTS, nextRecords, type OnboardingRecord } from '@/lib/rpa-onboarding'
import { rpaOnboardingAPI } from '@/lib/rpa-onboarding-api'

const TONES = { ok: 'text-ok', danger: 'text-danger', warn: 'text-warn' } as const

/**
 * Every onboarding so far, in a drawer that opens from the right.
 *
 * It reads the newest hundred from the server when opened. When there are
 * more, a button under the last one reads the next hundred, as often as there
 * are more; what is already shown stays where it is. Closed with its ×, with
 * Escape, or by pressing outside it; focus then goes back to what opened it.
 */
export function RecordsDrawer({ open, onClose }: { open: boolean; onClose: () => void }) {
  // Mounted only while open, so every opening starts from the newest hundred.
  return open ? <Drawer onClose={onClose} /> : null
}

function Drawer({ onClose }: { onClose: () => void }) {
  const { t, locale } = useI18n()
  const panelRef = useRef<HTMLDivElement>(null)
  const onCloseRef = useRef(onClose)
  // Null until the newest have been read.
  const [rows, setRows] = useState<OnboardingRecord[] | null>(null)
  // How many there were when the drawer was opened: one onboarded since is seen on the next opening.
  const [total, setTotal] = useState(0)
  const [left, setLeft] = useState(0)
  const [reading, setReading] = useState(true)
  const [failed, setFailed] = useState(false)

  /** Read the newest records, or those older than the last one shown. */
  const read = useCallback(async (before?: number) => {
    setFailed(false)
    setReading(true)
    try {
      const page = await rpaOnboardingAPI.records(before)
      setRows(current => (before === undefined ? page.records : [...(current ?? []), ...page.records]))
      if (before === undefined) setTotal(page.total)
      setLeft(page.left)
    } catch {
      setFailed(true)
    } finally {
      setReading(false)
    }
  }, [])

  useEffect(() => {
    // The state it sets first is the state the drawer is mounted with; see the note on the profiles page.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    read()
  }, [read])

  useEffect(() => {
    onCloseRef.current = onClose
  }, [onClose])

  useEffect(() => {
    const panel = panelRef.current
    const opener = document.activeElement as HTMLElement | null
    const focusable = () =>
      Array.from(panel?.querySelectorAll<HTMLElement>('button:not([disabled]), [tabindex]:not([tabindex="-1"])') ?? [])
        .filter(element => element.offsetParent !== null)

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') return onCloseRef.current()
      // aria-modal alone does not keep Tab out of the page behind.
      if (event.key !== 'Tab') return
      const items = focusable()
      if (items.length === 0) return
      const first = items[0]
      const last = items[items.length - 1]
      const active = document.activeElement
      if (!panel?.contains(active)) {
        event.preventDefault()
        ;(event.shiftKey ? last : first).focus()
      } else if (event.shiftKey && (active === first || active === panel)) {
        event.preventDefault()
        last.focus()
      } else if (!event.shiftKey && active === last) {
        event.preventDefault()
        first.focus()
      }
    }
    document.addEventListener('keydown', onKeyDown)
    const overflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    panel?.focus()
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      document.body.style.overflow = overflow
      opener?.focus?.()
    }
  }, [])

  const shown = rows ?? []
  const time = (at: string) =>
    new Date(at).toLocaleString(locale, { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false })

  return (
    <div
      className="overlay-in fixed inset-0 z-40 flex justify-end bg-black/60"
      data-testid="rpa-records-backdrop"
      onMouseDown={event => {
        // Only a press that starts outside the drawer closes it.
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <div
        ref={panelRef}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-label={t('Onboarding records')}
        data-testid="rpa-records"
        className="flex h-full w-[720px] max-w-full flex-col border-l border-line bg-surface shadow-2xl shadow-black/60 outline-none"
      >
        <header className="flex shrink-0 items-start justify-between gap-4 border-b border-line px-4 py-3.5">
          <div>
            <h2 className="text-[14px] font-semibold">{t('Onboarding records')}</h2>
            <p className="mt-0.5 text-[12px] text-ink-dim" data-testid="rpa-records-total">
              {total
                ? t('{count} in all, newest first. Every system and every scope is here.', { count: total })
                : t('Every system and every scope is here.')}
            </p>
          </div>
          <button type="button" onClick={onClose} aria-label={t('Close')} className="btn btn-ghost -mr-1 h-7 w-7 p-0">
            <X size={15} strokeWidth={2} />
          </button>
        </header>

        {/* Only this part scrolls: the title stays, and so does the table's heading. */}
        <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 pb-3" tabIndex={0} role="region" aria-label={t('Onboarding records')} data-testid="rpa-records-scroll">
          <table className="w-full table-fixed border-collapse text-[12px]">
            <thead>
              <tr className="text-left text-ink-dim">
                <th className="sticky top-0 z-10 w-[60px] bg-surface py-2 pr-2 font-normal shadow-[0_1px_var(--color-line)] sm:w-[104px]">{t('Time')}</th>
                <th className="sticky top-0 z-10 bg-surface px-2 py-2 font-normal shadow-[0_1px_var(--color-line)]">{t('Account')}</th>
                <th className="sticky top-0 z-10 w-[36%] bg-surface px-2 py-2 font-normal shadow-[0_1px_var(--color-line)] sm:w-[170px]">{t('System / order')}</th>
                <th className="sticky top-0 z-10 w-[78px] bg-surface py-2 pl-2 font-normal shadow-[0_1px_var(--color-line)] sm:w-[100px]">{t('Result')}</th>
                <th className="sticky top-0 z-10 hidden w-[160px] bg-surface py-2 pl-2 font-normal shadow-[0_1px_var(--color-line)] sm:table-cell">{t('Reason')}</th>
              </tr>
            </thead>
            <tbody>
              {rows === null && !failed && <tr><td colSpan={5} className="py-5 text-center text-ink-dim">{t('Loading…')}</td></tr>}
              {rows === null && failed && (
                <tr>
                  <td colSpan={5} className="py-5 text-center text-danger" role="alert">
                    {t('The records could not be read.')}
                    <button type="button" className="btn btn-default ml-3" onClick={() => read()}>{t('Retry')}</button>
                  </td>
                </tr>
              )}
              {rows?.length === 0 && <tr><td colSpan={5} className="py-5 text-center text-ink-dim">{t('No records yet.')}</td></tr>}
              {shown.map(record => (
                <tr key={record.id} className="border-b border-line last:border-b-0">
                  <td className="py-2.5 pr-2 align-top tabular-nums">{time(record.at)}</td>
                  <td className="px-2 py-2.5 align-top [overflow-wrap:anywhere]" data-testid="rpa-record-account">
                    {/* An account is its address alone. A record from before the account library keeps what the profile was called. */}
                    {record.profile_name
                      ? <>{record.profile_name}<div className="mt-0.5 font-mono text-[11px] text-ink-dim">{record.email}</div></>
                      : <span className="font-mono">{record.email}</span>}
                  </td>
                  <td className="px-2 py-2.5 align-top">
                    {/* As it was called then: the system may have left the platform since. */}
                    {record.system_name}
                    {record.order_no && (
                      <div className="mt-0.5 font-mono text-[11px] text-ink-dim [overflow-wrap:anywhere] sm:whitespace-nowrap" data-testid="rpa-record-order">{record.order_no}</div>
                    )}
                  </td>
                  <td className={`py-2.5 pl-2 align-top ${TONES[RESULTS[record.result].tone]}`}>{t(RESULTS[record.result].text)}</td>
                  <td className="hidden py-2.5 pl-2 align-top text-ink-dim [overflow-wrap:anywhere] sm:table-cell" data-testid="rpa-record-reason">
                    {record.reason ?? ''}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {(left > 0 || shown.length > RECORDS_PAGE) && (
            <div className="flex flex-wrap items-center justify-center gap-3 border-t border-line pb-1 pt-3" data-testid="rpa-records-foot">
              {left > 0 && failed && <span className="text-[12px] text-danger" role="alert">{t('The records could not be read.')}</span>}
              {left > 0
                ? (
                    <button type="button" className="btn btn-default" disabled={reading} onClick={() => read(shown[shown.length - 1].id)}>
                      {t('Show {count} more ({left} left)', { count: nextRecords(left), left })}
                    </button>
                  )
                : <span className="text-[12px] text-ink-dim">{t('All {count} shown', { count: shown.length })}</span>}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
