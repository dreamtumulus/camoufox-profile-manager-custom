'use client'

import { useCallback, useState } from 'react'

import { Badge, ErrorNote, FLOW_STEPS, PageHeader, Section, buttonClass, primaryClass, useInterval } from '@/components/automation-ui'
import { automationAPI, type ReadyCheck, type SuiteOverview } from '@/lib/automation-api'

// Which readiness checks each step of the flow depends on.
const STEP_NEEDS: Record<string, ReadyCheck['step'][]> = {
  team: ['register', 'pay', 'sso'],
  rotate: ['onboard'],
  monitor: ['onboard'],
}
const NEED_TITLES: Record<ReadyCheck['step'], string> = {
  register: '注册和登录',
  pay: '母号付款',
  sso: '配置 SSO',
  onboard: '成员上架',
  monitor: '监控告警',
}

export default function OverviewPage() {
  const [view, setView] = useState<SuiteOverview | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      setView(await automationAPI.overview())
      setError(null)
    } catch (loadError) {
      setError(String(loadError))
    }
  }, [])

  useInterval(load, 5000)

  async function engineAction(action: 'start' | 'restart') {
    setBusy(true)
    setError(null)
    try {
      await (action === 'start' ? automationAPI.startEngine() : automationAPI.restartEngine())
      await load()
    } catch (engineError) {
      setError(String(engineError))
    } finally {
      setBusy(false)
    }
  }

  const checks = view?.checks ?? []
  const missing = (steps: ReadyCheck['step'][]) => checks.filter(check => steps.includes(check.step) && !check.ok && !check.optional)
  const running = Boolean(view?.engine.running)
  const teams = view?.teams ?? []
  const counts: Record<string, string> = {
    team: `母号 ${view?.mothers.registered ?? 0} 个已注册${view?.mothers.failed ? `、${view.mothers.failed} 个注册失败` : ''}；队伍 ${teams.length} 个，${teams.filter(team => team.complete).length} 个做完`,
    rotate: `正在轮换 ${teams.filter(team => team.rotate === 'running').length} 队`,
    monitor: `已上架的队 ${teams.filter(team => team.progress?.find(step => step.key === 'onboard')?.done).length} 个`,
  }

  return (
    <div className="p-6">
      <PageHeader
        title="总览"
        subtitle="整条线：开队（注册母号 → 付款 → SSO → 成员进队 → 上架）→ 轮换 → 监控。这里看缺什么、每一队做到哪了。"
        actions={
          <>
            <Badge ok={view ? running : null}>{view ? (running ? `引擎运行中 :${view.engine.port}` : '引擎没在运行') : '读取中'}</Badge>
            {view && !running && <button type="button" className={primaryClass} onClick={() => engineAction('start')} disabled={busy}>启动引擎</button>}
            {view && running && <button type="button" className={buttonClass} onClick={() => engineAction('restart')} disabled={busy}>重启引擎</button>}
          </>
        }
      />

      <ErrorNote message={error} />
      {view?.engine.error && <ErrorNote message={`引擎：${view.engine.error}`} />}

      <div className="mb-4 grid gap-3 md:grid-cols-3">
        {FLOW_STEPS.map((step, index) => {
          const lacks = missing(STEP_NEEDS[step.key])
          return (
            <div key={step.key} className="flex flex-col gap-2 rounded-md border border-line p-3">
              <div className="flex items-center gap-2">
                <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-signal text-[12px] font-semibold text-white">{index + 1}</span>
                <span className="text-[14px] font-medium">{step.title}</span>
              </div>
              <div className="text-[12px] text-ink-dim">{step.hint}</div>
              <div className="text-[12px] text-ink-faint">{counts[step.key]}</div>
              <div className="min-h-[38px] text-[12px]">
                {!view ? null : lacks.length === 0 ? (
                  <span className="text-emerald-400">配置齐了，可以做</span>
                ) : (
                  <span className="text-amber-300">
                    还缺：
                    {lacks.map((check, position) => (
                      <span key={check.key}>
                        {position > 0 && '、'}
                        <a className="underline decoration-dotted underline-offset-2 hover:text-ink" href={check.href}>{check.label}</a>
                      </span>
                    ))}
                  </span>
                )}
              </div>
              <a className={`${buttonClass} mt-auto text-center`} href={step.href}>打开</a>
            </div>
          )
        })}
      </div>

      <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_400px]">
        <Section title={`队伍（${teams.length}）`} hint="每一队按顺序做五步；点「接着做」回到开队页，从缺的那一段继续。">
          <div className="overflow-x-auto">
            <table className="w-full text-[12px]">
              <thead className="text-left text-ink-dim">
                <tr>
                  <th className="py-1.5 pr-3 font-normal">队伍</th>
                  <th className="py-1.5 pr-3 font-normal">母号</th>
                  <th className="py-1.5 pr-3 font-normal">进度</th>
                  <th className="py-1.5 pr-3 font-normal">轮换</th>
                  <th className="py-1.5 font-normal" />
                </tr>
              </thead>
              <tbody>
                {teams.map(team => (
                  <tr key={team.domain} className="border-t border-line align-top">
                    <td className="py-2 pr-3 font-mono">{team.domain}</td>
                    <td className="py-2 pr-3 font-mono text-ink-dim">{team.admin || '—'}</td>
                    <td className="py-2 pr-3">
                      <div className="flex flex-wrap gap-1.5">
                        {(team.progress ?? []).map(step => (
                          <span
                            key={step.key}
                            title={step.detail}
                            className={`rounded border px-1.5 py-0.5 text-[11px] ${step.done ? 'border-emerald-500/40 text-emerald-400' : 'border-line text-ink-faint'}`}
                          >
                            {step.done ? '✓' : '·'} {step.label}
                          </span>
                        ))}
                      </div>
                      <div className="mt-1 text-[11px] text-ink-faint">{team.state || '—'}</div>
                    </td>
                    <td className="py-2 pr-3 text-ink-dim">{team.rotate === 'running' ? '轮换中' : team.rotate || '没开'}</td>
                    <td className="py-2 text-right">
                      <a className="whitespace-nowrap text-signal hover:underline" href={`/team/?domain=${encodeURIComponent(team.domain)}&admin=${encodeURIComponent(team.admin || '')}`}>
                        {team.complete ? '查看' : '接着做'}
                      </a>
                    </td>
                  </tr>
                ))}
                {teams.length === 0 && (
                  <tr><td colSpan={5} className="py-6 text-center text-ink-faint">还没有队伍。到「① 开队」填母号邮箱开第一队。</td></tr>
                )}
              </tbody>
            </table>
          </div>
        </Section>

        <Section title="准备情况" hint="流程用到的配置。缺的点进去补；带「可选」的不影响流程。">
          <div className="flex flex-col gap-3">
            {(Object.keys(NEED_TITLES) as ReadyCheck['step'][]).map(step => {
              const items = checks.filter(check => check.step === step)
              if (!items.length) return null
              return (
                <div key={step}>
                  <div className="mb-1 text-[11.5px] text-ink-faint">{NEED_TITLES[step]}</div>
                  <div className="flex flex-col">
                    {items.map(check => (
                      <a key={check.key} href={check.href} className="flex items-start gap-2 rounded px-1.5 py-1 text-[12px] hover:bg-raised/60">
                        <span className={`mt-px w-3 shrink-0 ${check.ok ? 'text-emerald-400' : check.optional ? 'text-ink-faint' : 'text-amber-300'}`}>{check.ok ? '✓' : check.optional ? '·' : '!'}</span>
                        <span className="min-w-0 flex-1">
                          <span className="text-ink">{check.label}</span>
                          {check.optional && <span className="ml-1 text-[11px] text-ink-faint">可选</span>}
                          <span className="block truncate text-[11.5px] text-ink-faint" title={check.detail}>{check.detail}</span>
                        </span>
                      </a>
                    ))}
                  </div>
                </div>
              )
            })}
            {!view && <div className="text-[12px] text-ink-faint">读取中…</div>}
          </div>
        </Section>
      </div>
    </div>
  )
}
