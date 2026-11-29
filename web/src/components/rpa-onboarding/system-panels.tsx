'use client'

import { ChevronDown, ChevronRight } from 'lucide-react'

import { useI18n } from '@/components/i18n-provider'
import {
  canPick,
  countsOf,
  missingParams,
  type ParamValues,
  type RpaConnection,
  type RpaSystem,
  type ScopeRow,
  type SystemParam,
} from '@/lib/rpa-onboarding'

/**
 * The systems accounts can be onboarded to: one panel each, one open at a time.
 *
 * The checkbox at the left of a panel's title chooses whether to onboard to
 * that system; it has nothing to do with the panel being open. Which systems
 * can be onboarded to is the platform's to open and close, so one it has
 * closed cannot be ticked. An open panel holds that system's parameters and
 * nothing else: no action, no table.
 */
export function SystemPanels({
  connection,
  systems,
  picked,
  open,
  values,
  rows,
  onPick,
  onToggle,
  onParam,
}: {
  connection: RpaConnection
  systems: RpaSystem[]
  picked: ReadonlySet<string>
  /** The one panel that is open, or null when all are closed. */
  open: string | null
  values: ParamValues
  /** The rows of the chosen scope, for each system's own counts. */
  rows: ScopeRow[]
  onPick: (system: string, on: boolean) => void
  onToggle: (system: string) => void
  onParam: (system: string, key: string, value: string) => void
}) {
  const { t } = useI18n()

  if (!connection.saved) {
    return <p className="panel px-4 py-3 text-[12px] text-ink-dim" data-testid="rpa-systems-empty">{t('Once an address and a key are saved and verified, the systems of the RPA platform are listed here.')}</p>
  }

  return (
    <div className="flex flex-col gap-2" data-testid="rpa-systems">
      {systems.map(system => {
        const isOpen = open === system.code
        const pickable = canPick(connection, system)
        const counts = countsOf(rows, system.code)
        const lacking = missingParams(system, values)
        const state = connection.refused
          ? { ok: false, text: t('Key invalid, state unknown') }
          : system.open
            ? { ok: true, text: t('Open on the platform · queue {queued}', { queued: system.queued }) }
            : { ok: false, text: t('Not open on the platform') }
        return (
          <section
            key={system.code}
            aria-label={system.name}
            data-testid={`rpa-system-${system.code}`}
            data-open={isOpen}
            className={`panel overflow-hidden ${isOpen ? 'border-signal/55' : ''}`}
          >
            <div className="flex items-stretch">
              <label className={`flex shrink-0 items-center pl-4 pr-1 ${pickable ? 'cursor-pointer' : ''}`} title={pickable ? undefined : t('Not open on the platform, so it cannot be chosen')}>
                <input
                  type="checkbox"
                  className="h-4 w-4 accent-signal"
                  aria-label={t('Onboard to {system}', { system: system.name })}
                  checked={pickable && picked.has(system.code)}
                  disabled={!pickable}
                  onChange={event => onPick(system.code, event.target.checked)}
                />
              </label>
              <button
                type="button"
                className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-3 gap-y-1 px-3 py-3 text-left text-[12px] outline-offset-[-2px]"
                aria-expanded={isOpen}
                aria-controls={`rpa-system-body-${system.code}`}
                onClick={() => onToggle(system.code)}
              >
                <span className="self-center text-ink-dim">{isOpen ? <ChevronDown size={14} aria-hidden /> : <ChevronRight size={14} aria-hidden />}</span>
                <span className="text-[14px] font-semibold">{system.name}</span>
                <span className={state.ok ? 'text-ok' : 'text-danger'} data-testid="rpa-system-state">{state.text}</span>
                {lacking > 0 && <span className="text-warn" data-testid="rpa-system-lacking">{t('{count} parameters not filled in', { count: lacking })}</span>}
                <span className="ml-auto tabular-nums text-ink-dim" data-testid="rpa-system-counts">
                  {rows.length ? t('Chosen scope: {pending} to onboard · {done} onboarded', counts) : t('Chosen scope: no profiles')}
                </span>
              </button>
            </div>
            {isOpen && (
              <div id={`rpa-system-body-${system.code}`} className="border-t border-line px-4 py-3" data-testid="rpa-system-body">
                <h3 className="mb-2 text-[12px] font-semibold">{t('Parameters')}</h3>
                {system.params.length ? (
                  <>
                    <div className="grid gap-x-3 gap-y-2.5 sm:grid-cols-2 lg:grid-cols-3">
                      {system.params.map(param => (
                        <ParamField
                          key={param.key}
                          param={param}
                          value={values[system.code]?.[param.key] ?? ''}
                          onChange={value => onParam(system.code, param.key, value)}
                        />
                      ))}
                    </div>
                    <p className="mt-2 text-[11px] text-ink-dim">{t('Kept on this computer as you fill it in, and used for every onboarding to this system. Fields marked * are required.')}</p>
                  </>
                ) : (
                  <p className="text-[12px] text-ink-dim" data-testid="rpa-system-noparams">{t('This system has no parameters to fill in.')}</p>
                )}
                <dl className="mt-3 grid grid-cols-[minmax(0,96px)_minmax(0,1fr)] gap-x-3 gap-y-2 text-[12px] [overflow-wrap:anywhere]" data-testid="rpa-system-fixed">
                  <dt className="col-span-2 text-ink-dim">{t('Fixed by the RPA platform, not changeable here:')}</dt>
                  {system.fixed.map(item => (
                    <div key={item.label} className="contents">
                      <dt className="text-ink-dim">{t(item.label)}</dt>
                      <dd>{item.literal ? item.value : t(item.value)}</dd>
                    </div>
                  ))}
                </dl>
              </div>
            )}
          </section>
        )
      })}
    </div>
  )
}

function ParamField({ param, value, onChange }: { param: SystemParam; value: string; onChange: (value: string) => void }) {
  const { t } = useI18n()
  return (
    <label className="block min-w-0 text-[12px] text-ink-dim">
      {t(param.label)}
      {param.required && <span className="text-danger" aria-hidden> *</span>}
      {param.type === 'select' ? (
        <select className="field mt-1 w-full" value={value} required={param.required} onChange={event => onChange(event.target.value)}>
          <option value="">{t('Choose…')}</option>
          {(param.options ?? []).map(option => <option key={option} value={option}>{option}</option>)}
        </select>
      ) : (
        <input
          className="field mt-1 w-full"
          type={param.type}
          min={param.type === 'number' ? 0 : undefined}
          autoComplete="off"
          value={value}
          required={param.required}
          onChange={event => onChange(event.target.value)}
        />
      )}
      {param.hint && <span className="mt-1 block text-[11px]">{t(param.hint)}</span>}
    </label>
  )
}
