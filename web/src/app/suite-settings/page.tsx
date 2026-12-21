'use client'

import { useCallback, useState } from 'react'

import { Badge, ErrorNote, Field, Note, PageHeader, Section, buttonClass, inputClass, primaryClass, useInterval } from '@/components/automation-ui'
import { automationAPI, type ReadyCheck, type SuiteSettings } from '@/lib/automation-api'

// Platform types the engine has a driver for (automation/engine/platforms). The first five are the ones the
// team page can onboard members to, and it looks for them under the same name ([platform.<name>], ccmax S1 → ccmax);
// the rest have a driver but no checkbox there.
const PLATFORM_TYPES = [
  { type: 'ccmax', label: 'ccmax（S1 · 开队页可勾）', url: 'https://www.ccmax.club' },
  { type: 'suphive', label: 'suphive（开队页可勾）', url: '' },
  { type: 'ccgateways', label: 'ccgateways（开队页可勾）', url: '' },
  { type: 'distill5', label: 'D5 / distill5（开队页可勾）', url: '' },
  { type: 'tmdapi', label: 'tmdapi（开队页可勾）', url: 'https://tmdapi.com' },
  { type: 'ccmax2', label: 'ccmax2', url: '' },
  { type: 'aka', label: 'aka', url: '' },
  { type: 'citywind', label: 'citywind', url: '' },
  { type: 'f2', label: 'f2', url: '' },
  { type: 'luban', label: 'luban', url: '' },
  { type: 'p8098', label: 'p8098', url: '' },
  { type: 'ccone', label: 'ccone', url: '' },
]

interface PlatformDraft {
  name: string
  type: string
  base_url: string
  email: string
  password: string
  proxy: string
}

interface CardRow {
  id: string
  label: string
  last4: string
  exp: string
  enabled: boolean
  expired: boolean
  balance: number | null
  problem: string
  today: number
  daily_max: number
}

interface PoolRow {
  id: string
  shown: string
  enabled: boolean
  note: string
}

const emptyDraft: PlatformDraft = { name: 'ccmax', type: 'ccmax', base_url: 'https://www.ccmax.club', email: '', password: '', proxy: '' }
const emptyBilling = { name: '', country: 'US', address_line1: '', address_line2: '', city: '', state: '', postal_code: '' }
const JUMPS = [
  { id: 'login', title: '注册和登录' },
  { id: 'pay', title: '母号付款' },
  { id: 'sso', title: 'SSO' },
  { id: 'platforms', title: '成员上架' },
  { id: 'monitor', title: '监控告警' },
  { id: 'engine', title: '引擎' },
]

/** Input for a value the server only returns masked ("…abcd"): typing replaces it, leaving it empty keeps it. */
function SecretInput({ saved, value, onChange, placeholder }: { saved?: string; value: string; onChange: (value: string) => void; placeholder?: string }) {
  return (
    <input
      type="password"
      autoComplete="new-password"
      className={inputClass}
      value={value}
      onChange={event => onChange(event.target.value)}
      placeholder={saved ? `${saved.startsWith('…') ? `已设置 ${saved}` : '已设置'}，留空 = 不改` : placeholder || '未设置'}
    />
  )
}

export default function SuiteSettingsPage() {
  const [settings, setSettings] = useState<SuiteSettings | null>(null)
  const [checks, setChecks] = useState<ReadyCheck[]>([])
  const [loaded, setLoaded] = useState(false)
  // 注册和登录
  const [nocaptcha, setNocaptcha] = useState('')
  const [mailUrl, setMailUrl] = useState('')
  const [domainsText, setDomainsText] = useState('')
  // 付款
  const [billing, setBilling] = useState(emptyBilling)
  const [cards, setCards] = useState<CardRow[]>([])
  const [fallbackCard, setFallbackCard] = useState('')
  const [cardText, setCardText] = useState('')
  const [cardLabel, setCardLabel] = useState('')
  const [cardBalance, setCardBalance] = useState('')
  const [consoleCard, setConsoleCard] = useState({ card_number: '', card_exp: '', card_cvc: '' })
  // SSO
  const [idpBase, setIdpBase] = useState('')
  const [idpToken, setIdpToken] = useState('')
  const [idpPassword, setIdpPassword] = useState('')
  const [idpServer, setIdpServer] = useState('')
  const [cfToken, setCfToken] = useState('')
  // 上架
  const [draft, setDraft] = useState<PlatformDraft>(emptyDraft)
  const [subdomainUrl, setSubdomainUrl] = useState('')
  const [subdomainToken, setSubdomainToken] = useState('')
  const [pool, setPool] = useState<PoolRow[]>([])
  const [proxyText, setProxyText] = useState('')
  // 告警
  const [botToken, setBotToken] = useState('')
  const [chatId, setChatId] = useState('')
  const [telegramOn, setTelegramOn] = useState(false)
  const [monitorInterval, setMonitorInterval] = useState(120)

  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  /** Lists and status refresh on a timer; form fields are filled once (and after a save) so typing is never overwritten. */
  const load = useCallback(async (fillForms = false) => {
    try {
      const [current, cardView, poolView, overview] = await Promise.all([
        automationAPI.settings(),
        automationAPI.cards().catch(() => ({ cards: [], fallback: '' })),
        automationAPI.memberProxies().catch(() => ({})),
        automationAPI.overview().catch(() => null),
      ])
      setSettings(current)
      setCards(cardView.cards as unknown as CardRow[])
      setFallbackCard(cardView.fallback || '')
      setPool(((poolView as Record<string, unknown>).pool as PoolRow[] | undefined) ?? [])
      if (overview) setChecks(overview.checks)
      if (fillForms || !loaded) {
        const secrets = current.secrets
        setMailUrl(secrets.mailbox?.url || '')
        setDomainsText(current.domains_text)
        setBilling({ ...emptyBilling, ...Object.fromEntries(Object.keys(emptyBilling).map(key => [key, secrets.team_billing?.[key] || (key === 'country' ? 'US' : '')])) })
        setIdpBase(secrets.authentik?.base || '')
        setIdpServer(secrets.authentik?.server_ip || '')
        setSubdomainUrl(secrets.proxy_subdomain?.url || '')
        setTelegramOn(current.telegram.enabled)
        setChatId(current.telegram.chat_id || '')
        setMonitorInterval(current.monitor.interval_seconds)
        setLoaded(true)
      }
    } catch (loadError) {
      setError(String(loadError))
    }
  }, [loaded])

  useInterval(load, 15000)

  async function act(work: () => Promise<unknown>, done: string) {
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      await work()
      setNotice(done)
      await load(true)
    } catch (workError) {
      setError(String(workError))
    } finally {
      setBusy(false)
    }
  }

  /** Only the keys that have a value: an empty field never wipes what is saved. */
  function filled(values: Record<string, string>) {
    return Object.fromEntries(Object.entries(values).filter(([, value]) => value.trim() !== '').map(([key, value]) => [key, value.trim()]))
  }

  const saveLogin = () => act(async () => {
    await automationAPI.saveSettings({ domains_text: domainsText, secrets: { nocaptcha: filled({ user_token: nocaptcha }), mailbox: filled({ url: mailUrl }) } })
    setNocaptcha('')
  }, '注册和登录的配置已保存')

  const saveBilling = () => {
    const missing = (['name', 'country', 'address_line1', 'city', 'state', 'postal_code'] as const).filter(key => !billing[key].trim())
    if (missing.length) {
      setError('账单地址没填全：姓名、国家、地址第一行、城市、州、邮编都要填')
      return
    }
    void act(() => automationAPI.saveSettings({ secrets: { team_billing: filled(billing) } }), '账单地址已保存')
  }

  const addCards = () => {
    if (!cardText.trim()) return
    void act(async () => {
      await automationAPI.addCard({ action: 'add_many', text: cardText, label: cardLabel, ...(cardBalance.trim() ? { balance: Number(cardBalance) } : {}) })
      setCardText('')
    }, '卡已加入卡库（只显示末 4 位）')
  }

  const saveConsoleCard = () => act(async () => {
    await automationAPI.saveSettings({ secrets: { console_billing: filled(consoleCard) } })
    setConsoleCard({ card_number: '', card_exp: '', card_cvc: '' })
  }, 'Console 的卡已保存')

  const saveSso = () => act(async () => {
    await automationAPI.saveSettings({
      secrets: {
        authentik: filled({ base: idpBase, token: idpToken, default_password: idpPassword, server_ip: idpServer }),
        cloudflare: filled({ token: cfToken }),
      },
    })
    setIdpToken('')
    setIdpPassword('')
    setCfToken('')
  }, 'SSO 配置已保存')

  const savePlatform = () => {
    if (!draft.name.trim()) {
      setError('平台名字不能空')
      return
    }
    void act(async () => {
      await automationAPI.saveSettings({
        platforms: [{ name: draft.name.trim(), values: { ...filled({ type: draft.type, base_url: draft.base_url, email: draft.email, password: draft.password, proxy: draft.proxy }), poll_seconds: '60', enabled: 'true' } }],
      })
      setDraft(emptyDraft)
    }, '平台账号已保存')
  }

  const saveOnboard = () => act(async () => {
    await automationAPI.saveSettings({ secrets: { proxy_subdomain: filled({ url: subdomainUrl, token: subdomainToken }) } })
    setSubdomainToken('')
  }, '子域名接口已保存')

  const addProxy = () => {
    if (!proxyText.trim()) return
    void act(async () => {
      await automationAPI.memberProxyAction({ action: 'add', text: proxyText })
      setProxyText('')
    }, '成员代理已加入池子')
  }

  const saveMonitor = () => act(async () => {
    await automationAPI.saveSettings({ telegram_enabled: telegramOn, telegram_chat_id: chatId, telegram_bot_token: botToken || undefined, monitor_interval_seconds: monitorInterval })
    setBotToken('')
  }, '告警设置已保存')

  const secrets = settings?.secrets ?? {}
  const stepBadge = (step: ReadyCheck['step']) => {
    const items = checks.filter(check => check.step === step && !check.optional)
    if (!items.length) return null
    const lacking = items.filter(check => !check.ok)
    return <Badge ok={lacking.length === 0}>{lacking.length === 0 ? '齐了' : `还缺：${lacking.map(check => check.label).join('、')}`}</Badge>
  }
  const platformNames = (settings?.platforms || []).map(platform => platform.name)

  return (
    <div className="p-6">
      <PageHeader
        title="流程配置"
        subtitle="按流程的先后排：注册登录 → 母号付款 → SSO → 成员上架 → 监控。每一块各自保存，改完对下一次运行生效。"
        actions={
          <div className="flex flex-wrap items-center gap-1 text-[12px]">
            {JUMPS.map(jump => <a key={jump.id} className={buttonClass} href={`#${jump.id}`}>{jump.title}</a>)}
          </div>
        }
      />

      <ErrorNote message={error} />
      {notice && <div className="mb-3"><Note>{notice}</Note></div>}

      <div className="flex flex-col gap-4">
        <Section id="login" title="1 · 注册和登录" badge={stepBadge('register')} hint="注册母号、母号和成员登录都要收 magic link、过 hCaptcha。">
          <div className="grid gap-3 lg:grid-cols-2">
            <div className="flex flex-col gap-3">
              <Field label="打码平台 NoCaptcha token" hint="不填 = 浏览器自己出码，登录验证那一步几乎必弹选图题、基本过不了">
                <SecretInput saved={secrets.nocaptcha?.user_token} value={nocaptcha} onChange={setNocaptcha} />
              </Field>
              <Field label="取信接口" hint="默认用本套件的邮件服务；域名和收件箱在「邮箱」页管理">
                <input className={inputClass} value={mailUrl} onChange={event => setMailUrl(event.target.value)} placeholder="https://mailbox.example.com/api/v1/mailbox/{email}/latest" spellCheck={false} />
              </Field>
            </div>
            <Field label="注册用的域名池（一行一个）" hint="自动补身份时从这里随机选域名；在「邮箱」页加域名会自动写进来">
              <textarea className={`${inputClass} h-[118px] font-mono`} value={domainsText} onChange={event => setDomainsText(event.target.value)} spellCheck={false} />
            </Field>
          </div>
          <div className="mt-3"><button type="button" className={primaryClass} onClick={saveLogin} disabled={busy}>保存</button></div>
        </Section>

        <Section id="pay" title="2 · 母号付款" badge={stepBadge('pay')} hint="母号建 Team 订阅时填的账单地址和卡。卡按下面的顺序取第一张能用的，被拒付自动换下一张。">
          <div className="grid gap-4 lg:grid-cols-2">
            <div>
              <div className="mb-2 text-[12.5px] text-ink">订阅账单地址</div>
              <div className="grid gap-2 sm:grid-cols-2">
                <Field label="姓名"><input className={inputClass} value={billing.name} onChange={event => setBilling({ ...billing, name: event.target.value })} /></Field>
                <Field label="国家（两位代码）"><input className={inputClass} value={billing.country} onChange={event => setBilling({ ...billing, country: event.target.value.toUpperCase() })} maxLength={2} /></Field>
                <Field label="地址第一行"><input className={inputClass} value={billing.address_line1} onChange={event => setBilling({ ...billing, address_line1: event.target.value })} /></Field>
                <Field label="地址第二行（可空）"><input className={inputClass} value={billing.address_line2} onChange={event => setBilling({ ...billing, address_line2: event.target.value })} /></Field>
                <Field label="城市"><input className={inputClass} value={billing.city} onChange={event => setBilling({ ...billing, city: event.target.value })} /></Field>
                <Field label="州"><input className={inputClass} value={billing.state} onChange={event => setBilling({ ...billing, state: event.target.value })} /></Field>
                <Field label="邮编"><input className={inputClass} value={billing.postal_code} onChange={event => setBilling({ ...billing, postal_code: event.target.value })} /></Field>
              </div>
              <div className="mt-3"><button type="button" className={primaryClass} onClick={saveBilling} disabled={busy}>保存账单地址</button></div>
              <details className="mt-4 rounded border border-line">
                <summary className="cursor-pointer select-none px-2 py-1.5 text-[12px] text-ink-dim hover:text-ink">Console 买 API 额度用的卡（只有旧流程勾了「Console 买额度」才用）</summary>
                <div className="grid gap-2 border-t border-line p-2 sm:grid-cols-3">
                  <Field label="卡号"><SecretInput saved={secrets.console_billing?.card_number} value={consoleCard.card_number} onChange={value => setConsoleCard({ ...consoleCard, card_number: value })} /></Field>
                  <Field label="有效期 MM/YY"><input className={inputClass} value={consoleCard.card_exp} onChange={event => setConsoleCard({ ...consoleCard, card_exp: event.target.value })} placeholder={secrets.console_billing?.card_exp || 'MM/YY'} /></Field>
                  <Field label="CVC"><SecretInput saved={secrets.console_billing?.card_cvc} value={consoleCard.card_cvc} onChange={value => setConsoleCard({ ...consoleCard, card_cvc: value })} /></Field>
                  <div><button type="button" className={buttonClass} onClick={saveConsoleCard} disabled={busy}>保存这张卡</button></div>
                </div>
              </details>
            </div>

            <div>
              <div className="mb-2 text-[12.5px] text-ink">卡库（{cards.length} 张）</div>
              <div className="max-h-[190px] overflow-auto rounded border border-line">
                <table className="w-full text-[12px]">
                  <tbody>
                    {cards.map((card, index) => {
                      const state = !card.enabled ? (card.problem ? '关着（被拒付过）' : '关着') : card.expired ? '过期了' : card.today >= card.daily_max ? '今天笔数满了' : '能用'
                      return (
                        <tr key={card.id} className="border-b border-line last:border-0">
                          <td className="px-2 py-1.5 text-ink-faint">{index + 1}</td>
                          <td className="py-1.5">{card.label || '卡'} ···· {card.last4}</td>
                          <td className="py-1.5 text-ink-dim">{card.exp}</td>
                          <td className="py-1.5 text-ink-dim">{card.balance == null ? '余额没填' : `$${card.balance}`}</td>
                          <td className={`py-1.5 ${state === '能用' ? 'text-emerald-400' : 'text-amber-300'}`} title={card.problem}>{state}</td>
                          <td className="whitespace-nowrap px-2 py-1.5 text-right text-[11.5px]">
                            <button type="button" className="text-ink-dim hover:text-ink" disabled={busy} onClick={() => act(() => automationAPI.addCard({ action: 'update', id: card.id, enabled: !card.enabled }), card.enabled ? '这张卡已关掉' : '这张卡已打开')}>{card.enabled ? '关' : '开'}</button>
                            <button type="button" className="ml-2 text-ink-dim hover:text-red-400" disabled={busy} onClick={() => { if (window.confirm(`删掉卡 ···· ${card.last4}？`)) void act(() => automationAPI.addCard({ action: 'delete', id: card.id }), '卡已删除') }}>删</button>
                          </td>
                        </tr>
                      )
                    })}
                    {cards.length === 0 && (
                      <tr><td className="px-2 py-4 text-center text-ink-faint">{fallbackCard ? `卡库是空的，付款会用 secrets.ini [team_billing] 里那张（末 4 位 ${fallbackCard}）` : '卡库是空的：母号付不了款'}</td></tr>
                    )}
                  </tbody>
                </table>
              </div>
              <div className="mt-2 grid gap-2">
                <Field label="加卡（一行一张：卡号｜MM/YY｜CVC）" hint="卡号和 CVC 只进不出，页面上只显示末 4 位">
                  <textarea className={`${inputClass} h-[64px] font-mono`} value={cardText} onChange={event => setCardText(event.target.value)} spellCheck={false} placeholder="4111111111111111|12/28|123" />
                </Field>
                <div className="flex flex-wrap gap-2">
                  <input className={`${inputClass} min-w-[120px] flex-1`} placeholder="标签（可空）" value={cardLabel} onChange={event => setCardLabel(event.target.value)} />
                  <input className={`${inputClass} w-[130px]`} placeholder="余额 $（可空）" value={cardBalance} onChange={event => setCardBalance(event.target.value)} inputMode="decimal" />
                  <button type="button" className={primaryClass} onClick={addCards} disabled={busy || !cardText.trim()}>加卡</button>
                </div>
              </div>
            </div>
          </div>
        </Section>

        <Section id="sso" title="3 · SSO" badge={stepBadge('sso')} hint="成员用 SSO 进队时用：authentik 当身份源，Cloudflare 写验证域名的 TXT 和 auth.<域名> 的解析。成员走邀请链接的话这一块可以不填。">
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <Field label="authentik 地址" hint="任何一个租户的入口都行，比如 https://auth.example.com">
              <input className={inputClass} value={idpBase} onChange={event => setIdpBase(event.target.value)} placeholder="https://auth.example.com" spellCheck={false} />
            </Field>
            <Field label="authentik API 令牌" hint="akadmin 建的 API token">
              <SecretInput saved={secrets.authentik?.token} value={idpToken} onChange={setIdpToken} />
            </Field>
            <Field label="成员默认密码" hint="配 SSO 时自动建的 SSO 用户都用这个密码；开队页可以为某一批单独填一个">
              <SecretInput saved={secrets.authentik?.default_password} value={idpPassword} onChange={setIdpPassword} />
            </Field>
            <Field label="authentik 服务器 IP" hint="auth.<队伍域名> 的 A 记录指到这里">
              <input className={inputClass} value={idpServer} onChange={event => setIdpServer(event.target.value)} placeholder="1.2.3.4" spellCheck={false} />
            </Field>
            <Field label="Cloudflare API 令牌" hint="域名转进 Cloudflare 后只靠这一个令牌自动配置：母号域名的收信（Email Routing 兜底规则）、SSO 的 DNS 记录。权限要有：Zone 读取、DNS 编辑、Email Routing Rules 编辑、Zone Settings 编辑">
              <SecretInput saved={secrets.cloudflare?.token} value={cfToken} onChange={setCfToken} />
            </Field>
          </div>
          <div className="mt-3"><button type="button" className={primaryClass} onClick={saveSso} disabled={busy}>保存 SSO 配置</button></div>
        </Section>

        <Section id="platforms" title="4 · 成员上架" badge={stepBadge('onboard')} hint="成员进队后授权到哪些平台。开队页只能勾这里配好的平台；轮换和监控也从这些平台读用量。">
          <div className="grid gap-4 lg:grid-cols-2">
            <div>
              <div className="mb-2 text-[12.5px] text-ink">平台账号（{platformNames.length} 个）</div>
              <div className="max-h-[170px] overflow-auto rounded border border-line">
                <table className="w-full text-[12px]">
                  <tbody>
                    {(settings?.platforms || []).map(platform => (
                      <tr key={platform.name} className="border-b border-line last:border-0">
                        <td className="px-2 py-1.5 font-mono">{platform.name}</td>
                        <td className="py-1.5 text-ink-dim">{platform.values.type || platform.name}</td>
                        <td className="max-w-[160px] truncate py-1.5 text-ink-dim" title={platform.values.base_url}>{platform.values.base_url || '—'}</td>
                        <td className="max-w-[150px] truncate py-1.5 text-ink-dim">{platform.values.email || '—'}</td>
                        <td className="px-2 py-1.5 text-right">
                          <button type="button" className="text-[11.5px] text-ink-dim hover:text-red-400" disabled={busy} onClick={() => { if (window.confirm(`删掉平台账号 ${platform.name}？`)) void act(() => automationAPI.saveSettings({ remove_platforms: [platform.name] }), '平台账号已删除') }}>删</button>
                        </td>
                      </tr>
                    ))}
                    {platformNames.length === 0 && <tr><td className="px-2 py-4 text-center text-ink-faint">还没有平台账号：成员进队后没处上架</td></tr>}
                  </tbody>
                </table>
              </div>
              <div className="mt-2 grid gap-2 sm:grid-cols-2">
                <Field label="平台">
                  <select
                    className={inputClass}
                    value={draft.type}
                    onChange={event => {
                      const picked = PLATFORM_TYPES.find(item => item.type === event.target.value)
                      setDraft({ ...draft, type: event.target.value, name: event.target.value, base_url: picked?.url || '' })
                    }}
                  >
                    {PLATFORM_TYPES.map(item => <option key={item.type} value={item.type}>{item.label}</option>)}
                  </select>
                </Field>
                <Field label="名字" hint={platformNames.includes(draft.name.trim()) ? '这个名字已经配过，保存会覆盖它' : '默认和平台同名；同一个平台配第二个账号时改个名，如 ccmax-b'}>
                  <input className={inputClass} value={draft.name} onChange={event => setDraft({ ...draft, name: event.target.value.replace(/[^A-Za-z0-9_-]/g, '') })} spellCheck={false} />
                </Field>
                <Field label="接口地址"><input className={inputClass} value={draft.base_url} onChange={event => setDraft({ ...draft, base_url: event.target.value })} placeholder="https://…" spellCheck={false} /></Field>
                <Field label="平台账号"><input className={inputClass} value={draft.email} onChange={event => setDraft({ ...draft, email: event.target.value })} spellCheck={false} /></Field>
                <Field label="密码"><input type="password" autoComplete="new-password" className={inputClass} value={draft.password} onChange={event => setDraft({ ...draft, password: event.target.value })} /></Field>
                <Field label="访问平台用的代理（可空）"><input className={inputClass} value={draft.proxy} onChange={event => setDraft({ ...draft, proxy: event.target.value })} spellCheck={false} /></Field>
              </div>
              <div className="mt-2"><button type="button" className={primaryClass} onClick={savePlatform} disabled={busy}>保存平台账号</button></div>
            </div>

            <div className="flex flex-col gap-3">
              <div>
                <div className="mb-2 text-[12.5px] text-ink">成员代理池（{pool.length} 条，一队用一条，可空）</div>
                <div className="max-h-[120px] overflow-auto rounded border border-line text-[12px]">
                  {pool.map(item => (
                    <div key={item.id} className="flex items-center justify-between gap-2 border-b border-line px-2 py-1 last:border-0">
                      <span className={`truncate font-mono text-[11.5px] ${item.enabled ? '' : 'text-ink-faint line-through'}`} title={item.note}>{item.shown}</span>
                      <button type="button" className="shrink-0 text-[11.5px] text-ink-dim hover:text-red-400" disabled={busy} onClick={() => act(() => automationAPI.memberProxyAction({ action: 'delete', id: item.id }), '代理已删除')}>删</button>
                    </div>
                  ))}
                  {pool.length === 0 && <div className="px-2 py-3 text-center text-ink-faint">空的：成员用各自身份上的代理或本机网络</div>}
                </div>
                <div className="mt-2 flex gap-2">
                  <textarea className={`${inputClass} h-[52px] flex-1 font-mono`} value={proxyText} onChange={event => setProxyText(event.target.value)} spellCheck={false} placeholder="一行一条 socks5://user:pass@host:port" />
                  <button type="button" className={buttonClass} onClick={addProxy} disabled={busy || !proxyText.trim()}>加入</button>
                </div>
              </div>
              <div>
                <div className="mb-2 text-[12.5px] text-ink">子域名接口（上架时给成员代理套子域名，可空）</div>
                <div className="grid gap-2 sm:grid-cols-2">
                  <Field label="接口地址"><input className={inputClass} value={subdomainUrl} onChange={event => setSubdomainUrl(event.target.value)} spellCheck={false} /></Field>
                  <Field label="令牌"><SecretInput saved={secrets.proxy_subdomain?.token} value={subdomainToken} onChange={setSubdomainToken} /></Field>
                </div>
                <div className="mt-2"><button type="button" className={buttonClass} onClick={saveOnboard} disabled={busy}>保存子域名接口</button></div>
              </div>
            </div>
          </div>
        </Section>

        <Section id="monitor" title="5 · 监控告警" hint="「上号与监控」页里台子账号的检查间隔，以及账号出问题时发 Telegram。">
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <Field label="Telegram 推送">
              <select className={inputClass} value={telegramOn ? 'on' : 'off'} onChange={event => setTelegramOn(event.target.value === 'on')}>
                <option value="off">关</option>
                <option value="on">开</option>
              </select>
            </Field>
            <Field label="Bot token"><SecretInput saved={settings?.telegram.bot_token} value={botToken} onChange={setBotToken} /></Field>
            <Field label="Chat ID"><input className={inputClass} value={chatId} onChange={event => setChatId(event.target.value)} /></Field>
            <Field label="检查间隔（秒）"><input type="number" min={30} className={inputClass} value={monitorInterval} onChange={event => setMonitorInterval(Number(event.target.value) || 120)} /></Field>
          </div>
          <div className="mt-3"><button type="button" className={primaryClass} onClick={saveMonitor} disabled={busy}>保存告警设置</button></div>
        </Section>

        <Section id="engine" title="引擎" hint="跑浏览器和脚本的后台程序。改了脚本文件才需要重启；上面的配置保存后下一次运行就生效。">
          <div className="text-[12px] text-ink-dim">
            <div>目录：<span className="break-all font-mono text-[11.5px]">{settings?.engine_root || '—'}</span></div>
            <div className="mt-1">日志：<span className="break-all font-mono text-[11.5px]">{settings?.engine_root}\logs\engine.log</span></div>
          </div>
          <div className="mt-2"><button type="button" className={buttonClass} onClick={() => act(() => automationAPI.restartEngine(), '引擎已重启')} disabled={busy}>重启引擎</button></div>
        </Section>
      </div>
    </div>
  )
}
