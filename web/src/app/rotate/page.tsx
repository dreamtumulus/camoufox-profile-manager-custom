'use client'

import { useCallback, useEffect, useState } from 'react'

import { ErrorNote, Field, LogPane, Note, PageHeader, StatusPill, buttonClass, inputClass, primaryClass, useInterval } from '@/components/automation-ui'
import { automationAPI, type GlobalStatus, type TeamSummary } from '@/lib/automation-api'

const PLATFORMS = [
  { key: 'ccmax_s1', label: 'ccmax S1' },
  { key: 'suphive', label: 'suphive' },
  { key: 'ccgateways', label: 'ccgateways' },
  { key: 'distill5', label: 'D5 (distill5)' },
]

export default function TeamRotationPage() {
  const [teams, setTeams] = useState<TeamSummary[]>([])
  const [instances, setInstances] = useState<GlobalStatus[]>([])
  const [domain, setDomain] = useState('')
  const [interval, setInterval] = useState(20)
  const [threshold, setThreshold] = useState(98)
  const [maxMembers, setMaxMembers] = useState(7)
  const [adminLast, setAdminLast] = useState(true)
  const [platforms, setPlatforms] = useState<string[]>(['ccmax_s1'])
  const [dryRun, setDryRun] = useState(false)
  const [afk, setAfk] = useState(false)
  const [selected, setSelected] = useState<GlobalStatus | null>(null)
  const [logText, setLogText] = useState('')
  const [offset, setOffset] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const [nextTeams, nextInstances] = await Promise.all([automationAPI.teams(), automationAPI.instances('team_rotate')])
      setTeams(nextTeams)
      setInstances(nextInstances)
      if (!selected && nextInstances.length) setSelected(nextInstances[0])
      if (selected) {
        const fresh = nextInstances.find(item => (item.instance || '') === (selected.instance || ''))
        if (fresh) setSelected(fresh)
      }
    } catch (loadError) {
      setError(String(loadError))
    }
  }, [selected])

  useInterval(load, 4000)

  const running = instances.filter(item => item.state === 'running')
  const current = selected || running[0] || null

  useEffect(() => {
    if (!current?.instance) return
    let cancelled = false
    automationAPI
      .globalLog('team_rotate', current.instance, offset)
      .then(chunk => {
        if (cancelled) return
        if (chunk.text) setLogText(previous => (previous + chunk.text).slice(-40000))
        if (typeof chunk.offset === 'number') setOffset(chunk.offset)
      })
      .catch(() => undefined)
    return () => { cancelled = true }
  }, [current?.instance, offset])

  useEffect(() => {
    setLogText('')
    setOffset(0)
  }, [current?.instance])

  async function start() {
    if (!domain) {
      setError('先选一队')
      return
    }
    setBusy(true)
    setError(null)
    try {
      await automationAPI.startRotate({
        domain,
        interval,
        threshold,
        max_members: maxMembers,
        admin_last: adminLast,
        platforms,
        dry_run: dryRun,
        afk,
      })
      await load()
    } catch (startError) {
      setError(String(startError))
    } finally {
      setBusy(false)
    }
  }

  async function stop() {
    if (!current?.instance) return
    setBusy(true)
    try {
      await automationAPI.stopRotate(current.instance)
      await load()
    } catch (stopError) {
      setError(String(stopError))
    } finally {
      setBusy(false)
    }
  }

  const logLines = logText ? logText.split('\n').slice(-400) : (current?.log ?? [])

  return (
    <div className="p-6">
      <PageHeader
        title="团队轮换"
        subtitle="按平台用量踢人换人：SSO 进人 → 上架 → 5h/7d 超过阈值踢出 → 新人顶上；收尾时不踢。"
        actions={
          <>
            <StatusPill state={current?.state} />
            {current?.state === 'running' ? (
              <button type="button" className={buttonClass} onClick={stop} disabled={busy}>停止这一队</button>
            ) : (
              <button type="button" className={primaryClass} onClick={start} disabled={busy}>启动轮换</button>
            )}
          </>
        }
      />

      <ErrorNote message={error} />

      <div className="grid gap-4 lg:grid-cols-[340px_minmax(0,1fr)]">
        <div className="flex flex-col gap-3">
          <div className="overflow-hidden rounded-md border border-line">
            <div className="border-b border-line bg-raised/60 px-3 py-2 text-[12px] text-ink-dim">队伍（点一队看详情）</div>
            <div className="max-h-[280px] overflow-auto">
              {teams.map(team => (
                <button
                  key={team.domain}
                  type="button"
                  onClick={() => { setDomain(team.domain); setSelected(instances.find(item => item.instance === team.domain) || null) }}
                  className={`flex w-full flex-col gap-0.5 border-b border-line px-3 py-2 text-left last:border-0 hover:bg-raised/50 ${domain === team.domain ? 'bg-raised' : ''}`}
                >
                  <span className="font-mono text-[12px]">{team.domain}</span>
                  <span className="text-[11px] text-ink-faint">
                    {team.state || '—'} · {team.members.length} 人 · {team.sso?.ok ? 'SSO' : team.join_mode || '未配 SSO'}
                  </span>
                </button>
              ))}
              {teams.length === 0 && <div className="px-3 py-6 text-center text-[12px] text-ink-faint">还没有队伍</div>}
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <Field label="多久查一次（秒）">
              <input type="number" min={10} className={inputClass} value={interval} onChange={event => setInterval(Number(event.target.value) || 20)} />
            </Field>
            <Field label="用量超过 % 踢出">
              <input type="number" min={1} max={100} className={inputClass} value={threshold} onChange={event => setThreshold(Number(event.target.value) || 98)} />
            </Field>
            <Field label="最多补几个新人">
              <input type="number" min={0} className={inputClass} value={maxMembers} onChange={event => setMaxMembers(Number(event.target.value) || 0)} />
            </Field>
            <Field label="没有成员时管理员顶上">
              <select className={inputClass} value={adminLast ? 'yes' : 'no'} onChange={event => setAdminLast(event.target.value === 'yes')}>
                <option value="yes">是</option>
                <option value="no">否</option>
              </select>
            </Field>
            <Field label="只查看">
              <select className={inputClass} value={dryRun ? 'yes' : 'no'} onChange={event => setDryRun(event.target.value === 'yes')}>
                <option value="no">否</option>
                <option value="yes">是</option>
              </select>
            </Field>
            <Field label="挂机（一队接一队）">
              <select className={inputClass} value={afk ? 'yes' : 'no'} onChange={event => setAfk(event.target.value === 'yes')}>
                <option value="no">关</option>
                <option value="yes">开</option>
              </select>
            </Field>
          </div>

          <div className="flex flex-wrap gap-3 text-[12.5px]">
            {PLATFORMS.map(item => (
              <label key={item.key} className="flex items-center gap-1.5">
                <input type="checkbox" checked={platforms.includes(item.key)} onChange={event => setPlatforms(current => event.target.checked ? [...current, item.key] : current.filter(key => key !== item.key))} />
                {item.label}
              </label>
            ))}
          </div>

          <Note>用量只从勾选的上架平台读；一个都没勾不能启动。</Note>
        </div>

        <div className="flex min-w-0 flex-col gap-3">
          <div className="overflow-hidden rounded-md border border-line">
            <div className="flex items-center justify-between border-b border-line bg-raised/60 px-3 py-2 text-[12px] text-ink-dim">
              <span>轮换实例 {instances.length}</span>
              <span>{current?.instance || '—'}</span>
            </div>
            <div className="max-h-[200px] overflow-auto">
              {instances.map(item => (
                <button
                  key={`${item.instance}-${item.id}`}
                  type="button"
                  onClick={() => setSelected(item)}
                  className="flex w-full items-center justify-between border-b border-line px-3 py-2 text-left last:border-0 hover:bg-raised/50"
                >
                  <span className="font-mono text-[12px]">{item.instance || item.script}</span>
                  <span className="flex items-center gap-2 text-[11px] text-ink-faint">
                    <StatusPill state={item.state} />
                    <span className="max-w-[280px] truncate">{item.message}</span>
                  </span>
                </button>
              ))}
              {instances.length === 0 && <div className="px-3 py-6 text-center text-[12px] text-ink-faint">没有在跑或跑完的实例</div>}
            </div>
          </div>

          {current && (
            <div className="grid grid-cols-2 gap-2 text-[12px] text-ink-dim sm:grid-cols-4">
              <div>队伍 <b className="text-ink">{current.instance || '—'}</b></div>
              <div>状态 <b className="text-ink">{current.state}</b></div>
              <div>进度 <b className="text-ink">{String((current.params?.threshold as number) ?? '—')}%</b></div>
              <div className="truncate">消息 <b className="text-ink">{current.message}</b></div>
            </div>
          )}

          <LogPane lines={logLines} empty="选一个实例看日志" />
        </div>
      </div>
    </div>
  )
}
