'use client'

import { useCallback, useState } from 'react'

import { ErrorNote, Field, Note, PageHeader, buttonClass, inputClass, primaryClass, useInterval } from '@/components/automation-ui'
import { automationAPI, type SuiteSettings } from '@/lib/automation-api'

interface PlatformDraft {
  name: string
  type: string
  base_url: string
  email: string
  password: string
  proxy: string
  poll_seconds: string
}

const emptyDraft: PlatformDraft = { name: '', type: '', base_url: '', email: '', password: '', proxy: '', poll_seconds: '60' }

export default function SuiteSettingsPage() {
  const [settings, setSettings] = useState<SuiteSettings | null>(null)
  const [domainsText, setDomainsText] = useState('')
  const [nocaptcha, setNocaptcha] = useState('')
  const [mailUrl, setMailUrl] = useState('')
  const [subdomainUrl, setSubdomainUrl] = useState('')
  const [subdomainToken, setSubdomainToken] = useState('')
  const [billing, setBilling] = useState({
    name: '',
    country: 'US',
    address_line1: '',
    address_line2: '',
    city: '',
    state: '',
    postal_code: '',
  })
  const [botToken, setBotToken] = useState('')
  const [chatId, setChatId] = useState('')
  const [telegramOn, setTelegramOn] = useState(false)
  const [monitorInterval, setMonitorInterval] = useState(120)
  const [draft, setDraft] = useState<PlatformDraft>(emptyDraft)
  const [cards, setCards] = useState<Record<string, unknown>[]>([])
  const [cardText, setCardText] = useState('')
  const [cardLabel, setCardLabel] = useState('')
  const [proxyText, setProxyText] = useState('')
  const [poolText, setPoolText] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const [current, cardView, pool] = await Promise.all([
        automationAPI.settings(),
        automationAPI.cards().catch(() => ({ cards: [], fallback: '' })),
        automationAPI.memberProxies().catch(() => ({})),
      ])
      setSettings(current)
      setDomainsText(current.domains_text)
      setNocaptcha(current.secrets.nocaptcha?.user_token || '')
      setMailUrl(current.secrets.mailbox?.url || '')
      setSubdomainUrl(current.secrets.proxy_subdomain?.url || '')
      setSubdomainToken(current.secrets.proxy_subdomain?.token || '')
      const saved = current.secrets.team_billing || {}
      setBilling(currentBilling => ({
        name: saved.name || currentBilling.name,
        country: saved.country || currentBilling.country || 'US',
        address_line1: saved.address_line1 || currentBilling.address_line1,
        address_line2: saved.address_line2 || currentBilling.address_line2,
        city: saved.city || currentBilling.city,
        state: saved.state || currentBilling.state,
        postal_code: saved.postal_code || currentBilling.postal_code,
      }))
      setTelegramOn(current.telegram.enabled)
      setChatId(current.telegram.chat_id || '')
      setMonitorInterval(current.monitor.interval_seconds)
      setCards(cardView.cards)
      const text = (pool as Record<string, unknown>).text
      if (typeof text === 'string' && !poolText) setPoolText(text)
    } catch (loadError) {
      setError(String(loadError))
    }
  }, [poolText])

  useInterval(load, 20000)

  async function saveAll() {
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      await automationAPI.saveSettings({
        domains_text: domainsText,
        telegram_enabled: telegramOn,
        telegram_chat_id: chatId,
        telegram_bot_token: botToken || undefined,
        monitor_interval_seconds: monitorInterval,
        secrets: {
          nocaptcha: nocaptcha ? { user_token: nocaptcha } : {},
          mailbox: mailUrl ? { url: mailUrl } : {},
          proxy_subdomain: {
            ...(subdomainUrl ? { url: subdomainUrl } : {}),
            ...(subdomainToken ? { token: subdomainToken } : {}),
          },
          ...(billing.name
            ? {
                team_billing: {
                  name: billing.name,
                  country: billing.country,
                  address_line1: billing.address_line1,
                  address_line2: billing.address_line2,
                  city: billing.city,
                  state: billing.state,
                  postal_code: billing.postal_code,
                },
              }
            : {}),
        },
      })
      setBotToken('')
      setNotice('已保存')
      await load()
    } catch (saveError) {
      setError(String(saveError))
    } finally {
      setBusy(false)
    }
  }

  async function savePlatform() {
    if (!draft.name.trim()) {
      setError('平台名字不能空')
      return
    }
    setBusy(true)
    setError(null)
    try {
      await automationAPI.saveSettings({
        platforms: [
          {
            name: draft.name.trim(),
            values: {
              ...(draft.type ? { type: draft.type } : {}),
              ...(draft.base_url ? { base_url: draft.base_url } : {}),
              ...(draft.email ? { email: draft.email } : {}),
              ...(draft.password ? { password: draft.password } : {}),
              ...(draft.proxy ? { proxy: draft.proxy } : {}),
              ...(draft.poll_seconds ? { poll_seconds: draft.poll_seconds } : {}),
              enabled: 'true',
            },
          },
        ],
      })
      setDraft(emptyDraft)
      setNotice('平台账号已保存')
      await load()
    } catch (saveError) {
      setError(String(saveError))
    } finally {
      setBusy(false)
    }
  }

  async function removePlatform(name: string) {
    setBusy(true)
    try {
      await automationAPI.saveSettings({ remove_platforms: [name] })
      await load()
    } catch (removeError) {
      setError(String(removeError))
    } finally {
      setBusy(false)
    }
  }

  async function addCards() {
    if (!cardText.trim()) return
    setBusy(true)
    try {
      await automationAPI.addCard({ action: 'add_many', text: cardText, label: cardLabel })
      setCardText('')
      setNotice('卡已加入卡库（只显示末 4 位）')
      await load()
    } catch (cardError) {
      setError(String(cardError))
    } finally {
      setBusy(false)
    }
  }

  async function addProxy() {
    if (!proxyText.trim()) return
    setBusy(true)
    try {
      await automationAPI.memberProxyAction({ action: 'add', text: proxyText })
      setProxyText('')
      setNotice('成员代理已加入池子')
      await load()
    } catch (proxyError) {
      setError(String(proxyError))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="p-6">
      <PageHeader
        title="套件设置"
        subtitle="平台账号、打码、取信、域名池、卡库、成员代理、告警。改完对下一次流程生效。"
        actions={<button type="button" className={primaryClass} onClick={saveAll} disabled={busy}>保存基础设置</button>}
      />

      <ErrorNote message={error} />
      {notice && <Note>{notice}</Note>}

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <section className="rounded-md border border-line p-3">
          <h2 className="mb-2 text-[13px] font-medium">平台账号（上架 / 用量 / 监控）</h2>
          <div className="max-h-[220px] overflow-auto">
            <table className="w-full text-[12px]">
              <thead className="text-left text-ink-dim"><tr><th className="py-1">名字</th><th>类型</th><th>地址</th><th>账号</th><th /></tr></thead>
              <tbody>
                {(settings?.platforms || []).map(platform => (
                  <tr key={platform.name} className="border-t border-line">
                    <td className="py-1.5 font-mono">{platform.name}</td>
                    <td>{platform.values.type || platform.name}</td>
                    <td className="max-w-[180px] truncate" title={platform.values.base_url}>{platform.values.base_url || '—'}</td>
                    <td className="max-w-[160px] truncate">{platform.values.email || '—'}</td>
                    <td className="text-right"><button type="button" className="text-[11.5px] text-ink-dim hover:text-red-400" onClick={() => removePlatform(platform.name)} disabled={busy}>删</button></td>
                  </tr>
                ))}
                {(settings?.platforms || []).length === 0 && <tr><td colSpan={5} className="py-4 text-center text-ink-faint">还没有平台账号</td></tr>}
              </tbody>
            </table>
          </div>
          <div className="mt-3 grid gap-2 sm:grid-cols-2">
            <Field label="名字（如 ccmax）"><input className={inputClass} value={draft.name} onChange={event => setDraft({ ...draft, name: event.target.value })} /></Field>
            <Field label="类型（不填就用名字）"><input className={inputClass} value={draft.type} onChange={event => setDraft({ ...draft, type: event.target.value })} /></Field>
            <Field label="接口地址"><input className={inputClass} value={draft.base_url} onChange={event => setDraft({ ...draft, base_url: event.target.value })} placeholder="https://www.ccmax.club" /></Field>
            <Field label="平台账号"><input className={inputClass} value={draft.email} onChange={event => setDraft({ ...draft, email: event.target.value })} /></Field>
            <Field label="密码"><input type="password" className={inputClass} value={draft.password} onChange={event => setDraft({ ...draft, password: event.target.value })} /></Field>
            <Field label="代理（可空）"><input className={inputClass} value={draft.proxy} onChange={event => setDraft({ ...draft, proxy: event.target.value })} /></Field>
          </div>
          <div className="mt-2"><button type="button" className={buttonClass} onClick={savePlatform} disabled={busy}>保存平台账号</button></div>
        </section>

        <section className="rounded-md border border-line p-3">
          <h2 className="mb-2 text-[13px] font-medium">打码 / 取信 / 子域名</h2>
          <div className="grid gap-2">
            <Field label="NoCaptcha token（hCaptcha 打码）" hint="留空 = 不打码；已设置会显示成 …末4位">
              <input className={inputClass} value={nocaptcha} onChange={event => setNocaptcha(event.target.value)} placeholder={settings?.secrets.nocaptcha?.user_token || '未设置'} />
            </Field>
            <Field label="取信接口（可选，覆盖默认）"><input className={inputClass} value={mailUrl} onChange={event => setMailUrl(event.target.value)} placeholder="https://mailbox.example.com/api/v1/mailbox/{email}/latest" /></Field>
            <Field label="子域名接口地址（上架用）"><input className={inputClass} value={subdomainUrl} onChange={event => setSubdomainUrl(event.target.value)} placeholder={settings?.secrets.proxy_subdomain?.url || '未设置'} /></Field>
            <Field label="子域名程序令牌"><input className={inputClass} value={subdomainToken} onChange={event => setSubdomainToken(event.target.value)} placeholder={settings?.secrets.proxy_subdomain?.token || '未设置'} /></Field>
          </div>

          <h2 className="mb-2 mt-4 text-[13px] font-medium">订阅账单地址（[team_billing]）</h2>
          <div className="grid gap-2 sm:grid-cols-2">
            <Field label="姓名"><input className={inputClass} value={billing.name} onChange={event => setBilling({ ...billing, name: event.target.value })} /></Field>
            <Field label="国家（两位代码）"><input className={inputClass} value={billing.country} onChange={event => setBilling({ ...billing, country: event.target.value })} /></Field>
            <Field label="地址第一行"><input className={inputClass} value={billing.address_line1} onChange={event => setBilling({ ...billing, address_line1: event.target.value })} /></Field>
            <Field label="地址第二行（可空）"><input className={inputClass} value={billing.address_line2} onChange={event => setBilling({ ...billing, address_line2: event.target.value })} /></Field>
            <Field label="城市"><input className={inputClass} value={billing.city} onChange={event => setBilling({ ...billing, city: event.target.value })} /></Field>
            <Field label="州"><input className={inputClass} value={billing.state} onChange={event => setBilling({ ...billing, state: event.target.value })} /></Field>
            <Field label="邮编"><input className={inputClass} value={billing.postal_code} onChange={event => setBilling({ ...billing, postal_code: event.target.value })} /></Field>
          </div>

          <h2 className="mb-2 mt-4 text-[13px] font-medium">告警</h2>
          <div className="grid gap-2 sm:grid-cols-2">
            <Field label="Telegram 推送">
              <select className={inputClass} value={telegramOn ? 'yes' : 'no'} onChange={event => setTelegramOn(event.target.value === 'yes')}>
                <option value="no">关</option>
                <option value="yes">开</option>
              </select>
            </Field>
            <Field label="检查间隔（秒）">
              <input type="number" min={30} className={inputClass} value={monitorInterval} onChange={event => setMonitorInterval(Number(event.target.value) || 120)} />
            </Field>
            <Field label="Bot token" hint="只写不回显；留空 = 不改">
              <input className={inputClass} value={botToken} onChange={event => setBotToken(event.target.value)} placeholder={settings?.telegram.bot_token || '未设置'} />
            </Field>
            <Field label="Chat ID"><input className={inputClass} value={chatId} onChange={event => setChatId(event.target.value)} /></Field>
          </div>
        </section>

        <section className="rounded-md border border-line p-3">
          <h2 className="mb-2 text-[13px] font-medium">注册用的域名池（config/domains.txt）</h2>
          <textarea className={`${inputClass} h-[160px] font-mono`} value={domainsText} onChange={event => setDomainsText(event.target.value)} spellCheck={false} />
          <p className="mt-1 text-[11.5px] text-ink-faint">一行一个。自动注册随机选域名、开 team 随机补身份都用它；邮箱页加域名会自动写进来。</p>
        </section>

        <section className="rounded-md border border-line p-3">
          <h2 className="mb-2 text-[13px] font-medium">卡库（开 team 订阅用）</h2>
          <div className="max-h-[160px] overflow-auto text-[12px]">
            {cards.map((card, index) => (
              <div key={String(card.id || index)} className="flex items-center justify-between border-b border-line py-1 last:border-0">
                <span>{String(card.label || '卡')} ···· {String(card.last4 || '')}</span>
                <span className="text-ink-faint">{String(card.balance ?? '')}</span>
              </div>
            ))}
            {cards.length === 0 && <div className="py-3 text-center text-ink-faint">卡库是空的，付款会退回 secrets.ini 的 [team_billing]</div>}
          </div>
          <div className="mt-2 grid gap-2">
            <Field label="批量加卡（一行一张：卡号｜MM/YY｜CVC）">
              <textarea className={`${inputClass} h-[80px] font-mono`} value={cardText} onChange={event => setCardText(event.target.value)} spellCheck={false} />
            </Field>
            <div className="flex gap-2">
              <input className={`${inputClass} flex-1`} placeholder="标签（可空）" value={cardLabel} onChange={event => setCardLabel(event.target.value)} />
              <button type="button" className={buttonClass} onClick={addCards} disabled={busy}>加卡</button>
            </div>
          </div>
        </section>

        <section className="rounded-md border border-line p-3">
          <h2 className="mb-2 text-[13px] font-medium">成员代理池（一队一条）</h2>
          <textarea className={`${inputClass} h-[110px] font-mono`} value={poolText} onChange={event => setPoolText(event.target.value)} spellCheck={false} readOnly />
          <div className="mt-2 grid gap-2">
            <Field label="加代理（一行一条）">
              <textarea className={`${inputClass} h-[80px] font-mono`} value={proxyText} onChange={event => setProxyText(event.target.value)} spellCheck={false} />
            </Field>
            <div><button type="button" className={buttonClass} onClick={addProxy} disabled={busy}>加入池子</button></div>
          </div>
        </section>

        <section className="rounded-md border border-line p-3">
          <h2 className="mb-2 text-[13px] font-medium">引擎</h2>
          <div className="text-[12px] text-ink-dim">
            <div>目录：<span className="break-all font-mono text-[11.5px]">{settings?.engine_root || '—'}</span></div>
            <div className="mt-1">日志：<span className="font-mono text-[11.5px]">{settings?.engine_root}/logs/engine.log</span></div>
            <div className="mt-1">改动脚本或配置后，重启引擎生效（下面的按钮）。</div>
          </div>
          <div className="mt-2 flex gap-2">
            <button type="button" className={buttonClass} onClick={() => automationAPI.restartEngine()} disabled={busy}>重启引擎</button>
          </div>
        </section>
      </div>
    </div>
  )
}
