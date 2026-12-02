'use client'

import { useState, type RefObject } from 'react'

import { useI18n } from '@/components/i18n-provider'
import { useToast } from '@/components/toast'
import { HUMAN_LEVELS, rpaAutomationAPI, type HumanLevel, type RpaAutomation } from '@/lib/rpa-onboarding-api'

const LEVEL_NAMES: Record<HumanLevel, string> = {
  off: 'Off (fastest, least human-like)',
  basic: 'Basic',
  realistic: 'Realistic',
}

/**
 * The page's first block: what the app does inside an account's browser on
 * its own.
 *
 * Three settings in one row, each on its own row in a narrow window: the
 * master switch, the human level, and the shared Authentik password. The
 * switch and the level are saved as they are changed; the password when Save
 * password is pressed. The password is never read back: the box only says
 * whether one is saved.
 *
 * The card carries no sentence of explanation. What cannot be changed is
 * shown disabled, with the reason as its tooltip.
 */
export function AutomationBlock({ automation, onChange, passwordRef }: {
  automation: RpaAutomation
  /** The server's answer after a change: the whole of the three settings. */
  onChange: (next: RpaAutomation) => void
  /** The password box, so that the page can send someone to it. */
  passwordRef: RefObject<HTMLInputElement | null>
}) {
  const { t } = useI18n()
  const toast = useToast()
  const [switching, setSwitching] = useState(false)
  const [savingLevel, setSavingLevel] = useState(false)
  const [password, setPassword] = useState('')
  const [savingPassword, setSavingPassword] = useState(false)

  /** After a refusal the server is asked what holds now; failing that, what was shown stays. */
  const readAgain = () => rpaAutomationAPI.read().then(onChange).catch(() => {})

  async function switchAutomation() {
    if (switching || automation.locked) return
    setSwitching(true)
    try {
      const saved = await rpaAutomationAPI.setEnabled(!automation.enabled)
      onChange(saved)
      toast('ok', saved.enabled ? t('Automation turned on') : t('Automation turned off'))
    } catch {
      toast('error', t('Could not change automation'))
      await readAgain()
    } finally {
      setSwitching(false)
    }
  }

  async function chooseLevel(level: HumanLevel) {
    if (savingLevel || level === automation.human_level) return
    setSavingLevel(true)
    try {
      onChange(await rpaAutomationAPI.setHumanLevel(level))
      toast('ok', t('Human level saved'))
    } catch {
      toast('error', t('Could not save the human level'))
      await readAgain()
    } finally {
      setSavingLevel(false)
    }
  }

  async function savePassword(event: React.FormEvent) {
    event.preventDefault()
    if (savingPassword || !password) return
    setSavingPassword(true)
    try {
      onChange(await rpaAutomationAPI.setPassword(password))
      setPassword('')
      toast('ok', t('Authentik password saved'))
    } catch {
      toast('error', t('Could not save the Authentik password'))
    } finally {
      setSavingPassword(false)
    }
  }

  return (
    <div
      className="panel grid gap-x-7 gap-y-3 px-4 py-3 md:grid-cols-[auto_minmax(170px,240px)_minmax(0,1fr)]"
      data-testid="rpa-automation"
    >
      <div className="min-w-0">
        <span id="rpa-automation-switch-label" className="block text-[12px] text-ink-dim">{t('Master switch')}</span>
        <span className="mt-1 flex h-[34px] items-center">
          <button
            type="button"
            role="switch"
            aria-checked={automation.enabled}
            aria-labelledby="rpa-automation-switch-label"
            disabled={switching || automation.locked}
            title={automation.locked ? t('Set by CPM_AUTOMATION_ENABLED in the environment. Change it there and restart.') : undefined}
            onClick={switchAutomation}
            className={`relative h-5 w-9 shrink-0 rounded-full border transition-colors disabled:cursor-not-allowed disabled:opacity-60 ${automation.enabled ? 'border-signal bg-signal' : 'border-line bg-canvas'}`}
            data-testid="rpa-automation-switch"
          >
            <span aria-hidden className={`absolute top-0.5 h-3.5 w-3.5 rounded-full transition-all ${automation.enabled ? 'left-[18px] bg-white' : 'left-0.5 bg-ink-faint'}`} />
          </button>
        </span>
      </div>

      <label className="block min-w-0 text-[12px] text-ink-dim">
        {t('Human level')}
        <select
          className="field mt-1 w-full"
          value={automation.human_level}
          disabled={savingLevel}
          onChange={event => chooseLevel(event.target.value as HumanLevel)}
          data-testid="rpa-human-level"
        >
          {HUMAN_LEVELS.map(level => <option key={level} value={level}>{t(LEVEL_NAMES[level])}</option>)}
        </select>
      </label>

      <form className="min-w-0" onSubmit={savePassword} data-testid="rpa-authentik-form">
        <label htmlFor="rpa-authentik-password" className="block text-[12px] text-ink-dim">{t('Authentik password')}</label>
        <span className="mt-1 flex flex-wrap gap-2">
          <input
            id="rpa-authentik-password"
            ref={passwordRef}
            type="password"
            className="field min-w-0 flex-[1_1_120px]"
            value={password}
            onChange={event => setPassword(event.target.value)}
            placeholder={automation.password_saved ? t('Saved; enter a new one to replace it') : t('Not saved yet')}
            autoComplete="new-password"
            spellCheck={false}
          />
          <button type="submit" className="btn btn-default shrink-0 whitespace-nowrap" disabled={savingPassword || !password}>
            {t('Save password')}
          </button>
        </span>
      </form>
    </div>
  )
}
