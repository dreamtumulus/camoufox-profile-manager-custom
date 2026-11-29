'use client'

import { useState } from 'react'

import { useI18n } from '@/components/i18n-provider'
import { ADDRESS_PROBLEMS, addressProblem, keyProblem } from '@/lib/rpa-onboarding'
import type { RpaConnection } from '@/lib/rpa-onboarding-api'

/**
 * The RPA platform's address and key: typed once, the key then shown only as a masked preview.
 *
 * A new address and key take the saved ones' place only after the platform
 * accepts the key, so cancelling, a typo or a refusal leaves the saved ones in
 * use. Nothing is written under the two fields while all is well; the one
 * line that can appear says the platform refuses the saved key.
 */
export function ConnectionRow({
  connection,
  refreshing,
  onRefresh,
  onSave,
}: {
  connection: RpaConnection
  refreshing: boolean
  onRefresh: () => void
  /** Called with an address and a key that both look right. Resolves to why they were not saved, or null once they are. */
  onSave: (url: string, key: string) => Promise<string | null>
}) {
  const { t } = useI18n()
  const [editing, setEditing] = useState(false)
  const [url, setUrl] = useState(connection.url)
  const [key, setKey] = useState('')
  const [shown, setShown] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const form = editing || !connection.saved

  function close() {
    setEditing(false)
    setKey('')
    setShown(false)
    setError(null)
  }

  async function save() {
    const wrongAddress = addressProblem(url)
    if (wrongAddress) return setError(t(ADDRESS_PROBLEMS[wrongAddress]))
    const wrongKey = keyProblem(key)
    if (wrongKey) return setError(wrongKey === 'empty' ? t('Enter the API key.') : t('A key has no spaces or line breaks in it.'))
    setError(null)
    setBusy(true)
    const refusal = await onSave(url.trim().replace(/\/+$/, ''), key.trim())
    setBusy(false)
    if (refusal) setError(refusal)
    else close()
  }

  const onKeyDown = (event: React.KeyboardEvent) => {
    if (event.key === 'Enter') { event.preventDefault(); save() }
    else if (event.key === 'Escape' && connection.saved && !busy) { event.preventDefault(); close() }
  }

  return (
    <div className="panel px-4 py-3" data-testid="rpa-connection">
      <div className="field-label" id="rpa-connection-label">{t('Address and key')}</div>
      {form ? (
        <div className="grid gap-x-3 gap-y-2.5 sm:grid-cols-2">
          <label className="block text-[12px] text-ink-dim">
            {t('Platform address')}
            <input
              className="field mt-1 w-full font-mono"
              type="text"
              autoComplete="off"
              spellCheck={false}
              placeholder="http://127.0.0.1:18000"
              value={url}
              disabled={busy}
              onChange={event => { setUrl(event.target.value); setError(null) }}
              onKeyDown={onKeyDown}
            />
          </label>
          <label className="block text-[12px] text-ink-dim">
            {t('API key')}
            <span className="mt-1 flex gap-2">
              <input
                className="field min-w-0 flex-1 font-mono"
                type={shown ? 'text' : 'password'}
                autoComplete="off"
                spellCheck={false}
                placeholder="rpa_…"
                value={key}
                disabled={busy}
                onChange={event => { setKey(event.target.value); setError(null) }}
                onKeyDown={onKeyDown}
              />
              <button type="button" className="btn btn-ghost" onClick={() => setShown(!shown)} aria-pressed={shown}>
                {shown ? t('Hide') : t('Show')}
              </button>
            </span>
          </label>
          <div className="flex flex-wrap gap-2 sm:col-span-2">
            <button type="button" className="btn btn-primary" disabled={busy} onClick={save}>{busy ? t('Verifying…') : t('Save and verify')}</button>
            {connection.saved && <button type="button" className="btn btn-default" disabled={busy} onClick={close}>{t('Cancel')}</button>}
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap gap-2" aria-labelledby="rpa-connection-label" role="group">
          <div className="min-w-0 flex-[1_1_180px] rounded-md border border-dashed border-line px-2.5 py-1.5 font-mono [overflow-wrap:anywhere]" data-testid="rpa-url">{connection.url}</div>
          <div className="min-w-0 flex-[1_1_180px] rounded-md border border-dashed border-line px-2.5 py-1.5 font-mono [overflow-wrap:anywhere]" data-testid="rpa-key">{connection.preview}</div>
          <button type="button" className="btn btn-default" disabled={refreshing} onClick={onRefresh}>{refreshing ? t('Refreshing…') : t('Refresh')}</button>
          <button
            type="button"
            className="btn btn-default"
            disabled={refreshing}
            onClick={() => {
              // Start from the address in use; the key is always typed anew.
              setUrl(connection.url)
              setEditing(true)
            }}
          >
            {t('Change')}
          </button>
        </div>
      )}
      {error && <p className="mt-1.5 text-[12px] text-danger" role="alert">{error}</p>}
      {connection.saved && connection.refused && (
        <p className="mt-1.5 text-[12px] text-danger" role="status" data-testid="rpa-refused">
          {t('The key is invalid or was disabled. Change it to a valid one.')}
        </p>
      )}
    </div>
  )
}
