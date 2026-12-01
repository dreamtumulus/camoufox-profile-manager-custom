'use client'

import { useEffect, useState } from 'react'
import { Check, Minus, Settings as SettingsIcon, TriangleAlert } from 'lucide-react'

import { useI18n } from '@/components/i18n-provider'
import type { Translator } from '@/lib/i18n'
import { SyncSettings } from '@/components/sync-settings'
import { BrowserSetup } from '@/components/browser-setup'
import { UpdateSettings } from '@/components/recovery-settings'
import { EmptyState } from '@/components/empty-state'
import { useToast } from '@/components/toast'
import {
  getApiKey,
  setApiKey,
  systemAPI,
  type SystemConfig,
  type SystemStatus,
} from '@/lib/api'

function formatUptime(seconds: number, t: Translator): string {
  if (seconds < 60) return t('{count}s', { count: seconds })
  if (seconds < 3600) return t('{count}m', { count: Math.floor(seconds / 60) })
  if (seconds < 86400) return t('{hours}h {minutes}m', { hours: Math.floor(seconds / 3600), minutes: Math.floor((seconds % 3600) / 60) })
  return t('{days}d {hours}h', { days: Math.floor(seconds / 86400), hours: Math.floor((seconds % 86400) / 3600) })
}

export default function SettingsPage() {
  const { t } = useI18n()
  const [config, setConfig] = useState<SystemConfig | null>(null)
  const [status, setStatus] = useState<SystemStatus | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [key, setKey] = useState('')
  const [switching, setSwitching] = useState(false)
  const [savingLevel, setSavingLevel] = useState(false)
  const [authentikPassword, setAuthentikPassword] = useState('')
  const [savingAuthentik, setSavingAuthentik] = useState(false)
  const toast = useToast()

  useEffect(() => {
    // The key lives in localStorage, which does not exist when this page is
    // prerendered into the static export, so it can only be read after mount.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setKey(getApiKey())
    async function load() {
      try {
        setConfig(await systemAPI.config())
        setStatus(await systemAPI.status().catch(() => null))
      } catch (err) {
        setError(String(err instanceof Error ? err.message : err))
      }
    }
    load()
  }, [])

  function saveKey(event: React.FormEvent) {
    event.preventDefault()
    setApiKey(key.trim())
    toast(
      'ok',
      key.trim() ? t('API key saved') : t('API key cleared'),
      t('Stored in this browser only, and sent as X-API-Key.'),
    )
  }

  async function saveAuthentikPassword(event: React.FormEvent) {
    event.preventDefault()
    if (savingAuthentik || !authentikPassword) return
    setSavingAuthentik(true)
    try {
      const saved = await systemAPI.setRpaAuthentikPassword(authentikPassword)
      setConfig((current) => current && { ...current, rpa_authentik_password_saved: saved.saved })
      setAuthentikPassword('')
      toast('ok', t('Authentik password saved'), t('Used the next time a just-opened login page goes to Authentik.'))
    } catch (err) {
      toast('error', t('Could not save the Authentik password'), err instanceof Error ? t(err.message) : String(err))
    } finally {
      setSavingAuthentik(false)
    }
  }

  async function switchAutomation(enabled: boolean) {
    if (switching) return
    setSwitching(true)
    try {
      const saved = await systemAPI.setAutomation(enabled)
      setConfig((current) => current && { ...current, automation_enabled: saved.enabled, automation_locked: saved.locked })
      toast('ok', saved.enabled ? t('Automation turned on') : t('Automation turned off'), t('Applies to browsers opened from now on.'))
    } catch {
      toast('error', t('Could not change automation'), t('Reload the page and try again.'))
    } finally {
      setSwitching(false)
    }
  }

  async function chooseHumanLevel(level: string) {
    if (savingLevel || level === config?.human_level) return
    setSavingLevel(true)
    try {
      const saved = await systemAPI.setHumanLevel(level as 'off' | 'basic' | 'realistic')
      setConfig((current) => current && { ...current, human_level: saved.level })
      toast('ok', t('Human level saved'), t('Applies to the next sign-in or onboarding.'))
    } catch {
      toast('error', t('Could not save the human level'), t('Reload the page and try again.'))
    } finally {
      setSavingLevel(false)
    }
  }

  return (
    <>
      <header className="sticky top-0 z-20 flex h-[52px] items-center gap-3 border-b border-line bg-canvas/85 px-5 backdrop-blur">
        <h1 className="text-[14px] font-semibold">{t('Settings')}</h1>
      </header>

      {error ? (
        <EmptyState icon={<SettingsIcon size={18} />} title={t('Cannot reach the API')} body={error} />
      ) : !config ? (
        <p className="px-5 py-8 text-ink-faint">{t('Loading…')}</p>
      ) : (
        <div className="mx-auto flex max-w-[760px] flex-col gap-6 px-5 py-6">
          <BrowserSetup />
          <UpdateSettings />
          <SyncSettings />

          <Group
            title={t('Automation')}
            note={t('One switch for everything the app does inside a browser on its own. Schedules and workflows you set up yourself are not affected.')}
          >
            <div className="flex gap-4 px-4 py-2.5">
              <span id="automation-switch-label" className="w-[150px] shrink-0 text-ink-dim">{t('Master switch')}</span>
              <span className="flex flex-1 items-start gap-3">
                <button
                  type="button"
                  role="switch"
                  aria-checked={config.automation_enabled === true}
                  aria-labelledby="automation-switch-label"
                  aria-describedby="automation-switch-help"
                  disabled={switching || config.automation_locked === true}
                  onClick={() => switchAutomation(config.automation_enabled !== true)}
                  className={`relative mt-0.5 h-5 w-9 shrink-0 rounded-full border transition-colors disabled:cursor-not-allowed disabled:opacity-60 ${config.automation_enabled ? 'border-signal bg-signal' : 'border-line bg-canvas'}`}
                >
                  <span aria-hidden className={`absolute top-0.5 h-3.5 w-3.5 rounded-full transition-all ${config.automation_enabled ? 'left-[18px] bg-white' : 'left-0.5 bg-ink-faint'}`} />
                </button>
                <span id="automation-switch-help" className="flex flex-col gap-1">
                  <span className={config.automation_enabled ? '' : 'text-ink-dim'}>
                    {config.automation_enabled
                      ? t("On. A browser opened with Run enters the profile's email address on the start page and presses its SSO button.")
                      : t('Off. A browser opened with Run is left alone: nothing is entered or pressed for you.')}
                  </span>
                  {config.automation_locked && <span className="text-ink-faint">{t('Set by CPM_AUTOMATION_ENABLED in the environment. Change it there and restart.')}</span>}
                </span>
              </span>
            </div>
            <div className="flex gap-4 border-t border-line px-4 py-2.5">
              <label htmlFor="human-level" className="w-[150px] shrink-0 text-ink-dim">{t('Human level')}</label>
              <span className="flex flex-1 flex-col gap-1">
                <select
                  id="human-level"
                  className="field max-w-[240px]"
                  value={config.human_level ?? 'basic'}
                  disabled={savingLevel}
                  onChange={(event) => chooseHumanLevel(event.target.value)}
                  data-testid="human-level-select"
                >
                  <option value="off">{t('Off (fastest, least human-like)')}</option>
                  <option value="basic">{t('Basic')}</option>
                  <option value="realistic">{t('Realistic')}</option>
                </select>
                <span className="text-ink-faint">{t('How the automation moves and types inside a page. Applies to the next sign-in or onboarding.')}</span>
              </span>
            </div>
          </Group>

          <Group
            title={t('RPA automatic onboarding')}
            note={t('The shared Authentik password used after Claude’s SSO button when automation is on.')}
          >
            <form onSubmit={saveAuthentikPassword} className="flex flex-col gap-2 px-4 py-2.5" data-testid="authentik-password-form">
              <label htmlFor="authentik-password" className="text-ink-dim">{t('Authentik password')}</label>
              <span className="flex flex-1 gap-2">
                <input
                  id="authentik-password"
                  type="password"
                  className="field"
                  value={authentikPassword}
                  onChange={(event) => setAuthentikPassword(event.target.value)}
                  placeholder={config.rpa_authentik_password_saved ? t('Saved; enter a new one to replace it') : t('Not saved yet')}
                  autoComplete="new-password"
                />
                <button type="submit" className="btn btn-default shrink-0" disabled={savingAuthentik || !authentikPassword}>
                  {t('Save password')}
                </button>
              </span>
              <span className="text-[11px] text-ink-faint" data-testid="authentik-password-status">
                {config.rpa_authentik_password_saved ? t('Saved') : t('Not saved')} ·{' '}
                {t('Kept in this installation’s settings, not encrypted, and never returned by the API.')}
              </span>
            </form>
          </Group>

          {/* Security first: these two decide whether this instance is safe to expose. */}
          <Group
            title={t('Security')}
            note={t('Configured with environment variables; restart to apply changes.')}
          >
            <Toggle
              on={config.encryption_enabled}
              label={t('Proxy password encryption')}
              onText={t('Passwords are encrypted at rest with CPM_SECRET_KEY.')}
              offText={t('Passwords are stored as plain text. Set CPM_SECRET_KEY to encrypt them.')}
              warnWhenOff
            />
            <Toggle
              on={config.user_auth_enabled}
              label={t('User accounts')}
              onText={t('Login is required. Manage accounts with: camoufox-pm user')}
              offText={t('No user accounts. Create one with: camoufox-pm user add <name>')}
              warnWhenOff={config.host !== '127.0.0.1' && !config.api_key_set}
            />
            <Toggle
              on={config.api_key_set}
              label={t('API key')}
              onText={t('Requests must send a matching X-API-Key header.')}
              offText={
                config.user_auth_enabled
                  ? t('No API key is set. Machine clients have no way in; humans log in.')
                  : t('No API key is set. Anyone who can reach this port can use the API.')
              }
              warnWhenOff={config.host !== '127.0.0.1' && !config.user_auth_enabled}
            />
            {config.api_key_set && (
              <form onSubmit={saveKey} className="flex items-start gap-4 px-4 py-2.5">
                <span className="w-[150px] shrink-0 text-ink-dim">{t("This browser's key")}</span>
                <span className="flex flex-1 gap-2">
                  <input
                    type="password"
                    className="field font-mono"
                    value={key}
                    onChange={(event) => setKey(event.target.value)}
                    placeholder={t('Paste CPM_API_KEY to keep using this UI')}
                    aria-label={t('API key for this browser')}
                    autoComplete="off"
                  />
                  <button type="submit" className="btn btn-default shrink-0">
                    {t('Save')}
                  </button>
                </span>
              </form>
            )}
            <Row label={t('Bound to')}>
              <span className="font-mono">
                {config.host}:{config.port}
              </span>
              {config.host !== '127.0.0.1' && (
                <span className="ml-2 text-danger">{t('reachable beyond this machine')}</span>
              )}
            </Row>
          </Group>

          <Group title={t('Instance')}>
            <Row label={t('Version')}>
              <span className="font-mono">{config.version}</span>
            </Row>
            <Row label={t('Uptime')}>
              <span className="font-mono">{formatUptime(config.uptime_seconds, t)}</span>
            </Row>
            <Row label={t('Database')}>
              <span className="break-all font-mono text-ink-dim">{config.database_path}</span>
            </Row>
          </Group>

          {status && (
            <Group title={t('Usage')}>
              <Row label={t('Profiles')}>
                <span className="font-mono">{status.total_profiles}</span>
              </Row>
              <Row label={t('Groups')}>
                <span className="font-mono">{status.total_groups}</span>
              </Row>
              <Row label={t('Running browsers')}>
                <span className="font-mono">{status.running_browsers}</span>
              </Row>
              <Row label={t('Memory / disk')}>
                <span className="font-mono text-ink-dim">
                  {Math.round(status.memory_usage)}% / {Math.round(status.disk_usage)}%
                </span>
              </Row>
            </Group>
          )}
        </div>
      )}
    </>
  )
}

function Group({
  title,
  note,
  children,
}: {
  title: string
  note?: string
  children: React.ReactNode
}) {
  return (
    <section>
      <h2 className="mb-0.5 text-[11px] font-semibold uppercase tracking-[0.08em] text-ink-faint">
        {title}
      </h2>
      {note && <p className="mb-2 text-ink-faint">{note}</p>}
      <div className="panel divide-y divide-line">{children}</div>
    </section>
  )
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-baseline gap-4 px-4 py-2.5">
      <span className="w-[150px] shrink-0 text-ink-dim">{label}</span>
      <span className="flex-1">{children}</span>
    </div>
  )
}

function Toggle({
  on,
  label,
  onText,
  offText,
  warnWhenOff = false,
}: {
  on: boolean
  label: string
  onText: string
  offText: string
  warnWhenOff?: boolean
}) {
  const warn = !on && warnWhenOff
  return (
    <div className="flex gap-4 px-4 py-2.5">
      <span className="w-[150px] shrink-0 text-ink-dim">{label}</span>
      <span className="flex flex-1 items-start gap-2">
        {on ? (
          <Check size={14} className="mt-0.5 shrink-0 text-ok" />
        ) : warn ? (
          <TriangleAlert size={14} className="mt-0.5 shrink-0 text-danger" />
        ) : (
          <Minus size={14} className="mt-0.5 shrink-0 text-ink-faint" />
        )}
        <span className={warn ? 'text-danger' : on ? '' : 'text-ink-dim'}>
          {on ? onText : offText}
        </span>
      </span>
    </div>
  )
}
