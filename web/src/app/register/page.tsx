'use client'

import { useCallback, useState } from 'react'

import { ErrorNote, Field, LogPane, Note, PageHeader, StatusPill, buttonClass, inputClass, primaryClass, useInterval } from '@/components/automation-ui'
import { automationAPI, parseEmailList, type GlobalStatus, type IdentityView, type SuiteStatus } from '@/lib/automation-api'

export default function RegisterMothersPage() {
  const [status, setStatus] = useState<SuiteStatus | null>(null)
  const [emails, setEmails] = useState('')
  const [proxy, setProxy] = useState('')
  const [captcha, setCaptcha] = useState<'browser' | 'nocaptcha'>('nocaptcha')
  const [concurrency, setConcurrency] = useState(2)
  const [group, setGroup] = useState('母号')
  const [job, setJob] = useState<GlobalStatus | null>(null)
  const [identities, setIdentities] = useState<IdentityView[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const current = await automationAPI.status()
      setStatus(current)
      if (!current.engine.running) {
        try {
          await automationAPI.startEngine()
        } catch (startError) {
          setError(String(startError))
        }
      }
      const [nextJob, list] = await Promise.all([automationAPI.globalStatus('register_mothers'), automationAPI.identities()])
      setJob(nextJob)
      setIdentities(list)
    } catch (loadError) {
      setError(String(loadError))
    }
  }, [])

  useInterval(load, 4000)

  async function start() {
    const list = parseEmailList(emails)
    if (!list.length) {
      setError('先粘贴邮箱列表')
      return
    }
    setBusy(true)
    setError(null)
    try {
      const started = await automationAPI.registerMothers({ emails: list, proxy_template: proxy, captcha, concurrency, group })
      setJob(started)
    } catch (startError) {
      setError(String(startError))
    } finally {
      setBusy(false)
    }
  }

  async function stop() {
    setBusy(true)
    try {
      await automationAPI.cancelGlobal('register_mothers')
    } catch (stopError) {
      setError(String(stopError))
    } finally {
      setBusy(false)
    }
  }

  const parsed = parseEmailList(emails)
  const mothers = identities.filter(item => (item.note || '').startsWith('母号') || (item.group || '') === group)
  const done = mothers.filter(item => (item.note || '').startsWith('母号·已注册')).length
  const failed = mothers.filter(item => (item.note || '').startsWith('母号·注册失败')).length

  return (
    <div className="p-6">
      <PageHeader
        title="自动注册母号"
        subtitle="粘贴我的邮箱 → 一邮箱一个固定指纹配置 → 跑 claude.ai 注册 → 标成母号。引擎状态会显示在下面。"
        actions={
          <>
            <span className="text-[12px] text-ink-dim">引擎：{status?.engine.running ? `运行中 :${status.engine.port}` : '未运行'}</span>
            <StatusPill state={job?.state} />
            {job?.state === 'running' ? (
              <button type="button" className={buttonClass} onClick={stop} disabled={busy}>停止</button>
            ) : (
              <button type="button" className={primaryClass} onClick={start} disabled={busy || parsed.length === 0}>
                开始注册（{parsed.length}）
              </button>
            )}
          </>
        }
      />

      <ErrorNote message={error} />

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_360px]">
        <div className="flex flex-col gap-3">
          <Field label="邮箱列表（一行一个）" hint="已经有配置的直接复用；注册成功的下次跑会跳过，只重试失败的。">
            <textarea className={`${inputClass} h-[220px] font-mono`} value={emails} onChange={event => setEmails(event.target.value)} placeholder={'user1@yourdomain.com\nuser2@yourdomain.com'} spellCheck={false} />
          </Field>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <Field label="同时注册几个">
              <input type="number" min={1} max={6} className={inputClass} value={concurrency} onChange={event => setConcurrency(Number(event.target.value) || 1)} />
            </Field>
            <Field label="分组">
              <input className={inputClass} value={group} onChange={event => setGroup(event.target.value)} />
            </Field>
            <Field label="hCaptcha">
              <select className={inputClass} value={captcha} onChange={event => setCaptcha(event.target.value as 'browser' | 'nocaptcha')}>
                <option value="nocaptcha">打码平台（0.1 元/次）</option>
                <option value="browser">浏览器自己出码（免费）</option>
              </select>
            </Field>
            <Field label="代理模板">
              <input className={inputClass} value={proxy} onChange={event => setProxy(event.target.value)} placeholder="socks5://user:pass@host:port" />
            </Field>
          </div>

          <div className="flex items-center gap-4 text-[12px] text-ink-dim">
            <span>母号 {mothers.length}</span>
            <span className="text-emerald-400">已注册 {done}</span>
            <span className="text-red-400">失败 {failed}</span>
            {job?.message && <span className="truncate">{job.message}</span>}
          </div>
          <LogPane lines={job?.log ?? []} empty="还没有开始过" />

          <div className="overflow-hidden rounded-md border border-line">
            <table className="w-full text-[12px]">
              <thead className="bg-raised/60 text-left text-ink-dim">
                <tr>
                  <th className="px-3 py-2">邮箱</th>
                  <th className="px-3 py-2">分组</th>
                  <th className="px-3 py-2">备注</th>
                  <th className="px-3 py-2">代理</th>
                </tr>
              </thead>
              <tbody>
                {mothers.slice(0, 200).map(item => (
                  <tr key={item.name} className="border-t border-line">
                    <td className="px-3 py-1.5 font-mono">{item.email || item.name}</td>
                    <td className="px-3 py-1.5">{item.group || '—'}</td>
                    <td className="px-3 py-1.5">{item.note || '—'}</td>
                    <td className="px-3 py-1.5 font-mono text-ink-faint">{item.proxy_display || '本机'}</td>
                  </tr>
                ))}
                {mothers.length === 0 && (
                  <tr><td colSpan={4} className="px-3 py-6 text-center text-ink-faint">还没有母号</td></tr>
                )}
              </tbody>
            </table>
          </div>
        </div>

        <div className="flex flex-col gap-3">
          <Note>
            <div className="font-medium text-ink">注册流程用到什么</div>
            <ul className="mt-2 list-disc space-y-1 pl-4">
              <li>取信：设置 → 邮箱（默认 {status?.mail.base_url || '—'}）</li>
              <li>hCaptcha：勾打码平台要在设置里填 NoCaptcha token</li>
              <li>代理：模板里带 {'{rand}'} 或 sessID-数字 时每条配置换一个出口</li>
              <li>注册成功的号在列表里可以直接当「开team车」的管理员</li>
            </ul>
          </Note>
          <Note>
            引擎目录：<span className="break-all font-mono text-[11.5px]">{status?.engine.root || '—'}</span>
          </Note>
        </div>
      </div>
    </div>
  )
}
