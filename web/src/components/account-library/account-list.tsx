'use client'

import { useState } from 'react'
import { ChevronRight, Users } from 'lucide-react'

import { EmptyState } from '@/components/empty-state'
import { useI18n } from '@/components/i18n-provider'
import { ConfirmDialog } from '@/components/modal'
import { SOURCE_LABELS, groupProxyOrders, sectionsOf, selectRows, selectionOf, type Account, type Section } from '@/lib/account-library'
import { OS_LABELS, formatLastUsed } from '@/lib/api'
import { translateProxyDiagnostic } from '@/lib/diagnostics'
import type { Translator } from '@/lib/i18n'

interface Props {
  accounts: Account[]
  /** The group the list is narrowed to; empty for all of them. */
  filter: string
  /** Rows numbered after this were added just now and are marked once. */
  freshAfter: number | null
  onFilter: (group: string) => void
  onAdd: () => void
  onDelete: (ids: string[]) => void
}

/** Five cells follow the checkbox in a row; a group's line spans them. */
const SPAN = 5

/**
 * The accounts, folded by group as the profiles page folds its groups: every
 * group closed until it is pressed, a group that is alone on screen open by
 * itself until it is pressed. A row can only be deleted — there is no Run and no editing; browsers
 * are opened by RPA onboarding.
 */
export function AccountList({ accounts, filter, freshAfter, onFilter, onAdd, onDelete }: Props) {
  const { t } = useI18n()
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(new Set())
  // The group that was folded while it was alone on screen. It is kept apart from
  // `expanded`, which says nothing of a lone group: that one is open unless it is here.
  const [foldedAlone, setFoldedAlone] = useState<string | null>(null)
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set())
  // The rows a confirmation is being asked for, while it is.
  const [pending, setPending] = useState<string[] | null>(null)

  const sections = sectionsOf(accounts, filter)
  const all = sectionsOf(accounts, '')
  const single = sections.length === 1
  // What can still be selected: rows deleted or filtered away meanwhile are not counted.
  const visible = sections.flatMap(section => section.rows)
  const picked = visible.filter(account => selected.has(account.id))
  const header = selectionOf(visible, selected)
  const one = pending?.length === 1 ? accounts.find(account => account.id === pending[0]) : undefined

  function toggle(group: string) {
    if (single) {
      setFoldedAlone(current => (current === group ? null : group))
      return
    }
    setExpanded(current => {
      const next = new Set(current)
      if (next.has(group)) next.delete(group)
      else next.add(group)
      return next
    })
  }

  function confirmDelete() {
    if (!pending) return
    onDelete(pending)
    setSelected(current => new Set([...current].filter(id => !pending.includes(id))))
    setPending(null)
  }

  return (
    <>
      <header className="sticky top-0 z-20 flex min-h-[52px] flex-wrap items-center gap-x-3 gap-y-2 border-b border-line bg-canvas/85 px-5 py-2 backdrop-blur">
        <h1 className="text-[14px] font-semibold">{t('Account library')}</h1>
        <select
          className="field field-compact w-[170px] max-w-full"
          aria-label={t('Filter by group')}
          value={filter}
          onChange={event => {
            setSelected(new Set())
            // A group opens by itself each time it is filtered to, folded before or not.
            setFoldedAlone(null)
            onFilter(event.target.value)
          }}
          data-testid="accounts-filter"
        >
          <option value="">{t('All groups · {count}', { count: accounts.length })}</option>
          {all.map(section => (
            <option key={section.group} value={section.group}>{`${section.group} · ${section.rows.length}`}</option>
          ))}
        </select>
        <span className="flex-1" />
        {picked.length > 0 && (
          <button type="button" className="btn btn-danger" onClick={() => setPending(picked.map(account => account.id))} data-testid="accounts-delete-selected">
            {t('Delete {count}', { count: picked.length })}
          </button>
        )}
        {sections.length > 1 && (
          <>
            <button type="button" className="btn btn-ghost" onClick={() => setExpanded(new Set(all.map(section => section.group)))}>{t('Expand all')}</button>
            <button type="button" className="btn btn-ghost" onClick={() => setExpanded(new Set())}>{t('Collapse all')}</button>
          </>
        )}
        <button type="button" className="btn btn-primary" onClick={onAdd} data-testid="accounts-add">{t('Add')}</button>
      </header>

      {sections.length === 0 ? (
        <EmptyState
          icon={<Users size={18} />}
          title={t('No accounts yet')}
          body=""
          action={<button type="button" className="btn btn-default" onClick={onAdd}>{t('Add')}</button>}
        />
      ) : (
        <table className="w-full table-fixed border-collapse" aria-label={t('Accounts')} data-testid="accounts-table">
          <thead>
            <tr className="border-b border-line text-left text-[11px] uppercase tracking-[0.05em] text-ink-faint">
              <th className="w-11 py-2 pl-5">
                <input
                  type="checkbox"
                  className="accent-signal"
                  aria-label={t('Select all')}
                  disabled={!visible.some(account => !account.busy)}
                  checked={header === 'all'}
                  ref={element => { if (element) element.indeterminate = header === 'some' }}
                  onChange={() => setSelected(current => selectRows(current, visible, header !== 'all'))}
                  data-testid="accounts-select-all"
                />
              </th>
              <th className="py-2 pr-4 font-medium sm:w-[28%]">{t('Email')}</th>
              <th className="hidden py-2 pr-4 font-medium sm:table-cell sm:w-[31%]">{t('Proxy')}</th>
              {/* The fingerprint takes what is left: the time keeps a width of its own, or a window near 1024 px squeezes it to one character a line. */}
              <th className="hidden py-2 pr-4 font-medium lg:table-cell">{t('Fingerprint')}</th>
              <th className="hidden py-2 pr-4 font-medium md:table-cell md:w-[104px]">{t('Time added')}</th>
              <th className="w-[76px] py-2 pr-5" />
            </tr>
          </thead>
          <tbody data-testid="accounts-rows">
            {sections.map(section => {
              const open = single ? foldedAlone !== section.group : expanded.has(section.group)
              return (
                <SectionRows
                  key={section.group}
                  section={section}
                  open={open}
                  accounts={accounts}
                  selected={selected}
                  freshAfter={freshAfter}
                  onToggle={() => toggle(section.group)}
                  onSelectGroup={on => setSelected(current => selectRows(current, section.rows, on))}
                  onSelect={(id, on) => setSelected(current => {
                    const next = new Set(current)
                    if (on) next.add(id)
                    else next.delete(id)
                    return next
                  })}
                  onDelete={id => setPending([id])}
                />
              )
            })}
          </tbody>
        </table>
      )}

      <ConfirmDialog
        open={pending !== null}
        title={one ? t('Delete {name}?', { name: one.email }) : t('Delete {count} accounts?', { count: pending?.length ?? 0 })}
        body={t('The browser data is deleted too and cannot be recovered.')}
        confirmLabel={t('Delete')}
        destructive
        onConfirm={confirmDelete}
        onCancel={() => setPending(null)}
      />
    </>
  )
}

function SectionRows({
  section,
  open,
  accounts,
  selected,
  freshAfter,
  onToggle,
  onSelectGroup,
  onSelect,
  onDelete,
}: {
  section: Section
  open: boolean
  accounts: Account[]
  selected: ReadonlySet<string>
  freshAfter: number | null
  onToggle: () => void
  onSelectGroup: (on: boolean) => void
  onSelect: (id: string, on: boolean) => void
  onDelete: (id: string) => void
}) {
  const { t, locale } = useI18n()
  const state = selectionOf(section.rows, selected)
  const orders = groupProxyOrders(accounts, section.group)
  return (
    <>
      {/* The whole line toggles, as on the profiles page; the button inside is the same action for the keyboard. */}
      <tr
        className="cursor-pointer border-b border-line bg-surface hover:bg-raised"
        onClick={onToggle}
        data-group={section.group}
        data-open={open}
      >
        <td className="py-2 pl-5" onClick={event => event.stopPropagation()}>
          <input
            type="checkbox"
            className="accent-signal"
            aria-label={t('Select all accounts in {name}', { name: section.group })}
            disabled={section.free.length === 0}
            checked={state === 'all'}
            ref={element => { if (element) element.indeterminate = state === 'some' }}
            onChange={() => onSelectGroup(state !== 'all')}
          />
        </td>
        <td colSpan={SPAN} className="py-2 pr-5">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <button
              type="button"
              className="inline-flex items-center gap-2 font-semibold"
              aria-expanded={open}
              onClick={event => {
                event.stopPropagation()
                onToggle()
              }}
            >
              <ChevronRight size={14} aria-hidden="true" className={`text-ink-faint transition-transform ${open ? 'rotate-90' : ''}`} />
              {section.group}
            </button>
            <span className="rounded-full border border-line-strong bg-raised px-2 text-[11px] leading-[18px] text-ink-dim" data-testid="group-count">
              {t('{count} accounts', { count: section.rows.length })}
            </span>
            {section.failing > 0 && (
              <span className="inline-flex items-center gap-1.5 text-[11px] text-danger" data-testid="group-failing">
                <span className="h-1.5 w-1.5 rounded-full bg-danger" />
                {t('Proxy down: {count}', { count: section.failing })}
              </span>
            )}
            <span className="ml-auto text-[12px] text-ink-faint">{t('Last added {when}', { when: formatLastUsed(section.latest, locale) })}</span>
          </div>
        </td>
      </tr>
      {open && section.rows.map(account => {
        const fresh = freshAfter !== null && account.seq > freshAfter
        const place = orders.indexOf(account.proxyOrder) + 1
        return (
          <tr key={account.id} className={`border-b border-line/60 align-top ${fresh ? 'bg-signal/5' : ''}`} data-row={account.id} data-fresh={fresh}>
            <td className="relative py-2.5 pl-5">
              {fresh && <span className="absolute left-0 top-0 h-full w-[2px] bg-signal" aria-hidden />}
              <input
                type="checkbox"
                className="accent-signal"
                aria-label={t('Select {name}', { name: account.email })}
                disabled={account.busy}
                title={account.busy ? t('Onboarding now') : undefined}
                checked={selected.has(account.id)}
                onChange={event => onSelect(account.id, event.target.checked)}
              />
            </td>
            <td className="break-all py-2.5 pr-4 font-mono text-[12px]">
              {account.email}
              {account.busy && (
                <div className="mt-1 flex items-center gap-1.5 font-sans text-[11px] text-signal" data-testid="account-busy">
                  <span className="signal-pulse h-1.5 w-1.5 shrink-0 rounded-full bg-signal" />
                  {t('Onboarding now')}
                </div>
              )}
            </td>
            <td className="hidden py-2.5 pr-4 sm:table-cell">
              <div className="break-all font-mono text-[12px] text-ink-faint" data-testid="account-proxy">{account.proxy}</div>
              <div className="mt-0.5 flex items-center gap-1.5 font-mono text-[11px] text-ink-faint" title={t('Proxy {number}', { number: place })} data-testid="account-check" data-ok={account.check.ok}>
                <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${account.check.ok ? 'bg-ok' : 'bg-danger'}`} />
                {account.check.ok
                  ? `${account.check.ip} · ${account.check.country} · ${account.check.latencyMs} ms`
                  : <span className="font-sans text-danger">{account.check.error ? translateProxyDiagnostic(account.check.error, t) : t('Proxy down')}</span>}
              </div>
            </td>
            <td
              className="hidden py-2.5 pr-4 text-ink-dim lg:table-cell"
              title={deviceOf(account, t)}
              data-testid="account-fingerprint"
            >
              {OS_LABELS[account.options.os]}
              <div className="mt-0.5 break-all font-mono text-[11px] text-ink-faint">
                {account.options.source === 'preset'
                  ? `${t(SOURCE_LABELS.preset)} · ${account.presetId?.split(':').pop() ?? ''}`
                  : 'fpgen'}
              </div>
            </td>
            <td className="hidden whitespace-nowrap py-2.5 pr-4 text-ink-dim md:table-cell">{formatLastUsed(account.addedAt, locale)}</td>
            <td className="py-2 pr-5 text-right">
              <button
                type="button"
                className="btn btn-ghost h-[26px] px-2.5 text-[12px] hover:text-danger"
                disabled={account.busy}
                title={account.busy ? t('Onboarding now') : undefined}
                onClick={() => onDelete(account.id)}
              >
                {t('Delete')}
              </button>
            </td>
          </tr>
        )
      })}
    </>
  )
}

/** What is known of the machine an account's fingerprint is, for the tooltip. */
function deviceOf(account: Account, t: Translator): string {
  const { cores, memoryGb, browserMajor } = account.device
  return [
    cores === null ? null : t('{cores} cores', { cores }),
    memoryGb === null ? null : `${memoryGb} GB`,
    browserMajor === null ? null : `Firefox ${browserMajor}`,
  ].filter(Boolean).join(' · ')
}
