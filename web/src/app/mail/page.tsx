'use client'

import { useCallback, useState } from 'react'

import { ErrorNote, Field, Note, PageHeader, buttonClass, inputClass, primaryClass, useInterval } from '@/components/automation-ui'
import { automationAPI, type MailDomain, type SuiteSettings } from '@/lib/automation-api'

export default function MailboxPage() {
  const [inboxEmail, setInboxEmail] = useState('')
  const [messages, setMessages] = useState<Record<string, unknown>[]>([])
  const [latest, setLatest] = useState<Record<string, unknown> | null>(null)
  const [domains, setDomains] = useState<MailDomain[]>([])
  const [configured, setConfigured] = useState(false)
  const [newDomain, setNewDomain] = useState('')
  const [settings, setSettings] = useState<SuiteSettings | null>(null)
  const [mailBase, setMailBase] = useState('')
  const [mailKey, setMailKey] = useState('')
  const [cfToken, setCfToken] = useState('')
  const [cfAccount, setCfAccount] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const [domainView, current] = await Promise.all([automationAPI.mailDomains(), automationAPI.settings()])
      setDomains(domainView.domains)
      setConfigured(domainView.configured)
      setSettings(current)
      if (!mailBase) setMailBase(current.mail.base_url)
      if (!cfAccount) setCfAccount(current.mail.cf_account)
    } catch (loadError) {
      setError(String(loadError))
    }
  }, [mailBase, cfAccount])

  useInterval(load, 15000)

  async function lookup() {
    if (!inboxEmail.includes('@')) {
      setError('填一个收件地址')
      return
    }
    setBusy(true)
    setError(null)
    try {
      const [test, inbox] = await Promise.all([automationAPI.mailTest(inboxEmail, 0), automationAPI.mailInbox(inboxEmail, 20)])
      setLatest(test.latest)
      setMessages(inbox)
    } catch (lookupError) {
      setError(String(lookupError))
    } finally {
      setBusy(false)
    }
  }

  async function addDomain() {
    if (!newDomain.includes('.')) {
      setError('域名格式不对')
      return
    }
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      await automationAPI.addMailDomain(newDomain.trim())
      setNewDomain('')
      setNotice('已开启 Email Routing 并把 catch-all 指到 worker')
      await load()
    } catch (addError) {
      setError(String(addError))
    } finally {
      setBusy(false)
    }
  }

  async function disableDomain(name: string) {
    setBusy(true)
    try {
      await automationAPI.disableMailDomain(name)
      await load()
    } catch (disableError) {
      setError(String(disableError))
    } finally {
      setBusy(false)
    }
  }

  async function saveMail() {
    setBusy(true)
    setError(null)
    try {
      await automationAPI.saveSettings({
        mail_base_url: mailBase,
        mail_api_key: mailKey || undefined,
        cf_token: cfToken || undefined,
        cf_account: cfAccount || undefined,
      })
      setMailKey('')
      setCfToken('')
      setNotice('邮箱设置已保存')
      await load()
    } catch (saveError) {
      setError(String(saveError))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="p-6">
      <PageHeader
        title="邮箱"
        subtitle="自建域名 catch-all 收信：域名池一键开 Email Routing，验证码和 magic link 从 worker 的 API 取。"
        actions={<button type="button" className={buttonClass} onClick={() => automationAPI.refreshMailDomains().then(load)} disabled={busy}>刷新域名状态</button>}
      />

      <ErrorNote message={error} />
      {notice && <Note>{notice}</Note>}

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <div className="flex flex-col gap-3">
          <div className="rounded-md border border-line p-3">
            <div className="mb-2 text-[13px] font-medium">收件箱</div>
            <div className="flex gap-2">
              <input className={`${inputClass} flex-1`} placeholder="someone@yourdomain.com" value={inboxEmail} onChange={event => setInboxEmail(event.target.value)} />
              <button type="button" className={primaryClass} onClick={lookup} disabled={busy}>查询</button>
            </div>
            {latest && (
              <div className="mt-3 rounded border border-line bg-raised/40 p-2 text-[12px]">
                <div className="font-medium">{String(latest.subject || '(无主题)')}</div>
                <div className="text-ink-faint">{String(latest.from || '')} · {String(latest.received_at || '')}</div>
                <div className="mt-1 font-mono text-[11.5px] break-all text-ink-dim">
                  {(latest.links as string[] | undefined)?.slice(0, 3).map(link => <div key={link}>{link}</div>)}
                </div>
              </div>
            )}
            <div className="mt-3 max-h-[300px] overflow-auto">
              {messages.map(message => (
                <div key={String(message.id)} className="border-b border-line py-2 text-[12px] last:border-0">
                  <div className="truncate font-medium">{String(message.subject || '(无主题)')}</div>
                  <div className="text-[11px] text-ink-faint">{String(message.from || '')} · {String(message.received_at || '')}</div>
                </div>
              ))}
              {messages.length === 0 && <div className="py-4 text-center text-[12px] text-ink-faint">还没有邮件</div>}
            </div>
          </div>

          <div className="rounded-md border border-line p-3">
            <div className="mb-2 text-[13px] font-medium">邮箱服务设置</div>
            <div className="grid gap-2">
              <Field label="API 地址"><input className={inputClass} value={mailBase} onChange={event => setMailBase(event.target.value)} /></Field>
              <Field label="API Key（可选，wait 请求不需要）"><input className={inputClass} value={mailKey} onChange={event => setMailKey(event.target.value)} placeholder={settings?.mail.api_key || '未设置'} /></Field>
              <Field label="Worker 名字"><input className={inputClass} value={settings?.mail.worker || ''} readOnly /></Field>
              <Field label="Cloudflare Token（加域名用）"><input className={inputClass} value={cfToken} onChange={event => setCfToken(event.target.value)} placeholder={settings?.mail.cf_token || '未设置'} /></Field>
              <Field label="Cloudflare Account ID"><input className={inputClass} value={cfAccount} onChange={event => setCfAccount(event.target.value)} /></Field>
              <div><button type="button" className={primaryClass} onClick={saveMail} disabled={busy}>保存</button></div>
            </div>
          </div>
        </div>

        <div className="flex flex-col gap-3">
          <div className="rounded-md border border-line p-3">
            <div className="mb-2 flex items-center justify-between text-[13px] font-medium">
              <span>域名池（{domains.length}）</span>
              <span className="text-[11.5px] text-ink-faint">{configured ? 'Cloudflare 已配置' : '缺 Cloudflare token'}</span>
            </div>
            <div className="flex gap-2">
              <input className={`${inputClass} flex-1`} placeholder="example.com" value={newDomain} onChange={event => setNewDomain(event.target.value)} />
              <button type="button" className={primaryClass} onClick={addDomain} disabled={busy}>加入并开启</button>
            </div>
            <div className="mt-3 max-h-[360px] overflow-auto">
              <table className="w-full text-[12px]">
                <thead className="text-left text-ink-dim"><tr><th className="py-1">域名</th><th>状态</th><th>worker</th><th /></tr></thead>
                <tbody>
                  {domains.map(domain => (
                    <tr key={domain.name} className="border-t border-line">
                      <td className="py-1.5 font-mono">{domain.name}</td>
                      <td className={domain.status === 'ok' ? 'text-emerald-400' : domain.status === 'error' ? 'text-red-400' : 'text-ink-dim'} title={domain.detail}>{domain.status}</td>
                      <td className="text-ink-faint">{domain.worker || '—'}</td>
                      <td className="text-right"><button type="button" className="text-[11.5px] text-ink-dim hover:text-red-400" onClick={() => disableDomain(domain.name)} disabled={busy}>停用</button></td>
                    </tr>
                  ))}
                  {domains.length === 0 && <tr><td colSpan={4} className="py-6 text-center text-ink-faint">还没有域名</td></tr>}
                </tbody>
              </table>
            </div>
          </div>

          <Note>
            <div className="font-medium text-ink">域名池怎么用</div>
            <ul className="mt-1 list-disc space-y-1 pl-4">
              <li>加进来的域名会写进 <span className="font-mono">config/domains.txt</span>，注册随机选域名时直接用。</li>
              <li>开 Email Routing 会改这个域名的 MX；生产邮箱别加。</li>
              <li>停用只是把 catch-all 关掉，MX 不动。</li>
            </ul>
          </Note>
        </div>
      </div>
    </div>
  )
}
