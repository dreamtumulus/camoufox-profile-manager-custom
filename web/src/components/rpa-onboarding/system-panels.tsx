'use client'

import { ChevronDown, ChevronRight } from 'lucide-react'

import { useI18n } from '@/components/i18n-provider'
import {
  FIXED_SETTINGS,
  SYSTEMS_PROBLEMS,
  canPick,
  countsOf,
  missingParams,
  type ParamValues,
  type ScopeRow,
  type SystemParam,
} from '@/lib/rpa-onboarding'
import type { RpaConnection, RpaSystem } from '@/lib/rpa-onboarding-api'

/**
 * The platform's systems accounts can be onboarded to: one panel each, one open at a time.
 *
 * The checkbox at the left of a panel's title chooses whether to onboard to
 * that system; it has nothing to do with the panel being open. Which systems
 * can be onboarded to is the platform's to open and close, so one it has
 * closed cannot be ticked, and says so; one it has open says nothing. An open
 * panel holds that system's parameters and nothing else: no action, no table.
 *
 * When the systems cannot be listed, the block says why in one line instead.
 */
export function SystemPanels({
  connection,
  systems,
  problem,
  picked,
  open,
  values,
  rows,
  onPick,
  onToggle,
  onParam,
  onParamSave,
}: {
  connection: RpaConnection
  /** Null while they are being read for the first time. */
  systems: RpaSystem[] | null
  /** Why they could not be read, by the server's code; null when they were. */
  problem: string | null
  picked: ReadonlySet<string>
  /** The one panel that is open, or null when all are closed. */
  open: string | null
  values: ParamValues
  /** The rows of the chosen scope, for each system's own counts. */
  rows: ScopeRow[]
  onPick: (system: string, on: boolean) => void
  onToggle: (system: string) => void
  /** A parameter is being filled in. */
  onParam: (system: string, key: string, value: string) => void
  /** What is filled in for a system is to be kept: a choice was made, or a field was left. */
  onParamSave: (system: string) => void
}) {
  const { t } = useI18n()
  const said = !connection.saved
    ? t('Once an address and a key are saved and verified, the systems of the RPA platform are listed here.')
    : problem
      ? t(SYSTEMS_PROBLEMS[problem] ?? 'The systems of the RPA platform could not be read.')
      : systems === null
        ? t('Reading the systems of the RPA platform…')
        : systems.length === 0
          ? t('The RPA platform has no system that accounts can be onboarded to yet.')
          : null

  if (said !== null || systems === null) {
    return (
      <p className={`panel px-4 py-3 text-[12px] ${problem && connection.saved ? 'text-danger' : 'text-ink-dim'}`} role="status" data-testid="rpa-systems-empty">
        {said}
      </p>
    )
  }

  return (
    <div className="flex flex-col gap-2" data-testid="rpa-systems">
      {systems.map(system => {
        const isOpen = open === system.code
        const pickable = canPick(connection, system)
        const counts = countsOf(rows, system.code)
        const lacking = missingParams(system, values)
        const fixed = FIXED_SETTINGS[system.code]
        const whyNot = !system.open
          ? t('Not open on the platform, so it cannot be chosen')
          : !system.params_supported
            ? t('It asks for parameters this page cannot show yet, so it cannot be chosen')
            : undefined
        return (
          <section
            key={system.code}
            aria-label={system.name}
            data-testid={`rpa-system-${system.code}`}
            data-open={isOpen}
            className={`panel overflow-hidden ${isOpen ? 'border-signal/55' : ''}`}
          >
            <div className="flex items-stretch">
              <label className={`flex shrink-0 items-center pl-4 pr-1 ${pickable ? 'cursor-pointer' : ''}`} title={pickable ? undefined : whyNot}>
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
                {/* Nothing is said of a system the platform has open; only of one it has not. */}
                {!system.open && <span className="text-danger" data-testid="rpa-system-state">{t('Not open on the platform')}</span>}
                {lacking > 0 && <span className="text-warn" data-testid="rpa-system-lacking">{t('{count} parameters not filled in', { count: lacking })}</span>}
                <span className="ml-auto tabular-nums text-ink-dim" data-testid="rpa-system-counts">
                  {rows.length ? t('Chosen scope: {pending} to onboard · {done} onboarded', counts) : t('Chosen scope: no profiles')}
                </span>
              </button>
            </div>
            {isOpen && (
              <div id={`rpa-system-body-${system.code}`} className="border-t border-line px-4 py-3" data-testid="rpa-system-body">
                <h3 className="mb-2 text-[12px] font-semibold">{t('Parameters')}</h3>
                {system.params.length > 0 && (
                  <>
                    <div className="grid gap-x-3 gap-y-2.5 sm:grid-cols-2 lg:grid-cols-3">
                      {system.params.map(param => {
                        const current = values[system.code] ?? {}
                        const node = current.node ?? ''
                        const shown =
                          param.key === 'group' && param.options
                            ? {
                                ...param,
                                options: param.options.filter(option => !node || !option.node || option.node === node),
                                hint: null,
                              }
                            : system.code === 'onedayapi'
                              ? { ...param, hint: null }
                              : param
                        return (
                          <ParamField
                            key={param.key}
                            param={shown}
                            value={current[param.key] ?? ''}
                            onChange={value => {
                              onParam(system.code, param.key, value)
                              if (param.type === 'select') {
                                const has = (key: string) => system.params.some(item => item.key === key)
                                if (param.key === 'org') {
                                  const org = param.options?.find(option => option.value === value)
                                  if (org?.default_node && has('node')) {
                                    onParam(system.code, 'node', org.default_node)
                                  }
                                  if (org?.default_group != null && has('group')) {
                                    onParam(system.code, 'group', org.default_group)
                                  }
                                }
                                if (param.key === 'node' && has('group')) {
                                  const group = system.params
                                    .find(item => item.key === 'group')
                                    ?.options?.find(option => option.node === value)
                                  onParam(system.code, 'group', group?.value ?? '')
                                }
                                // Save after all the dependent values are set.
                                onParamSave(system.code)
                              }
                            }}
                            onSave={() => {
                              if (param.type !== 'select') onParamSave(system.code)
                            }}
                          />
                        )
                      })}
                    </div>
                    {system.code !== 'onedayapi' && (
                      <p className="mt-2 text-[11px] text-ink-dim">{t('Kept on this computer as you fill it in, and used for every onboarding to this system. Fields marked * are required.')}</p>
                    )}
                  </>
                )}
                {system.params.length === 0 && system.params_supported && (
                  <p className="text-[12px] text-ink-dim" data-testid="rpa-system-noparams">{t('This system has no parameters to fill in.')}</p>
                )}
                {!system.params_supported && (
                  <p className="mt-2 text-[12px] text-warn" data-testid="rpa-system-unsupported">
                    {t('This system asks for parameters this page cannot show yet, so accounts cannot be onboarded to it from here.')}
                  </p>
                )}
                {fixed && (
                  <dl className="mt-3 grid grid-cols-[minmax(0,96px)_minmax(0,1fr)] gap-x-3 gap-y-2 text-[12px] [overflow-wrap:anywhere]" data-testid="rpa-system-fixed">
                    <dt className="col-span-2 text-ink-dim">{t('Fixed by the RPA platform, not changeable here:')}</dt>
                    {fixed.map(item => (
                      <div key={item.label} className="contents">
                        <dt className="text-ink-dim">{t(item.label)}</dt>
                        <dd>{item.literal ? item.value : t(item.value)}</dd>
                      </div>
                    ))}
                  </dl>
                )}
              </div>
            )}
          </section>
        )
      })}
    </div>
  )
}

/** One parameter. Its label and hint are the platform's own words, so they are shown as given. */
function ParamField({ param, value, onChange, onSave }: { param: SystemParam; value: string; onChange: (value: string) => void; onSave: () => void }) {
  const { t } = useI18n()
  return (
    <label className="block min-w-0 text-[12px] text-ink-dim">
      {param.label}
      {param.required && <span className="text-danger" aria-hidden> *</span>}
      {param.type === 'select' ? (
        <select
          className="field mt-1 w-full"
          value={value}
          required={param.required}
          onChange={event => {
            // A choice is complete as soon as it is made.
            onChange(event.target.value)
            onSave()
          }}
        >
          <option value="">{param.placeholder ?? t('Choose…')}</option>
          {(param.options ?? []).map(option => (
            <option key={option.value} value={option.value}>{option.label}</option>
          ))}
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
          onBlur={onSave}
        />
      )}
      {param.hint && <span className="mt-1 block text-[11px]">{param.hint}</span>}
    </label>
  )
}
