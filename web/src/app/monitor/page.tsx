'use client'

import { useCallback, useState } from 'react'

import { ErrorNote, Field, Note, PageHeader, buttonClass, inputClass, primaryClass, useInterval } from '@/components/automation-ui'
import { automationAPI, type MonitorRow } from '@/lib/automation-api'

const LEVELS: Record<string, { label: string; tone: string }> = {
  ok: { label: '正常', tone: 'text-emerald-400' },
  warn: { label: '注意', tone: 'text-amber-400' },
  bad: { label: '异常', tone: 'text-red-400' },
  off: { label: '离线', tone: 'text-ink-faint' },
}

export default function PlatformMonitorPage() {
  const [rows, setRows] = useState<MonitorRow[]>([])
  const [counts, setCounts] = useState<Record<string, number>>({})
  const [checkedAt, setCheckedAt] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [telegram, setTelegram] = useState('')
  const [settingsLoaded, setSettingsLoaded] = useState(false)

  const load = useCallback(async () => {
    try {
      const view = await automationAPI.monitor()
      setRows(view.rows)
      setCounts(view.counts)
      setCheckedAt(view.checked_at)
      setError(null)
    } catch (loadError) {
      setError(String(loadError))
    }
  }, [])

  useInterval(load, 30000)

  async function refreshPlatforms() {
    setBusy(true)
    try {
      await load()
    } finally {
      setBusy(false)
    }
  }

  async function loadSettings() {
    try {
      const current = await automationAPI.settings()
      setTelegram(JSON.stringify({ enabled: current.telegram.enabled, chat_id: current.telegram.chat_id, has_token: Boolean(current.telegram.bot_token) }))
      setSettingsLoaded(true)
    } catch (loadError) {
      setError(String(loadError))
    }
  }

  async function testTelegram() {
    setBusy(true)
    try {
      const result = await automationAPI.telegramTest()
      setError(result.ok ? null : `Telegram 返回失败：${JSON.stringify(result.result)}`)
    } catch (testError) {
      setError(String(testError))
    } finally {
      setBusy(false)
    }
  }

  const active = rows.filter(row => !row.archived)

  return (
    <div className="p-6">
      <PageHeader
        title="平台监控"
        subtitle={`已上架平台的账号状态、5h/7d 用量、金额。上次检查：${checkedAt || '—'}`}
        actions={
          <>
            <button type="button" className={buttonClass} onClick={refreshPlatforms} disabled={busy}>刷新</button>
            <button type="button" className={buttonClass} onClick={loadSettings} disabled={busy}>{settingsLoaded ? '重新读取告警设置' : '告警设置'}</button>
            <button type="button" className={primaryClass} onClick={testTelegram} disabled={busy}>发测试消息</button>
          </>
        }
      />

      <ErrorNote message={error} />

      <div className="mb-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
        {(['ok', 'warn', 'bad', 'off'] as const).map(level => (
          <div key={level} className="rounded-md border border-line bg-surface px-3 py-2">
            <div className="text-[11.5px] text-ink-faint">{LEVELS[level].label}</div>
            <div className={`text-[20px] font-semibold ${LEVELS[level].tone}`}>{counts[level] ?? 0}</div>
          </div>
        ))}
      </div>

      {settingsLoaded && (
        <Note>
          <div className="mb-1 font-medium text-ink">告警设置（Telegram）</div>
          <div className="font-mono text-[11.5px] break-all">{telegram}</div>
          <div className="mt-2">要改 token / chat id 去「套件设置 → 告警」。</div>
        </Note>
      )}

      <div className="mt-4 overflow-hidden rounded-md border border-line">
        <table className="w-full text-[12px]">
          <thead className="bg-raised/60 text-left text-ink-dim">
            <tr>
              <th className="px-3 py-2">邮箱</th>
              <th className="px-3 py-2">平台</th>
              <th className="px-3 py-2">状态</th>
              <th className="px-3 py-2">5h</th>
              <th className="px-3 py-2">7d</th>
              <th className="px-3 py-2">金额</th>
              <th className="px-3 py-2">说明</th>
            </tr>
          </thead>
          <tbody>
            {active.map((row, index) => (
              <tr key={`${row.email}-${row.platform}-${row.account_id}-${index}`} className="border-t border-line">
                <td className="px-3 py-1.5 font-mono">{row.email}</td>
                <td className="px-3 py-1.5">{row.platform}{row.tag ? ` · ${row.tag}` : ''}</td>
                <td className={`px-3 py-1.5 ${LEVELS[row.level]?.tone || ''}`}>{row.label || LEVELS[row.level]?.label || row.level}</td>
                <td className="px-3 py-1.5 tabular-nums">{row.five == null ? '—' : `${Math.round(row.five)}%`}</td>
                <td className="px-3 py-1.5 tabular-nums">{row.week == null ? '—' : `${Math.round(row.week)}%`}</td>
                <td className="px-3 py-1.5 text-ink-dim">{formatMoney(row.money)}</td>
                <td className="max-w-[380px] truncate px-3 py-1.5 text-ink-faint" title={row.detail}>{row.detail || '—'}</td>
              </tr>
            ))}
            {active.length === 0 && (
              <tr><td colSpan={7} className="px-3 py-8 text-center text-ink-faint">还没有上架账号（开 team 时勾上架平台）</td></tr>
            )}
          </tbody>
        </table>
      </div>

      <div className="mt-3 grid gap-3 lg:grid-cols-2">
        <Note>
          <div className="font-medium text-ink">告警怎么发</div>
          <p className="mt-1">状态从正常变异常（ok/warn → bad/off）时推送一次；托盘常驻轮询开启后，关掉窗口也会继续查。Telegram 只推变化，不刷屏。</p>
        </Note>
        <Note>
          <div className="font-medium text-ink">重新登录</div>
          <p className="mt-1">平台状态里标了「可重新登录」的号，用平台的 relogin 脚本处理（下一步接进这一页的按钮）。</p>
        </Note>
      </div>
    </div>
  )
}

function formatMoney(money?: string): string {
  if (!money) return '—'
  try {
    const items = JSON.parse(money) as [string, string][]
    return items.map(([label, value]) => `${label} ${value}`).join(' · ') || '—'
  } catch {
    return '—'
  }
}
