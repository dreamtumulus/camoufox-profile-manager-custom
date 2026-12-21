'use client'

import { Suspense, useCallback, useEffect, useMemo, useState } from 'react'
import { useSearchParams } from 'next/navigation'

import { ErrorNote, Field, FlowSteps, LogPane, Note, PageHeader, Section, StatusPill, buttonClass, inputClass, primaryClass, useInterval } from '@/components/automation-ui'
import { proxiesAPI, type LibraryProxy } from '@/lib/api'
import { ONBOARD_PLATFORMS, automationAPI, parseEmailList, type GlobalStatus, type PaymentReady, type ReadyCheck, type TakeoverStatus, type TeamStep, type TeamSummary } from '@/lib/automation-api'

type Stage = 'auto' | 'pay' | 'upgrade' | 'login' | 'inspect' | 'domain' | 'admin' | 'sso' | 'members' | 'add_members' | 'onboard'

// What the payment page opens first; the seats typed on this page are what the team is upgraded to afterwards.
const OPENING_SEATS = 2
const OPENING_PRICE = OPENING_SEATS * 25

// What the button next to each progress line of one team starts.
// "onboard" has no stage button: members are put on platforms on the 上号 page, which also swaps used-up members
const STEP_STAGE: Record<string, Stage> = { register: 'login', pay: 'pay', sso: 'sso', members: 'members' }

/** How one team is paid for, in words: the payment page always opens two standard seats, the rest is an upgrade. */
function payText(premium: number, standard: number): string {
  if (premium === 0 && standard === OPENING_SEATS) return `订阅 ${OPENING_SEATS} 个标准席位（$${OPENING_PRICE}）`
  return `先订阅 ${OPENING_SEATS} 个标准席位（$${OPENING_PRICE}），再升级到 高级 ${premium} + 标准 ${standard}（补差价）`
}

// useSearchParams needs a Suspense boundary in a static export.
export default function OpenTeamPage() {
  return (
    <Suspense fallback={null}>
      <OpenTeam />
    </Suspense>
  )
}

function OpenTeam() {
  // Arriving from the overview ("接着做"): /team/?domain=…&admin=…
  const query = useSearchParams()
  // ---- the batch: mother emails in, one team per mother out
  const [mothers, setMothers] = useState('')
  const [count, setCount] = useState(0)
  const [seats, setSeats] = useState(2)
  const [standard, setStandard] = useState(0)
  const [joinMode, setJoinMode] = useState<'sso' | 'invite'>('sso')
  const [memberMode, setMemberMode] = useState<'auto' | 'list'>('auto')
  const [members, setMembers] = useState('')
  const [spare, setSpare] = useState(1)
  const [idpPassword, setIdpPassword] = useState('')
  const [platforms, setPlatforms] = useState<string[]>([])
  const [dryRun, setDryRun] = useState(false)
  const [motherProxy, setMotherProxy] = useState('')
  // An entry of the proxy library (浏览器配置 → 代理库) picked for the mothers; '' = none picked.
  const [library, setLibrary] = useState<LibraryProxy[]>([])
  const [motherProxyId, setMotherProxyId] = useState('')
  // Manual takeover: which identity was handed over last, and how that went.
  const [takeover, setTakeover] = useState<TakeoverStatus | null>(null)
  const [batchJob, setBatchJob] = useState<GlobalStatus | null>(null)
  // ---- what is configured
  const [teams, setTeams] = useState<TeamSummary[]>([])
  const [checks, setChecks] = useState<ReadyCheck[]>([])
  const [payReady, setPayReady] = useState<PaymentReady | null>(null)
  // Platform accounts that exist in 流程配置; null while unknown. A box for a missing one cannot be ticked:
  // the engine would stop the run with "没配置平台".
  const [configured, setConfigured] = useState<string[] | null>(null)
  // ---- one team: its progress, and running a single part of it
  const [stageDomain, setStageDomain] = useState(query.get('domain') || '')
  const [admin, setAdmin] = useState(query.get('admin') || '')
  const [steps, setSteps] = useState<TeamStep[]>([])
  const [stageJob, setStageJob] = useState<GlobalStatus | null>(null)
  const [stageCount, setStageCount] = useState(0)
  const [stepStart, setStepStart] = useState(1)
  const [stepStop, setStepStop] = useState(11)
  const [ssoPhase, setSsoPhase] = useState<'all' | 'setup' | 'finish'>('all')
  const [payAgain, setPayAgain] = useState(false)
  const [assumeSso, setAssumeSso] = useState(false)
  // ---- the old all-in-one flow
  const [proxyText, setProxyText] = useState('')
  const [rotate, setRotate] = useState(false)
  const [consoleCredits, setConsoleCredits] = useState(false)
  const [resume, setResume] = useState('')
  const [oldJob, setOldJob] = useState<GlobalStatus | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const motherList = useMemo(() => parseEmailList(mothers), [mothers])
  const memberList = useMemo(() => (memberMode === 'list' ? parseEmailList(members) : []), [memberMode, members])
  const domain = (stageDomain || (admin.includes('@') ? admin.split('@').pop() || '' : '')).trim().toLowerCase()
  const usablePlatforms = platforms.filter(key => configured === null || configured.includes(ONBOARD_PLATFORMS.find(item => item.key === key)?.section || key))

  useEffect(() => {
    automationAPI.settings()
      .then(current => setConfigured(current.platforms.map(platform => platform.name)))
      .catch(() => setConfigured(null))
    proxiesAPI.list().then(setLibrary).catch(() => setLibrary([]))
  }, [])

  const load = useCallback(async () => {
    try {
      const [view, nextBatch, nextOld, ready, defaults] = await Promise.all([
        automationAPI.overview(),
        automationAPI.globalStatus('team_batch'),
        automationAPI.globalStatus('domain_fill'),
        automationAPI.paymentReady(seats, standard).catch(() => null),
        proxyText ? Promise.resolve(null) : automationAPI.scriptDefaults('domain_fill').catch(() => null),
      ])
      setTeams(view.teams)
      setChecks(view.checks)
      setBatchJob(nextBatch)
      setOldJob(nextOld)
      setPayReady(ready)
      const pool = (defaults?.values?.member_proxies as string) || ''
      if (pool) setProxyText(pool)
      if (domain) {
        const [stages, stageStatus] = await Promise.all([
          automationAPI.teamStages(domain),
          automationAPI.globalStatus('team_stage', domain),
        ])
        setSteps(stages.stages)
        setStageJob(stageStatus)
      } else {
        setSteps([])
        setStageJob(null)
      }
      if (takeover?.name && takeover.state === 'running') {
        setTakeover(await automationAPI.takeoverStatus(takeover.name))
      }
    } catch (loadError) {
      setError(String(loadError))
    }
  }, [proxyText, domain, seats, standard, takeover])

  useInterval(load, 5000)

  // ---- the batch
  const domains = new Set(motherList.map(email => email.split('@').pop() || ''))
  const sameDomain = motherList.length - domains.size
  const finished = new Set(teams.filter(team => team.complete).map(team => team.domain))
  const open = [...domains].filter(item => !finished.has(item)).length
  const thisRun = count > 0 ? Math.min(count, open) : open
  const price = payReady?.price ?? Math.max(OPENING_PRICE, seats * 125 + standard * 25)
  const lacking = [
    ...(payReady && !payReady.ready ? payReady.problems : []),
    ...checks
      .filter(check => !check.ok && !check.optional && (check.step === 'register' || (check.step === 'sso' && joinMode === 'sso')))
      // a password typed on this page stands in for the default one in the settings
      .filter(check => !(check.key === 'idp_password' && idpPassword.trim()))
      .map(check => `${check.label}：${check.detail}`),
  ]
  const batchRunning = batchJob?.state === 'running'
  const stageRunning = stageJob?.state === 'running'
  const anyRunning = batchRunning || stageRunning || oldJob?.state === 'running'
  const pickedProxy = library.find(item => item.id === motherProxyId)
  // The mother the batch is working on right now: the last "━━ 第 n/m 个母号：<email>" line of its log.
  const batchMother = useMemo(() => {
    const lines = batchJob?.log ?? []
    for (let index = lines.length - 1; index >= 0; index -= 1) {
      const found = /个母号：(\S+@[^\s（(]+)/.exec(lines[index])
      if (found) return found[1].toLowerCase()
    }
    return ''
  }, [batchJob])
  // Whose browser the takeover button opens: the mother being worked on, else the team picked on the right.
  const takeoverTarget = (batchRunning && batchMother) || (admin.includes('@') ? admin.trim().toLowerCase() : '') || batchMother

  async function openBrowser(target: string) {
    if (!target) {
      setError('先在右边点一队（或等这一批开始做某个母号），才知道要打开谁的浏览器')
      return
    }
    const working = batchRunning || stageRunning
    if (working && !window.confirm(
      `打开 ${target} 的浏览器窗口，人工介入。\n\n流程现在正在这个母号上跑：它的浏览器是后台无界面的，要先停掉它身上正在做的那一步、关掉，再以有界面的方式重新打开（登录态和上次的页面都在）。` +
      `正在做的那一步会算失败，这一批会停在这个母号上。\n你处理完之后原样再点一次「开始」，会在这个开着的窗口里从没做完的那一段接着做，不会重复扣款。\n\n继续？`,
    )) return
    setBusy(true)
    setError(null)
    try {
      const started = await automationAPI.takeover(target)
      setTakeover({ name: started.name, state: 'running', message: started.message, running: false, headless: false })
    } catch (takeoverError) {
      setError(String(takeoverError))
    } finally {
      setBusy(false)
    }
  }

  async function startBatch() {
    if (!motherList.length) {
      setError('先粘贴母号邮箱，一行一个')
      return
    }
    if (seats + standard < 2) {
      setError('每个母号的席位加起来至少要 2 个')
      return
    }
    if (!dryRun) {
      const ok = window.confirm(
        `这次做 ${thisRun} 个母号，每个母号：注册 → 建 Team，${payText(seats, standard)} → ${joinMode === 'sso' ? '配 SSO → ' : ''}成员进队。\n` +
        `每队真实扣款合计约 $${price}，这次合计最多约 $${price * thisRun}。名下已经有团队的母号不会再付款。\n` +
        (seats === 0 ? `注意：高级席位填的是 0，这一队只有标准席位，不会升级到高级。\n` : '') +
        (pickedProxy ? `母号代理：代理库里的「${pickedProxy.name}」（${pickedProxy.type}://${pickedProxy.server}），这一批的母号都走它。\n` : '') +
        `\n继续？`,
      )
      if (!ok) return
    }
    setBusy(true)
    setError(null)
    try {
      const started = await automationAPI.teamBatch({
        emails: motherList,
        count,
        seats,
        seats_standard: standard,
        join_mode: joinMode,
        member_emails: memberList,
        spare,
        idp_password: joinMode === 'sso' ? idpPassword.trim() : '',
        platforms: usablePlatforms,
        proxy_template: motherProxyId ? '' : motherProxy,
        proxy_id: motherProxyId,
        dry_run: dryRun,
      })
      setBatchJob(started)
    } catch (startError) {
      setError(String(startError))
    } finally {
      setBusy(false)
    }
  }

  // ---- one team
  function pickTeam(team: TeamSummary) {
    setStageDomain(team.domain)
    setAdmin(team.admin || '')
  }

  async function runStage(stage: Stage) {
    if (!admin.includes('@')) {
      setError('先在右边点一队，或在「高级」里填母号邮箱')
      return
    }
    const picked = teams.find(team => team.domain === domain)
    const premium = Number(picked?.seats?.premium ?? 0)
    const plain = Number(picked?.seats?.standard ?? 0)
    const known = premium + plain >= 2
    const paid = steps.find(step => step.key === 'pay')?.done
    if ((stage === 'auto' || stage === 'pay') && !dryRun && !paid) {
      const cost = Math.max(OPENING_PRICE, (known ? premium : seats) * 125 + (known ? plain : standard) * 25)
      if (!window.confirm(`母号 ${admin}\n名下还没有团队的话，会建 Team，${payText(known ? premium : seats, known ? plain : standard)}，真实扣款合计约 $${cost}。\n名下已经有团队就不会付款。\n\n继续？`)) return
    }
    if (stage === 'upgrade' && !dryRun) {
      if (!paid) {
        setError('这一队还没有建队付款，没有席位可以升级')
        return
      }
      if (!window.confirm(
        `母号 ${admin}\n把这一队现在的标准席位全部升级成高级席位（席位总数不变${known ? `；记录里现在是 高级 ${premium} + 标准 ${plain}` : ''}）。\n` +
        `会按剩余天数补差价、真实扣款（从订阅时那张卡扣，每个席位每月差 $100）。已经全是高级席位的不会付款。\n\n继续？`,
      )) return
    }
    setBusy(true)
    setError(null)
    setStageDomain(domain)
    try {
      const started = await automationAPI.runTeamStage(domain, {
        stage,
        admin_email: admin,
        domain,
        // empty = the engine keeps using this team's own list (the one it generated or was given before)
        member_emails: memberList.filter(email => email.endsWith(`@${domain}`)),
        join_mode: picked?.join_mode === 'invite' ? 'invite' : joinMode,
        count: stageCount,
        seats: known ? premium : seats,
        seats_standard: known ? plain : standard,
        start: stepStart,
        stop: stepStop,
        phase: ssoPhase,
        platforms: usablePlatforms,
        dry_run: dryRun,
        proxy: motherProxyId ? '' : motherProxy,
        proxy_id: motherProxyId,
        idp_password: idpPassword.trim(),
        assume_sso: stage === 'members' && assumeSso,
        pay_again: payAgain,
      })
      setStageJob(started)
    } catch (stageError) {
      setError(String(stageError))
    } finally {
      setBusy(false)
    }
  }

  async function startOldFlow() {
    if (!admin.includes('@')) {
      setError('旧流程要先在上面填母号邮箱')
      return
    }
    const list = parseEmailList(members)
    if (!list.length) {
      setError('旧流程要自己给成员邮箱：把「成员」改成「我自己给邮箱」并粘贴列表')
      return
    }
    if (!dryRun && !window.confirm(`旧流程会让母号 ${admin} 从登录页开始一步步做，并订阅 高级 ${seats} + 标准 ${standard} 个席位（真实扣款）。\n\n继续？`)) return
    setBusy(true)
    setError(null)
    try {
      const started = await automationAPI.openTeam({
        admin_email: admin,
        member_emails: list,
        seats,
        seats_standard: standard,
        platforms: usablePlatforms,
        member_proxies: proxyText,
        join_mode: joinMode,
        rotate,
        console_credits: consoleCredits,
        dry_run: dryRun,
        resume,
      })
      setOldJob(started)
    } catch (startError) {
      setError(String(startError))
    } finally {
      setBusy(false)
    }
  }

  async function stop() {
    setBusy(true)
    try {
      if (batchRunning) await automationAPI.cancelGlobal('team_batch')
      if (stageRunning) await automationAPI.cancelGlobal('team_stage', domain)
      if (oldJob?.state === 'running') await automationAPI.cancelGlobal('domain_fill')
      await load()
    } catch (stopError) {
      setError(String(stopError))
    } finally {
      setBusy(false)
    }
  }

  const doneCount = steps.filter(step => step.done).length
  const shown = teams.find(team => team.domain === domain)

  return (
    <div className="p-6">
      <FlowSteps current="team" />
      <PageHeader
        title="开队"
        subtitle="你给母号邮箱，填这次做几个、每个母号几个席位。每个母号自动做完：注册母号 → 建队付款 → 配 SSO → 成员进队占满席位 → 上架。"
        actions={
          <>
            <StatusPill state={batchJob?.state} />
            <button
              type="button"
              className={buttonClass}
              onClick={() => openBrowser(takeoverTarget)}
              disabled={busy || !takeoverTarget || takeover?.state === 'running'}
              title={takeoverTarget ? `把 ${takeoverTarget} 的浏览器以有界面的方式打开，可以看它停在哪、直接上手操作` : '这一批开始做某个母号之后，或在右边点一队之后可用'}
            >
              {'打开浏览器（人工介入）'}
            </button>
            {anyRunning ? (
              <button type="button" className={buttonClass} onClick={stop} disabled={busy}>停止</button>
            ) : (
              <button type="button" className={primaryClass} onClick={startBatch} disabled={busy}>
                {dryRun ? '只查看（不注册、不扣款）' : `开始${thisRun ? `（${thisRun} 个母号）` : ''}`}
              </button>
            )}
          </>
        }
      />

      <ErrorNote message={error} />
      {takeover?.message && (
        <div className={`mb-3 rounded-md border px-3 py-2 text-[12.5px] ${takeover.state === 'failed' ? 'border-rose-500/50 text-ink' : takeover.state === 'done' ? 'border-emerald-500/40 text-ink' : 'border-line text-ink-dim'}`}>
          <span className="font-medium">人工介入 · <span className="font-mono">{takeover.name}</span>：</span>{takeover.message}
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_400px]">
        <div className="flex flex-col gap-3">
          <Section title="这一批">
            <div className="flex flex-col gap-3">
              <Field
                label={`母号邮箱（${motherList.length} 个，一行一个）`}
                hint={`一个母号开一队，队伍域名就是邮箱的域名。邮箱要能在「邮箱」页收到信（注册靠登录邮件）。已经注册过的直接用，整队做完的自动跳过${sameDomain > 0 ? `。有 ${sameDomain} 个和别的母号同域名：一个域名只能开一队，会跳过` : ''}`}
              >
                <textarea className={`${inputClass} h-[120px] font-mono`} value={mothers} onChange={event => setMothers(event.target.value)} spellCheck={false} placeholder={'boss@team-one.com\nboss@team-two.com'} />
              </Field>

              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                <Field label="这次做几个母号" hint="0 = 列表里没做完的全做">
                  <input type="number" min={0} max={200} className={inputClass} value={count} onChange={event => setCount(Math.max(0, Number(event.target.value) || 0))} />
                </Field>
                <Field label="每个母号高级席位" hint="最后要几个，$125 / 席 / 月">
                  <input type="number" min={0} max={50} className={inputClass} value={seats} onChange={event => setSeats(Number(event.target.value) || 0)} />
                </Field>
                <Field label="每个母号标准席位" hint="最后要几个，$25 / 席 / 月">
                  <input type="number" min={0} max={50} className={inputClass} value={standard} onChange={event => setStandard(Number(event.target.value) || 0)} />
                </Field>
                <Field label="成员怎么进队" hint="SSO 要先在「流程配置」填好 authentik 和 Cloudflare 令牌">
                  <select className={inputClass} value={joinMode} onChange={event => setJoinMode(event.target.value as 'sso' | 'invite')}>
                    <option value="sso">自动配 SSO，成员 SSO 进队</option>
                    <option value="invite">不配 SSO，邀请链接进队</option>
                  </select>
                </Field>
              </div>

              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                <Field label="成员" hint="自动 = 每队一次生成 8 个成员邮箱：SSO 进队的在队伍域名下（如 amelia@队伍域名，SSO 只认这个域名），邀请链接进队的在随机子域名下；先占满席位，其余当备用">
                  <select className={inputClass} value={memberMode} onChange={event => setMemberMode(event.target.value as 'auto' | 'list')}>
                    <option value="auto">自动生成（一队 8 个）</option>
                    <option value="list">我自己给邮箱</option>
                  </select>
                </Field>
                <Field label="每队多备几个成员" hint="前面的进不去就换备用的">
                  <input type="number" min={0} max={10} className={inputClass} value={spare} onChange={event => setSpare(Math.max(0, Number(event.target.value) || 0))} disabled={memberMode === 'list'} />
                </Field>
                <Field label="只查看" hint="只检查配置、列出会做哪几个母号">
                  <select className={inputClass} value={dryRun ? 'yes' : 'no'} onChange={event => setDryRun(event.target.value === 'yes')}>
                    <option value="no">否，真实执行</option>
                    <option value="yes">是，只查看</option>
                  </select>
                </Field>
                <Field label="母号代理模板（可空）" hint={motherProxyId ? '已经在下面指定了代理库里的一条，这个模板不用' : '带 {rand} 的模板，每个母号换一个出口；留空 = 本机网络'}>
                  <input className={inputClass} value={motherProxy} onChange={event => setMotherProxy(event.target.value)} placeholder="留空 = 本机网络" spellCheck={false} disabled={Boolean(motherProxyId)} />
                </Field>
              </div>

              <Field
                label="指定代理（从代理库里选一条）"
                hint={`选了就原样用这一条，不换出口：这一批的母号都走它；母号的配置已经建过的也换成它（浏览器正开着的除外）。「高级」里对一队单独跑时同样生效。代理在「浏览器配置 → 代理库」里维护${library.length === 0 ? '，现在库里是空的' : ''}`}
              >
                <select className={`${inputClass} sm:max-w-[560px]`} value={motherProxyId} onChange={event => setMotherProxyId(event.target.value)}>
                  <option value="">不指定（用上面的模板；模板也空 = 本机网络）</option>
                  {library.map(item => (
                    <option key={item.id} value={item.id}>
                      {`${item.name} · ${item.type}://${item.server}${item.country ? ` · ${item.country}` : ''}${item.group_name ? ` · ${item.group_name}` : ''}${item.last_check ? (item.last_check.reachable ? ' · 上次检测通' : ' · 上次检测不通') : ''}`}
                    </option>
                  ))}
                </select>
              </Field>

              {joinMode === 'sso' && (
                <Field label="SSO 用户默认密码（可空）" hint="配好 SSO 后自动生成成员邮箱、在 authentik 上建好这些 SSO 用户，密码都设成这个；成员用「邮箱 + 这个密码」登录进队。留空 = 用「流程配置 → SSO」里的默认密码">
                  <input className={`${inputClass} font-mono sm:max-w-[320px]`} value={idpPassword} onChange={event => setIdpPassword(event.target.value)} placeholder="留空 = 用流程配置里的默认密码" spellCheck={false} autoComplete="off" />
                </Field>
              )}

              {memberMode === 'list' && (
                <Field label={`成员邮箱（${memberList.length} 个，一行一个）`} hint="按域名分给同域名的母号（SSO 只认队伍域名下的邮箱）；哪个母号没有同域名的成员邮箱，那一队照样自动生成">
                  <textarea className={`${inputClass} h-[100px] font-mono`} value={members} onChange={event => setMembers(event.target.value)} spellCheck={false} placeholder={'member1@team-one.com\nmember2@team-one.com'} />
                </Field>
              )}

              <div className="grid gap-1.5">
                <span className="text-[12.5px] text-ink-dim">成员进队后上架到（不勾 = 不上架；轮换的用量也从这些平台读）</span>
                <div className="flex flex-wrap gap-3 text-[12.5px]">
                  {ONBOARD_PLATFORMS.map(item => {
                    const missing = configured !== null && !configured.includes(item.section)
                    return (
                      <label key={item.key} className={`flex items-center gap-1.5 ${missing ? 'text-ink-faint' : ''}`} title={missing ? '「流程配置 → 成员上架」里还没有这个平台的账号' : undefined}>
                        <input
                          type="checkbox"
                          disabled={missing}
                          checked={platforms.includes(item.key) && !missing}
                          onChange={event => setPlatforms(current => event.target.checked ? [...current, item.key] : current.filter(key => key !== item.key))}
                        />
                        {item.label}{missing ? '（没配）' : ''}
                      </label>
                    )
                  })}
                  {configured !== null && configured.length === 0 && <a className="text-signal hover:underline" href="/suite-settings/#platforms">去配平台账号</a>}
                </div>
              </div>

              <div className={`rounded-md border px-3 py-2 text-[12.5px] ${lacking.length ? 'border-amber-500/50 text-ink' : 'border-emerald-500/40 text-ink-dim'}`}>
                <div>
                  这次 {thisRun} 个母号，每队 {seats + standard} 个席位：{payText(seats, standard)}，每队合计约 ${price}，这一批最多约 <b className="text-ink">${price * thisRun}</b>。
                  {lacking.length === 0 && ' 配置齐了，可以开始。'}
                </div>
                {lacking.length > 0 && (
                  <>
                    <div className="mt-1 font-medium">还缺（缺着不会开始，也不会注册）：</div>
                    <ul className="mt-1 list-disc space-y-0.5 pl-4">
                      {lacking.map(item => <li key={item}>{item}</li>)}
                    </ul>
                    <a className="mt-1 inline-block text-signal hover:underline" href="/suite-settings/">去「流程配置」补上</a>
                  </>
                )}
              </div>
            </div>
          </Section>

          {batchJob?.message && <Note>{batchJob.message}</Note>}
          <LogPane lines={batchJob?.log ?? []} empty="这一批还没有跑过。每个母号依次：① 注册母号 ② 建队付款 ③ 配 SSO ④ 成员进队（⑤ 勾了平台就上架）" />

          <details className="rounded-md border border-line">
            <summary className="cursor-pointer select-none px-3 py-2 text-[12.5px] text-ink-dim hover:text-ink">高级：对一队单独跑某一段、排查问题</summary>
            <div className="flex flex-col gap-3 border-t border-line p-3">
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                <Field label="母号邮箱" hint="在右边点一队会带过来">
                  <input className={inputClass} value={admin} onChange={event => { setAdmin(event.target.value); setStageDomain('') }} placeholder="boss@team-one.com" spellCheck={false} />
                </Field>
                <Field label="队伍域名" hint="留空 = 母号邮箱的域名">
                  <input className={inputClass} value={stageDomain} onChange={event => setStageDomain(event.target.value)} placeholder={domain || '自动取母号域名'} spellCheck={false} />
                </Field>
                <Field label="这次让几个成员进队" hint="0 = 按席位数">
                  <input type="number" min={0} className={inputClass} value={stageCount} onChange={event => setStageCount(Number(event.target.value) || 0)} />
                </Field>
                <Field label="配 SSO 做哪一段">
                  <select className={inputClass} value={ssoPhase} onChange={event => setSsoPhase(event.target.value as 'all' | 'setup' | 'finish')}>
                    <option value="all">全做</option>
                    <option value="setup">只第一段（验证域名 + 设 SSO）</option>
                    <option value="finish">只第二段（确认生效 + 开 JIT）</option>
                  </select>
                </Field>
                <Field label="SSO 我自己配好了" hint="是 = 拉成员时不检查记录里有没有配过 SSO">
                  <select className={inputClass} value={assumeSso ? 'yes' : 'no'} onChange={event => setAssumeSso(event.target.value === 'yes')}>
                    <option value="no">否</option>
                    <option value="yes">是</option>
                  </select>
                </Field>
                <Field label="记录说付过款也照样付" hint="默认否：记录或总账说付过款、号上却没有团队时停下，免得重复扣款">
                  <select className={inputClass} value={payAgain ? 'yes' : 'no'} onChange={event => setPayAgain(event.target.value === 'yes')}>
                    <option value="no">否</option>
                    <option value="yes">是，重新付款</option>
                  </select>
                </Field>
              </div>
              <div className="flex flex-wrap gap-2">
                <button type="button" className={buttonClass} disabled={busy || anyRunning} onClick={() => runStage('inspect')}>只看状态</button>
                <button type="button" className={buttonClass} disabled={busy || anyRunning} onClick={() => runStage('login')}>只注册 / 登录母号</button>
                <button type="button" className={buttonClass} disabled={busy || anyRunning} onClick={() => runStage('domain')}>只配域名解析</button>
              </div>
              <div className="flex flex-wrap items-end gap-2 border-t border-line pt-3">
                <Field label="母号从第几步">
                  <input type="number" min={1} className={`${inputClass} w-[90px]`} value={stepStart} onChange={event => setStepStart(Number(event.target.value) || 1)} />
                </Field>
                <Field label="做到第几步（0 = 最后）">
                  <input type="number" min={0} className={`${inputClass} w-[90px]`} value={stepStop} onChange={event => setStepStop(Number(event.target.value) || 0)} />
                </Field>
                <button type="button" className={buttonClass} disabled={busy || anyRunning} onClick={() => runStage('admin')}>母号按步骤跑</button>
                <span className="basis-full text-[11.5px] text-ink-faint">在界面上一步步点：1 登录页 … 6 建账号 … 9 建队 … 10 付款页 … 11 订阅。只在排查某一步时用。</span>
              </div>
            </div>
          </details>

          <details className="rounded-md border border-line">
            <summary className="cursor-pointer select-none px-3 py-2 text-[12.5px] text-ink-dim hover:text-ink">高级：旧流程（开 team 车，一口气做完并可接着轮换 / Console 买额度）</summary>
            <div className="flex flex-col gap-3 border-t border-line p-3">
              <p className="text-[11.5px] text-ink-faint">
                原来的整条流程：一个母号在界面上点着登录，默认清掉母号的代理走本机网络。用「高级」里的母号邮箱、上面的席位和平台，成员要自己给邮箱。只在要「配好 SSO 后直接轮换」或「Console 买额度」时用。
              </p>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="接着做中断的一队" hint="选了就只做这一队，沿用它的席位和记录">
                  <select className={inputClass} value={resume} onChange={event => setResume(event.target.value)}>
                    <option value="">不接着做，开新队</option>
                    {teams.map(team => (
                      <option key={team.domain} value={team.domain}>{team.domain}（{team.state || '未完成'}）</option>
                    ))}
                  </select>
                </Field>
                <Field label="配好 SSO 后启动轮换">
                  <select className={inputClass} value={rotate ? 'yes' : 'no'} onChange={event => setRotate(event.target.value === 'yes')}>
                    <option value="no">不启动</option>
                    <option value="yes">启动（用量满了踢换）</option>
                  </select>
                </Field>
              </div>
              <Field label="成员代理池（一行一条，一队用一条）" hint="这里改了会整份替换「流程配置」里的池子">
                <textarea className={`${inputClass} h-[90px] font-mono`} value={proxyText} onChange={event => setProxyText(event.target.value)} spellCheck={false} />
              </Field>
              <label className="flex items-center gap-2 text-[12.5px] text-ink-dim">
                <input type="checkbox" checked={consoleCredits} onChange={event => setConsoleCredits(event.target.checked)} />
                配好 SSO 后在 Console 买 API 额度（真实扣款）
              </label>
              <div className="flex items-center gap-2">
                <button type="button" className={buttonClass} onClick={startOldFlow} disabled={busy || anyRunning}>用旧流程开这一队</button>
                <StatusPill state={oldJob?.state} />
                {oldJob?.message && <span className="truncate text-[11.5px] text-ink-dim">{oldJob.message}</span>}
              </div>
              <LogPane lines={oldJob?.log ?? []} empty="旧流程还没有跑过" />
            </div>
          </details>
        </div>

        <div className="flex flex-col gap-3">
          <Section title={`队伍（${teams.length}）`} hint="每个母号一队。点一队看它做到哪一段，再点下面的「继续这一队」接着做。">
            <div className="max-h-[300px] overflow-auto">
              {teams.map(team => (
                <button
                  key={team.domain}
                  type="button"
                  onClick={() => pickTeam(team)}
                  className={`flex w-full flex-col gap-1 border-b border-line/60 px-1.5 py-1.5 text-left last:border-0 hover:bg-raised/50 ${team.domain === domain ? 'bg-raised' : ''}`}
                >
                  <span className="flex items-center justify-between gap-2">
                    <span className="truncate font-mono text-[11.5px]">{team.admin || team.domain}</span>
                    <span className={`shrink-0 text-[11px] ${team.complete ? 'text-emerald-400' : 'text-ink-faint'}`}>{team.state || '—'}</span>
                  </span>
                  <span className="flex flex-wrap gap-1">
                    {(team.progress || []).map(step => (
                      <span key={step.key} className={`rounded border px-1 text-[10.5px] ${step.done ? 'border-emerald-500/40 text-emerald-400' : 'border-line text-ink-faint'}`}>
                        {step.done ? '✓' : '·'} {step.label}
                      </span>
                    ))}
                  </span>
                </button>
              ))}
              {teams.length === 0 && <div className="py-3 text-center text-[12px] text-ink-faint">还没有队伍。左边填母号邮箱，点「开始」。</div>}
            </div>
          </Section>

          {domain && (
            <Section
              title={`这一队 · ${domain}`}
              badge={
                <span className="flex items-center gap-2">
                  {steps.length > 0 && <span className="text-[11px] text-ink-faint">{doneCount}/{steps.length}</span>}
                  <StatusPill state={stageJob?.state} />
                </span>
              }
            >
              <ol className="flex flex-col gap-2">
                {steps.map((step, index) => (
                  <li key={step.key} className="flex items-start gap-2 text-[12.5px]">
                    <span className={`mt-px flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-[11px] ${step.done ? 'bg-emerald-500/20 text-emerald-400' : 'bg-raised text-ink-faint'}`}>
                      {step.done ? '✓' : index + 1}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className={step.done ? 'text-ink' : 'text-ink-dim'}>{step.label}</span>
                      {step.detail && <span className="block break-words text-[11.5px] text-ink-faint">{step.detail}</span>}
                    </span>
                    {step.key === 'onboard' && (
                      <a
                        className="shrink-0 rounded border border-signal/60 px-1.5 py-0.5 text-[11px] text-signal transition-colors hover:bg-raised"
                        href={`/rotate/?domain=${encodeURIComponent(domain)}&pick=1`}
                      >
                        去上号
                      </a>
                    )}
                    {STEP_STAGE[step.key] && (
                      <button
                        type="button"
                        className="shrink-0 rounded border border-line px-1.5 py-0.5 text-[11px] text-ink-dim transition-colors hover:border-signal hover:text-ink disabled:cursor-not-allowed disabled:opacity-50"
                        disabled={busy || anyRunning}
                        onClick={() => runStage(STEP_STAGE[step.key])}
                        title={step.key === 'pay' && step.done ? '重新查一遍母号名下的团队；已经有团队就不会再付款' : '只做这一段'}
                      >
                        {step.done ? (step.key === 'pay' ? '核对' : '重做') : '只做这段'}
                      </button>
                    )}
                  </li>
                ))}
              </ol>
              {steps.length === 0 && <p className="text-[12px] text-ink-faint">这一队还没有记录。</p>}
              {(shown?.member_list?.length ?? 0) > 0 && (
                <details className="mt-3 text-[12px]">
                  <summary className="cursor-pointer text-ink-dim">这一队的成员 / SSO 用户（{shown?.member_list?.length} 个）</summary>
                  <ul className="mt-1.5 flex flex-col gap-0.5 font-mono text-[11.5px] text-ink-faint">
                    {shown?.member_list?.map((email: string) => {
                      const state = shown?.member_status?.[email]?.state
                      return <li key={email} className="break-all">{email}{state === 'joined' ? ' · 已进队' : state ? ` · ${state}` : ''}</li>
                    })}
                  </ul>
                  <p className="mt-1 text-[11.5px] text-ink-faint">登录密码 = 开队时填的 SSO 用户默认密码（没填就是「流程配置 → SSO」里的那个）。</p>
                </details>
              )}
              <div className="mt-3 flex flex-wrap items-center gap-2">
                <button type="button" className={buttonClass} disabled={busy || anyRunning} onClick={() => runStage('auto')}>继续这一队</button>
                <span className="text-[11.5px] text-ink-faint">从第一段没做完的开始</span>
              </div>
              {(steps.length ? steps : shown?.progress ?? []).find(step => step.key === 'pay')?.done && Number(shown?.seats?.standard ?? 0) > 0 && (
                <div className="mt-3 flex flex-wrap items-center gap-2 rounded-md border border-warn/60 bg-warn/10 p-3">
                  <span className="text-[12.5px] text-ink">
                    这一队现在是 高级 {Number(shown?.seats?.premium ?? 0)} 个 + 标准 {Number(shown?.seats?.standard ?? 0)} 个席位，标准席位还没升级成高级。
                  </span>
                  <button
                    type="button"
                    className={primaryClass}
                    disabled={busy || anyRunning}
                    onClick={() => runStage('upgrade')}
                    title="只把这一队现在的标准席位升级成高级席位，席位总数不变；按剩余天数补差价、真实扣款"
                  >
                    升级席位（标准 → 高级，补差价）
                  </button>
                </div>
              )}
              {(steps.length ? steps : shown?.progress ?? []).find(step => step.key === 'pay')?.done && (
                <div className="mt-3 rounded-md border border-signal/50 bg-raised/40 p-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <a className={`${primaryClass} px-5 py-2.5 text-[14px] font-semibold`} href={`/rotate/?domain=${encodeURIComponent(domain)}&pick=1`}>
                      上号：选择台子 →
                    </a>
                    <button
                      type="button"
                      className={buttonClass}
                      disabled={busy || anyRunning || (shown?.pool?.room ?? 1) <= 0}
                      onClick={() => runStage('add_members')}
                      title="生成邮箱、建好 SSO 用户和浏览器身份，放进备用；不登录、不占席位。换席位时直接从备用里拿"
                    >
                      增加成员（补到 {shown?.pool?.max ?? 8} 个）
                    </button>
                    <span className="text-[11.5px] text-ink-dim">
                      在队 {shown?.pool?.joined ?? 0} · 备用 {shown?.pool?.waiting ?? 0} · 名单 {shown?.pool?.listed ?? 0}/{shown?.pool?.max ?? 8}
                    </span>
                  </div>
                  <p className="mt-2 text-[11.5px] text-ink-faint">上号 = 选好台子后，成员自动登录进队、授权上到台子；用量跑满自动踢出，备用成员顶上。点了会打开「上号与监控」页。</p>
                </div>
              )}
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  className={buttonClass}
                  disabled={busy || anyRunning}
                  onClick={() => runStage('upgrade')}
                  title="只把这一队现在的标准席位升级成高级席位，席位总数不变；按剩余天数补差价、真实扣款。已经全是高级席位的不会付款"
                >
                  升级席位
                </button>
                <button
                  type="button"
                  className={buttonClass}
                  disabled={busy || !admin.includes('@') || takeover?.state === 'running'}
                  onClick={() => openBrowser(admin.trim().toLowerCase())}
                  title="把这个母号的浏览器以有界面的方式打开：可以看它停在哪、直接上手操作"
                >
                  {'打开浏览器（人工介入）'}
                </button>
                <span className="basis-full text-[11.5px] text-ink-faint">升级席位 = 只把标准席位换成高级席位（补差价，真实扣款）。</span>
              </div>
              {stageJob?.message && <p className="mt-2 break-words text-[11.5px] text-ink-dim">{stageJob.message}</p>}
              {(stageJob?.log?.length ?? 0) > 0 && <div className="mt-2"><LogPane lines={stageJob?.log ?? []} /></div>}
            </Section>
          )}

          <Note>
            <div className="font-medium text-ink">每个母号自动做什么</div>
            <ol className="mt-2 list-decimal space-y-1 pl-4">
              <li>注册母号：先用 Cloudflare 令牌把邮箱域名的收信配好，再按邮箱建固定指纹配置、收登录邮件注册；注册过的跳过</li>
              <li>建队付款：名下没有团队才建 Team、填卡付款（真实扣款）。付款分两次：付款页先订阅 2 个标准席位，订阅成功后再把席位升级到上面填的数（补差价）</li>
              <li>配 SSO：验证域名 → Custom SAML → 测试登录 → 开 JIT → 生成成员邮箱、建好 SSO 用户（默认密码）</li>
              <li>成员进队：这些 SSO 用户逐个登录，占满席位</li>
              <li>上架：勾了哪些平台就授权到哪些</li>
            </ol>
            <p className="mt-2">流程带起来的浏览器在后台、没有界面。哪一步卡住了，点「打开浏览器（人工介入）」：那个母号的浏览器会改成有界面的窗口打开，可以看、可以直接上手；这一批停在这个母号上，处理完原样再点「开始」，就在这个窗口里接着做。</p>
            <p className="mt-2">一个母号一个母号地做。某个母号中途失败会记下原因接着做下一个；原样再点一次「开始」，做完的跳过，没做完的从缺的那一段接着做，不会重复扣款。卡付不了款时整批停下。</p>
          </Note>
        </div>
      </div>
    </div>
  )
}
