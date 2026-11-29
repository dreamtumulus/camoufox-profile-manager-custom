'use client'

import { useState } from 'react'

import { useI18n } from '@/components/i18n-provider'
import { ConnectionRow } from '@/components/rpa-onboarding/connection-row'
import { RecordsDrawer } from '@/components/rpa-onboarding/records-drawer'
import { ScopeTable } from '@/components/rpa-onboarding/scope-table'
import { SystemPanels } from '@/components/rpa-onboarding/system-panels'
import { useToast } from '@/components/toast'
import { chosenSystems, defaultOpen, type ParamValues } from '@/lib/rpa-onboarding'
import {
  SAMPLE_CONNECTION,
  SAMPLE_GROUPS,
  SAMPLE_PICKED,
  SAMPLE_RECORDS,
  SAMPLE_ROWS,
  SAMPLE_SYSTEMS,
} from '@/lib/rpa-onboarding-sample'

/**
 * RPA onboarding: the page, ahead of its function.
 *
 * Three blocks, in this order: the RPA platform's address and key; the
 * systems accounts can be onboarded to, one panel each, ticked to choose
 * them; and the configuration scope with its profiles, whose heading carries
 * the button that opens the records in a drawer on the right.
 *
 * Nothing here reaches the RPA platform yet. What is shown is sample data,
 * and what is ticked, opened, filled in or chosen lives only as long as the
 * page does. The three things that need the platform (refreshing, saving an
 * address and key, onboarding a row) say that they are not connected.
 */
export default function RpaOnboardingPage() {
  const { t } = useI18n()
  const toast = useToast()
  const connection = SAMPLE_CONNECTION
  const systems = SAMPLE_SYSTEMS
  const [picked, setPicked] = useState<ReadonlySet<string>>(() => new Set(SAMPLE_PICKED))
  const [open, setOpen] = useState<string | null>(() => defaultOpen(SAMPLE_SYSTEMS))
  const [values, setValues] = useState<ParamValues>({})
  const [group, setGroup] = useState<string | null>(SAMPLE_GROUPS[0]?.id ?? null)
  const [records, setRecords] = useState(false)

  const rows = SAMPLE_ROWS.filter(row => row.group === group)
  const chosen = chosenSystems(connection, systems, picked)
  const notConnected = () => toast('info', t('Not connected yet'), t('The page is built ahead of its function: this does nothing for now.'))

  return (
    <div className="flex max-w-[1120px] flex-col gap-5 p-5">
      <h1 className="sr-only">{t('RPA onboarding')}</h1>
      <p className="rounded-md border border-dashed border-warn/40 bg-warn/10 px-3 py-2 text-[12px] text-warn" role="note" data-testid="rpa-sample-note">
        {t('Sample data: this page is not connected to the RPA platform yet. The systems, profiles and records below are examples, and nothing here onboards an account.')}
      </p>

      <section aria-labelledby="rpa-block-connection">
        <BlockHead number={1} id="rpa-block-connection" title={t('RPA platform connection')} />
        <ConnectionRow
          connection={connection}
          onRefresh={notConnected}
          onSave={async () => t('Not connected yet: the address and key were not saved.')}
        />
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
          onOnboard={notConnected}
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
