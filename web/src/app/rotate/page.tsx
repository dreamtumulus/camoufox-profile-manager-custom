'use client'

import { useCallback, useEffect, useMemo, useState } from 'react'
import { Badge, ErrorNote, Field, FlowSteps, LogPane, Note, PageHeader, Section, StatusPill, buttonClass, inputClass, primaryClass, useInterval } from '@/components/automation-ui'
import { ONBOARD_PLATFORMS, automationAPI, type GlobalStatus, type MonitorRow, type TeamSummary } from '@/lib/automation-api'

/** One person on the rotation's board (engine: team_rotate.board). */
interface Person {
  name: string
  seat?: string
  five?: number | null
  week?: number | null
  from?: string
  onboard?: Record<string, boolean>
  accounts?: Record<string, string>
  at?: string
  money?: Record<string, [string, string][]>
  leaving?: boolean
  admin?: boolean
  dead?: string
  // swapped-out members only
  state?: string
  out_at?: string
  why?: string
}

interface Board {
  round?: number
  phase?: string
  people?: Person[]
  history?: Person[]
  joined_total?: number
  kicked_total?: number
  threshold?: number
  closing?: string
  next_check?: number
  platforms?: string[]
  spare?: number
  listed?: number
}

const LEVELS: Record<string, { label: string; tone: string }> = {
  ok: { label: '正常', tone: 'text-emerald-400' },
  warn: { label: '注意', tone: 'text-amber-400' },
  bad: { label: '异常', tone: 'text-red-400' },
  off: { label: '离线', tone: 'text-ink-faint' },
}

const bigButton = 'rounded-md bg-signal px-6 py-3 text-[15px] font-semibold text-white shadow-sm transition-opacity hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50'

export default function OnboardRotationPage() {
  const [teams, setTeams] = useState<TeamSummary[]>([])
  const [instances, setInstances] = useState<GlobalStatus[]>([])
  const [rows, setRows] = useState<MonitorRow[]>([])
  const [checkedAt, setCheckedAt] = useState('')
  const [domain, setDomain] = useState('')
  const [picking, setPicking] = useState(false)
  const [platforms, setPlatforms] = useState<string[]>([])
  const [interval, setInterval] = useState(20)
  const [threshold, setThreshold] = useState(95)
  const [maxMembers, setMaxMembers] = useState(0)
  const [adminLast, setAdminLast] = useState(true)
  const [replaceDead, setReplaceDead] = useState(true)
  const [onlyTeam, setOnlyTeam] = useState(true)
  const [stage, setStage] = useState<GlobalStatus | null>(null)
  const [logText, setLogText] = useState('')
  const [offset, setOffset] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [liveThreshold, setLiveThreshold] = useState<number | null>(null)
  const [swapCount, setSwapCount] = useState(1)
  // "添加已有队伍": a team that is already paid for and has SSO; only the three e-mail lists are typed in
  const [importing, setImporting] = useState(false)
  const [importAdmin, setImportAdmin] = useState('')
  const [importMembers, setImportMembers] = useState('')
  const [importSpares, setImportSpares] = useState('')
  const [importPassword, setImportPassword] = useState('')
  const [importSeats, setImportSeats] = useState(0)
  const [importRun, setImportRun] = useState<{ domain: string; status: GlobalStatus } | null>(null)
  // Platform accounts that exist in 流程配置; null while unknown. A box for a missing one cannot be ticked:
  // the engine would stop the run with "没配置平台".
  const [configured, setConfigured] = useState<string[] | null>(null)

  useEffect(() => {
    const query = new URLSearchParams(window.location.search)
    const wanted = (query.get('domain') || '').trim().toLowerCase()
    if (wanted) setDomain(wanted)
    if (query.get('pick')) setPicking(true)
    automationAPI.settings()
      .then(current => setConfigured(current.platforms.map(platform => platform.name)))
      .catch(() => setConfigured(null))
  }, [])

  const usable = useMemo(
    () => ONBOARD_PLATFORMS.filter(item => configured === null || configured.includes(item.section)),
    [configured],
  )
  // one configured platform: tick it for the user
  useEffect(() => {
    if (configured !== null && usable.length === 1) setPlatforms(current => (current.length ? current : [usable[0].key]))
  }, [configured, usable])
  const chosen = platforms.filter(key => usable.some(item => item.key === key))

  const load = useCallback(async () => {
    try {
      const [nextTeams, nextInstances] = await Promise.all([automationAPI.teams(), automationAPI.instances('team_rotate')])
      setTeams(nextTeams)
      setInstances(nextInstances)
      setDomain(current => current || nextInstances.find(item => item.state === 'running')?.instance || nextTeams[0]?.domain || '')
    } catch (loadError) {
      setError(String(loadError))
    }
  }, [])
  useInterval(load, 4000)

  const loadMonitor = useCallback(async () => {
    try {
      const view = await automationAPI.monitor()
      setRows(view.rows)
      setCheckedAt(view.checked_at)
    } catch (loadError) {
      setError(String(loadError))
    }
  }, [])
  useInterval(loadMonitor, 30000)

  const team = teams.find(item => item.domain === domain) || null
  const instance = instances.find(item => item.instance === domain) || null
  const running = instance?.state === 'running'
  const board = (instance?.progress || {}) as Board

  // the stage task of this team ("增加成员" runs as one): follow it until it ends
  useEffect(() => {
    if (!domain || stage?.state !== 'running') return
    const timer = window.setInterval(() => {
      automationAPI.globalStatus('team_stage', domain).then(next => { if (next) setStage(next) }).catch(() => undefined)
    }, 2500)
    return () => window.clearInterval(timer)
  }, [domain, stage?.state])
  useEffect(() => { setStage(null); setNotice(null) }, [domain])
  const importState = importRun?.status.state
  const importTarget = importRun?.domain
  useEffect(() => {
    if (!importTarget || importState !== 'running') return
    const timer = window.setInterval(() => {
      automationAPI.globalStatus('team_stage', importTarget).then(next => {
        if (!next) return
        setImportRun({ domain: importTarget, status: next })
        if (next.state === 'done' && !String(next.message || '').includes('只看')) {
          load().then(() => setDomain(importTarget)).catch(() => undefined)
        }
      }).catch(() => undefined)
    }, 1500)
    return () => window.clearInterval(timer)
  }, [importTarget, importState, load])

  useEffect(() => {
    if (!domain || !instance) return
    let cancelled = false
    automationAPI
      .globalLog('team_rotate', domain, offset)
      .then(chunk => {
        if (cancelled) return
        if (chunk.text) setLogText(previous => (previous + chunk.text).slice(-40000))
        if (typeof chunk.offset === 'number' && chunk.offset !== offset) setOffset(chunk.offset)
      })
      .catch(() => undefined)
    return () => { cancelled = true }
    // instance?.updated: poll again whenever the task reports something new
  }, [domain, offset, instance?.updated, instance?.id]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { setLogText(''); setOffset(0) }, [domain, instance?.id])

  const pool = team?.pool
  const seats = Number(team?.seats?.premium || 0) + Number(team?.seats?.standard || 0)
  const blockers: string[] = []
  if (team) {
    if (!['subscribed', 'done'].includes(team.status || '')) blockers.push('这一队还没付款建队')
    if (!team.sso?.ok) blockers.push('这一队还没配好 SSO（上号靠成员用 SSO 登录进队）')
    if (pool && pool.joined + pool.waiting === 0) blockers.push('这一队没有可用的成员：先点「增加成员」')
  }
  if (configured !== null && usable.length === 0) blockers.push('还没有配好账号的台子：到「流程配置 → 成员上架」填')

  const teamRows = useMemo(() => rows.filter(row => !row.archived && inTeam(row.email, domain)), [rows, domain])
  const shownRows = onlyTeam && domain ? teamRows : rows.filter(row => !row.archived)
  const byEmail = useMemo(() => {
    const map = new Map<string, MonitorRow[]>()
    for (const row of rows) {
      if (row.archived) continue
      map.set(row.email, [...(map.get(row.email) || []), row])
    }
    return map
  }, [rows])

  // Who holds a seat now. While (or after) a rotation ran it is the rotation's own board; before that, the team record.
  const people: Person[] = useMemo(() => {
    if (board.people) return board.people
    if (!team) return []
    return team.members
      .filter(name => ['joined', 'leaving'].includes(team.member_status?.[name]?.state || ''))
      .map(name => {
        const info = team.member_status[name] || {}
        const onboard: Record<string, boolean> = {}
        for (const [platform, result] of Object.entries(info.onboard || {})) onboard[platform] = Boolean(result?.ok)
        return { name, seat: info.seat, at: info.at, onboard, leaving: info.state === 'leaving' }
      })
  }, [board.people, team])
  const history: Person[] = useMemo(() => {
    if (board.history) return board.history
    if (!team) return []
    return team.members
      .filter(name => ['kicked', 'left'].includes(team.member_status?.[name]?.state || ''))
      .map(name => {
        const info = team.member_status[name] || {}
        return { name, state: info.state, out_at: info.kicked_at || info.left_at || '', why: info.why || '', at: info.at }
      })
  }, [board.history, team])

  const spent = totalSpent([...people, ...history], teamRows)
  // Manual swap: the running task marks these members as leaving whatever their usage; a spare takes each seat
  // (the old member is only removed when the new one is about to click SSO).
  const swapOut = async (names: string[]) => {
    const everyone = names.length === 1 && names[0] === 'all'
    const text = everyone
      ? `把现在席位上的号全部换下，进入下一轮？\n\n备用成员会一个个登录进队、上到台子；每个新成员走到点 SSO 之前，才把对应的旧成员踢出团队。备用不够的席位不会踢。`
      : `把 ${names.join('、')} 换下？\n\n备用成员走到点 SSO 之前才踢它；没有备用就不踢。`
    if (!window.confirm(text)) return
    setBusy(true)
    setError(null)
    try {
      await automationAPI.updateRotate(domain, { swap: names })
      setNotice(everyone ? '已通知上号任务：全部换下，进入下一轮（几秒内开始，进度看下面的日志）' : `已通知上号任务：换下 ${names.join('、')}`)
      await load()
    } catch (swapError) {
      setError(String(swapError))
    } finally {
      setBusy(false)
    }
  }

  const swapFullest = async (count: number) => {
    if (!domain || count < 1) return
    if (!window.confirm(`把用量最高的 ${count} 个席位换下？\n\n按 5 小时 / 7 天里高的那个从高到低挑；每个席位等替补成员走到 SSO 登录那一步才踢，没有替补的不踢。`)) return
    setBusy(true)
    setError(null)
    try {
      await automationAPI.updateRotate(domain, { swap_top: count })
      setNotice(`已经交给上号任务：换下用量最高的 ${count} 个席位。进度看下面的上号日志。`)
    } catch (swapError) {
      setError(String(swapError))
    } finally {
      setBusy(false)
    }
  }

  const importList = (text: string) => text.split(/[\s,;，；]+/).map(item => item.trim().toLowerCase()).filter(item => item.includes('@'))
  const importDomain = importAdmin.trim().toLowerCase().split('@')[1] || ''

  async function importTeam(dryRun: boolean) {
    const admin = importAdmin.trim().toLowerCase()
    if (!admin.includes('@') || !importDomain) {
      setError('母号邮箱要填完整（例如 admin@example.com）')
      return
    }
    setBusy(true)
    setError(null)
    try {
      const started = await automationAPI.runTeamStage(importDomain, {
        stage: 'import',
        admin_email: admin,
        domain: importDomain,
        member_emails: importList(importMembers),
        spare_emails: importList(importSpares),
        seats: importSeats,
        idp_password: importPassword,
        dry_run: dryRun,
      })
      setImportRun({ domain: importDomain, status: started })
    } catch (importError) {
      setError(String(importError))
    } finally {
      setBusy(false)
    }
  }

  const applyThreshold = async (value: number) => {
    setBusy(true)
    setError(null)
    try {
      const result = await automationAPI.updateRotate(domain, { threshold: value })
      setNotice(result.changed?.length ? `换人门槛已改成 ${value}%，正在跑的任务马上按新的算` : `换人门槛本来就是 ${value}%`)
      await load()
    } catch (thresholdError) {
      setError(String(thresholdError))
    } finally {
      setBusy(false)
    }
  }

  const onboarded = people.filter(person => Object.values(person.onboard || {}).some(Boolean) || (byEmail.get(person.name) || []).length > 0).length

  async function start(dryRun: boolean) {
    if (!domain) return setError('先在左边选一队')
    if (!chosen.length) return setError('至少勾一个台子：上到哪里，用量也从那里读')
    setBusy(true)
    setError(null)
    try {
      await automationAPI.startRotate({
        domain,
        interval,
        threshold,
        max_members: maxMembers,
        admin_last: adminLast,
        replace_dead: replaceDead,
        platforms: chosen,
        dry_run: dryRun,
        afk: false,
      })
      setPicking(false)
      setNotice(dryRun ? '只查看：已经开始，结果在下面的日志里（不开浏览器、不踢人）' : '已经开始上号：下面可以看每个席位的上号情况和用量')
      await load()
    } catch (startError) {
      setError(String(startError))
    } finally {
      setBusy(false)
    }
  }

  async function stop() {
    if (!domain) return
    setBusy(true)
    try {
      await automationAPI.stopRotate(domain)
      await load()
    } catch (stopError) {
      setError(String(stopError))
    } finally {
      setBusy(false)
    }
  }

  async function addMembers() {
    if (!team) return
    setBusy(true)
    setError(null)
    try {
      const started = await automationAPI.runTeamStage(team.domain, {
        stage: 'add_members',
        admin_email: team.admin,
        domain: team.domain,
        join_mode: team.join_mode || 'sso',
        add: 0,
      })
      setStage(started)
    } catch (addError) {
      setError(String(addError))
    } finally {
      setBusy(false)
    }
  }

  async function testTelegram() {
    setBusy(true)
    try {
      const result = await automationAPI.telegramTest()
      setNotice(result.ok ? 'Telegram 测试消息已发出' : null)
      setError(result.ok ? null : `Telegram 返回失败：${JSON.stringify(result.result)}`)
    } catch (testError) {
      setError(String(testError))
    } finally {
      setBusy(false)
    }
  }

  const logLines = logText ? logText.split('\n').slice(-400) : (instance?.log ?? [])
  const countdown = board.next_check ? Math.max(0, Math.round(board.next_check - Date.now() / 1000)) : null

  return (
    <div className="p-6">
      <FlowSteps current="rotate" />
      <PageHeader
        title="上号与监控"
        subtitle="选一队 → 点「上号」选台子 → 成员自动登录进队、授权上到台子 → 用量跑满（或号在台子上停了）自动踢出，备用成员顶上。"
        actions={
          <span className="flex items-center gap-3">
            <button type="button" className={primaryClass} onClick={() => setImporting(true)} title="母号已经付好款、配好 SSO：填母号 / 子号 / 替补邮箱就能上号">＋ 添加已有队伍</button>
            <StatusPill state={instance?.state} />
          </span>
        }
      />
      <ErrorNote message={error} />
      {notice && <div className="mb-3 rounded-md border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-[12.5px] text-emerald-300">{notice}</div>}

      <div className="grid gap-4 lg:grid-cols-[260px_minmax(0,1fr)]">
        <div className="overflow-hidden rounded-md border border-line self-start">
          <div className="border-b border-line bg-raised/60 px-3 py-2 text-[12px] text-ink-dim">队伍</div>
          <div className="max-h-[560px] overflow-auto">
            {teams.map(item => {
              const live = instances.find(one => one.instance === item.domain)
              return (
                <button
                  key={item.domain}
                  type="button"
                  onClick={() => setDomain(item.domain)}
                  className={`flex w-full flex-col gap-0.5 border-b border-line px-3 py-2 text-left last:border-0 hover:bg-raised/50 ${domain === item.domain ? 'bg-raised' : ''}`}
                >
                  <span className="flex items-center justify-between gap-2">
                    <span className="truncate font-mono text-[12px]">{item.domain}</span>
                    {live?.state === 'running' && <span className="shrink-0 rounded-full border border-signal/50 px-1.5 text-[10.5px] text-signal">上号中</span>}
                  </span>
                  <span className="text-[11px] text-ink-faint">
                    {item.state || '—'} · 在队 {item.pool?.joined ?? 0} · 备用 {item.pool?.waiting ?? 0}
                  </span>
                </button>
              )
            })}
            {teams.length === 0 && <div className="px-3 py-6 text-center text-[12px] text-ink-faint">还没有队伍：到「① 开队」开一队，或者点下面添加一队已经付好款的</div>}
          </div>
          <button type="button" className="w-full border-t border-line px-3 py-2 text-left text-[12px] text-signal hover:bg-raised/50" onClick={() => setImporting(true)}>
            ＋ 添加已有队伍（已付款 + 已配 SSO）
          </button>
        </div>

        <div className="flex min-w-0 flex-col gap-4">
          {!team && <Note>先在左边选一队。</Note>}

          {team && (
            <div className="rounded-md border border-signal/50 bg-raised/40 p-4">
              <div className="flex flex-wrap items-center justify-between gap-4">
                <div className="min-w-0">
                  <div className="font-mono text-[15px] font-semibold">{team.domain}</div>
                  <div className="mt-1 text-[12.5px] text-ink-dim">
                    {running
                      ? <>正在上号 · 第 {board.round ?? '—'} 轮 · {board.phase || '—'}{countdown !== null && ` · ${countdown} 秒后再查用量`}{board.platforms?.length ? ` · 台子：${board.platforms.join('、')}` : ''}</>
                      : <>母号 {team.admin || '—'} · 席位 {seats || '—'} · 在队 {pool?.joined ?? 0} · 备用 {pool?.waiting ?? 0} / 名单 {pool?.listed ?? 0}（最多 {pool?.max ?? 8}）</>}
                  </div>
                  {board.closing && running && <div className="mt-1 text-[12px] text-amber-300">收尾中：{board.closing}</div>}
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {(pool?.room ?? 0) > 0 && (
                    <button type="button" className={buttonClass} onClick={addMembers} disabled={busy || stage?.state === 'running'} title="生成邮箱、建好 SSO 用户和浏览器身份，放进备用；不登录、不占席位">
                      {stage?.state === 'running' ? '正在增加成员…' : `增加成员（补到 ${pool?.max ?? 8} 个）`}
                    </button>
                  )}
                  {running ? (
                    <button type="button" className={`${buttonClass} px-5 py-2.5 text-[14px]`} onClick={stop} disabled={busy}>停止上号</button>
                  ) : (
                    <button type="button" className={bigButton} onClick={() => setPicking(true)} disabled={busy || blockers.length > 0}>上号：选择台子</button>
                  )}
                </div>
              </div>
              {!running && blockers.length > 0 && (
                <ul className="mt-3 list-disc pl-5 text-[12.5px] text-amber-300">
                  {blockers.map(text => <li key={text}>{text}</li>)}
                </ul>
              )}
              {stage && stage.state !== 'running' && (
                <div className={`mt-3 text-[12.5px] ${stage.state === 'done' ? 'text-emerald-300' : 'text-red-300'}`}>增加成员：{stage.message || stage.state}</div>
              )}
              {!running && instance && <div className="mt-3 text-[12.5px] text-ink-dim">上一次上号：{instance.message || instance.state}</div>}
            </div>
          )}

          {team && (
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
              <Tile label="在队 / 席位" value={`${people.filter(person => !person.admin).length} / ${seats || '—'}`} />
              <Tile label="已上到台子" value={String(onboarded)} />
              <Tile label="备用还剩" value={String(board.spare ?? pool?.waiting ?? 0)} tone={(board.spare ?? pool?.waiting ?? 0) === 0 ? 'text-amber-400' : undefined} />
              <Tile label="已经换下" value={String(history.length)} />
              <Tile label="这一队跑了" value={spent} />
            </div>
          )}

          {team && (
            <Section title="席位上的号" badge={<Badge ok={null}>{running ? `到 ${board.threshold ?? threshold}% 换下` : '没在上号'}</Badge>}
              action={running ? (
                <span className="flex flex-wrap items-center gap-2">
                  <span className="flex items-center gap-1 text-[11.5px] text-ink-dim">
                    到
                    <input
                      type="number" min={1} max={100} className={`${inputClass} w-[64px] py-1`}
                      value={liveThreshold ?? board.threshold ?? threshold}
                      onChange={event => setLiveThreshold(Number(event.target.value) || 95)}
                    />
                    % 换下
                    <button type="button" className={buttonClass} disabled={busy || (liveThreshold ?? board.threshold) === board.threshold} onClick={() => applyThreshold(liveThreshold ?? 95)}>改门槛</button>
                  </span>
                  <span className="flex items-center gap-1 text-[11.5px] text-ink-dim">
                    换下最满的
                    <input
                      type="number" min={1} max={Math.max(1, people.filter(person => !person.admin && !person.leaving).length)} className={`${inputClass} w-[56px] py-1`}
                      value={swapCount}
                      onChange={event => setSwapCount(Math.max(1, Math.floor(Number(event.target.value)) || 1))}
                    />
                    个
                    <button type="button" className={buttonClass} disabled={busy || people.filter(person => !person.admin && !person.leaving).length === 0} onClick={() => swapFullest(swapCount)} title="按用量从高到低挑这么多个席位换成替补成员">换下</button>
                  </span>
                  <button type="button" className={primaryClass} disabled={busy || people.filter(person => !person.admin && !person.leaving).length === 0} onClick={() => swapOut(['all'])} title="不看用量，把席位上的号全部换成备用成员">
                    全部换下，进入下一轮
                  </button>
                </span>
              ) : undefined} hint="谁占着席位、上到了哪个台子、5 小时 / 7 天用量跑到多少、在台子上花了多少。">
              <div className="overflow-x-auto">
                <table className="w-full text-[12px]">
                  <thead className="text-left text-ink-dim">
                    <tr>
                      <th className="px-2 py-1.5">成员</th>
                      <th className="px-2 py-1.5">席位</th>
                      <th className="px-2 py-1.5">台子</th>
                      <th className="px-2 py-1.5">5 小时</th>
                      <th className="px-2 py-1.5">7 天</th>
                      <th className="px-2 py-1.5">金额</th>
                      <th className="px-2 py-1.5">状态</th>
                      <th className="px-2 py-1.5"></th>
                    </tr>
                  </thead>
                  <tbody>
                    {people.map(person => {
                      const seen = byEmail.get(person.name) || []
                      const five = person.five ?? maxOf(seen.map(row => row.five))
                      const week = person.week ?? maxOf(seen.map(row => row.week))
                      return (
                        <tr key={person.name} className="border-t border-line align-top">
                          <td className="px-2 py-1.5 font-mono">{person.name}{person.admin ? '（母号）' : ''}</td>
                          <td className="px-2 py-1.5 text-ink-dim">{seatText(person.seat)}</td>
                          <td className="px-2 py-1.5">{onboardText(person, seen)}</td>
                          <td className="px-2 py-1.5"><Meter value={five} limit={board.threshold ?? threshold} /></td>
                          <td className="px-2 py-1.5"><Meter value={week} limit={board.threshold ?? threshold} /></td>
                          <td className="px-2 py-1.5 text-ink-dim">{moneyText(person, seen)}</td>
                          <td className="px-2 py-1.5">{stateText(person, seen)}</td>
                          <td className="px-2 py-1.5 text-right">
                            {running && !person.admin && !person.leaving && (
                              <button type="button" className={buttonClass} disabled={busy} onClick={() => swapOut([person.name])} title="不看用量，现在就把这个号换成备用成员">换下</button>
                            )}
                            {person.leaving && <span className="text-[11.5px] text-ink-faint">等新成员到位</span>}
                          </td>
                        </tr>
                      )
                    })}
                    {people.length === 0 && <tr><td colSpan={8} className="px-2 py-6 text-center text-ink-faint">还没有成员进队：点上面的「上号：选择台子」，成员会自动登录进队再上到台子</td></tr>}
                  </tbody>
                </table>
              </div>
            </Section>
          )}

          {team && history.length > 0 && (
            <Section title="换下来的号" badge={<Badge ok={null}>{history.length} 个</Badge>} hint="用量跑满、或者在台子上停了被踢出团队的成员；它们在台子上的账号还留着。">
              <div className="overflow-x-auto">
                <table className="w-full text-[12px]">
                  <thead className="text-left text-ink-dim">
                    <tr>
                      <th className="px-2 py-1.5">成员</th>
                      <th className="px-2 py-1.5">换下时间</th>
                      <th className="px-2 py-1.5">原因</th>
                      <th className="px-2 py-1.5">5 小时 / 7 天</th>
                      <th className="px-2 py-1.5">金额</th>
                    </tr>
                  </thead>
                  <tbody>
                    {history.map(person => (
                      <tr key={person.name} className="border-t border-line">
                        <td className="px-2 py-1.5 font-mono">{person.name}</td>
                        <td className="px-2 py-1.5 text-ink-dim">{person.out_at || '—'}</td>
                        <td className="max-w-[320px] truncate px-2 py-1.5 text-ink-dim" title={person.why}>{person.why || (person.state === 'left' ? '已经不在团队里' : '—')}</td>
                        <td className="px-2 py-1.5 tabular-nums">{percent(person.five)} / {percent(person.week)}</td>
                        <td className="px-2 py-1.5 text-ink-dim">{moneyText(person, byEmail.get(person.name) || [])}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Section>
          )}

          <Section
            title="台子上的号"
            badge={<Badge ok={null}>上次检查 {checkedAt || '—'}</Badge>}
            hint="各个台子报回来的账号状态、用量和金额（每 30 秒读一次）。状态从正常变异常时按「流程配置 → 监控告警」发 Telegram。"
          >
            <div className="mb-2 flex flex-wrap items-center gap-3 text-[12.5px]">
              {(['ok', 'warn', 'bad', 'off'] as const).map(level => (
                <span key={level} className="text-ink-dim">{LEVELS[level].label} <b className={LEVELS[level].tone}>{shownRows.filter(row => row.level === level).length}</b></span>
              ))}
              <label className="ml-auto flex items-center gap-1.5 text-ink-dim">
                <input type="checkbox" checked={onlyTeam} onChange={event => setOnlyTeam(event.target.checked)} />
                只看这一队
              </label>
              <button type="button" className={buttonClass} onClick={loadMonitor} disabled={busy}>刷新</button>
              <button type="button" className={buttonClass} onClick={testTelegram} disabled={busy}>发告警测试消息</button>
              <a className="text-signal hover:underline" href="/suite-settings/#monitor">告警设置</a>
            </div>
            <div className="max-h-[360px] overflow-auto">
              <table className="w-full text-[12px]">
                <thead className="text-left text-ink-dim">
                  <tr>
                    <th className="px-2 py-1.5">邮箱</th>
                    <th className="px-2 py-1.5">台子</th>
                    <th className="px-2 py-1.5">状态</th>
                    <th className="px-2 py-1.5">5 小时</th>
                    <th className="px-2 py-1.5">7 天</th>
                    <th className="px-2 py-1.5">金额</th>
                    <th className="px-2 py-1.5">说明</th>
                  </tr>
                </thead>
                <tbody>
                  {shownRows.map((row, index) => (
                    <tr key={`${row.email}-${row.platform}-${row.account_id}-${index}`} className="border-t border-line">
                      <td className="px-2 py-1.5 font-mono">{row.email}</td>
                      <td className="px-2 py-1.5">{row.platform}{row.tag ? ` · ${row.tag}` : ''}</td>
                      <td className={`px-2 py-1.5 ${LEVELS[row.level]?.tone || ''}`}>{row.label || LEVELS[row.level]?.label || row.level}</td>
                      <td className="px-2 py-1.5 tabular-nums">{percent(row.five)}</td>
                      <td className="px-2 py-1.5 tabular-nums">{percent(row.week)}</td>
                      <td className="px-2 py-1.5 text-ink-dim">{rowMoney(row.money)}</td>
                      <td className="max-w-[340px] truncate px-2 py-1.5 text-ink-faint" title={row.detail}>{row.detail || '—'}</td>
                    </tr>
                  ))}
                  {shownRows.length === 0 && (
                    <tr><td colSpan={7} className="px-2 py-6 text-center text-ink-faint">{onlyTeam && domain ? '这一队还没有号上到台子' : '台子上还没有号'}</td></tr>
                  )}
                </tbody>
              </table>
            </div>
          </Section>

          {team && (
            <Section title="上号日志" hint="每一轮做了什么：核对成员、谁登录进队、上到哪个台子、用量、踢了谁。">
              <LogPane lines={logLines} empty="还没有上号过" />
            </Section>
          )}
        </div>
      </div>

      {importing && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4" role="dialog" aria-modal="true" aria-label="添加已有队伍">
          <div className="max-h-[92vh] w-full max-w-[620px] overflow-auto rounded-lg border border-line bg-surface p-5 shadow-xl">
            <h2 className="text-[16px] font-semibold">添加已有队伍</h2>
            <p className="mt-1 text-[12.5px] text-ink-dim">
              母号已经付好款、配好 SSO 的队伍：填三样邮箱就行。这一步只登记（建浏览器身份、备好 SSO 用户），不付款、不登录、不踢人；
              登记完在左边选中这一队，点「上号：选择台子」开始。以后要再加子号 / 替补，用同一个母号再填一次，原来的不动。
            </p>
            <div className="mt-4 grid gap-3">
              <Field label="母号邮箱" hint={importDomain ? `队伍域名：${importDomain}` : '团队管理员的邮箱'}>
                <input className={inputClass} value={importAdmin} onChange={event => setImportAdmin(event.target.value)} placeholder="admin@example.com" autoFocus />
              </Field>
              <Field label={`子号邮箱（占席位、上到台子）${importList(importMembers).length ? ` · ${importList(importMembers).length} 个` : ''}`} hint="一行一个，或者用逗号 / 空格隔开；数量不限">
                <textarea className={`${inputClass} h-[110px] font-mono`} value={importMembers} onChange={event => setImportMembers(event.target.value)} placeholder={'a1@example.com\na2@example.com'} />
              </Field>
              <Field label={`替补邮箱（不占席位，子号用满了换上来）${importList(importSpares).length ? ` · ${importList(importSpares).length} 个` : ''}`} hint="可以不填；数量不限">
                <textarea className={`${inputClass} h-[110px] font-mono`} value={importSpares} onChange={event => setImportSpares(event.target.value)} placeholder={'b1@example.com\nb2@example.com'} />
              </Field>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="SSO 登录密码" hint="成员在 SSO 登录页用的密码；留空 = 用系统默认密码">
                  <input className={inputClass} type="password" value={importPassword} onChange={event => setImportPassword(event.target.value)} autoComplete="new-password" />
                </Field>
                <Field label="席位数" hint="0 = 按子号个数记；实际空位以团队里查到的为准">
                  <input className={inputClass} type="number" min={0} value={importSeats} onChange={event => setImportSeats(Math.max(0, Math.floor(Number(event.target.value)) || 0))} />
                </Field>
              </div>
            </div>
            {error && <div className="mt-3 rounded-md border border-red-500/40 bg-red-500/10 px-3 py-2 text-[12.5px] text-red-300" role="alert">{error}</div>}
            {importRun && (
              <div className={`mt-3 rounded-md border px-3 py-2 text-[12.5px] ${importRun.status.state === 'running' ? 'border-line text-ink-dim' : importRun.status.state === 'done' ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300' : 'border-red-500/40 bg-red-500/10 text-red-300'}`}>
                {importRun.status.state === 'running' ? `正在登记 ${importRun.domain}…` : (importRun.status.message || importRun.status.state)}
              </div>
            )}
            <div className="mt-5 flex flex-wrap items-center justify-end gap-2">
              <button type="button" className={buttonClass} onClick={() => setImporting(false)} disabled={busy}>关闭</button>
              <button type="button" className={buttonClass} onClick={() => importTeam(true)} disabled={busy || importRun?.status.state === 'running' || importList(importMembers).length === 0} title="只算一遍会登记什么，什么都不建">先看一下</button>
              <button type="button" className={`${primaryClass} px-5 py-2 text-[14px]`} onClick={() => importTeam(false)} disabled={busy || importRun?.status.state === 'running' || !importDomain || importList(importMembers).length === 0}>
                添加这一队
              </button>
            </div>
          </div>
        </div>
      )}

      {picking && team && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4" role="dialog" aria-modal="true" aria-label="选择台子">
          <div className="w-full max-w-[560px] rounded-lg border border-line bg-surface p-5 shadow-xl">
            <h2 className="text-[16px] font-semibold">上号：选择台子</h2>
            <p className="mt-1 text-[12.5px] text-ink-dim">
              <span className="font-mono">{team.domain}</span>：席位 {seats || '—'} 个，在队 {pool?.joined ?? 0} 个，备用 {pool?.waiting ?? 0} 个。勾上要上的台子（可以勾多个），成员会一个台子授权一次。
            </p>
            <div className="mt-4 grid gap-2 sm:grid-cols-2">
              {ONBOARD_PLATFORMS.map(item => {
                const missing = configured !== null && !configured.includes(item.section)
                const ticked = platforms.includes(item.key) && !missing
                return (
                  <label
                    key={item.key}
                    className={`flex items-center gap-2 rounded-md border px-3 py-2.5 text-[13.5px] ${missing ? 'border-line text-ink-faint' : ticked ? 'border-signal bg-raised' : 'border-line hover:border-signal/50'}`}
                    title={missing ? '「流程配置 → 成员上架」里还没有这个台子的账号' : undefined}
                  >
                    <input
                      type="checkbox"
                      disabled={missing}
                      checked={ticked}
                      onChange={event => setPlatforms(current => (event.target.checked ? [...current, item.key] : current.filter(key => key !== item.key)))}
                    />
                    <span className="font-medium">{item.label}</span>
                    {missing && <span className="ml-auto text-[11px]">没配账号</span>}
                  </label>
                )
              })}
            </div>
            {configured !== null && usable.length === 0 && (
              <p className="mt-2 text-[12.5px] text-amber-300">一个台子的账号都还没配：<a className="text-signal hover:underline" href="/suite-settings/#platforms">去配</a></p>
            )}
            <details className="mt-4 rounded-md border border-line px-3 py-2 text-[12.5px]">
              <summary className="cursor-pointer text-ink-dim">换人的规则（一般不用改）</summary>
              <div className="mt-3 grid grid-cols-2 gap-3">
                <Field label="多久查一次用量（秒）">
                  <input type="number" min={10} className={inputClass} value={interval} onChange={event => setInterval(Number(event.target.value) || 20)} />
                </Field>
                <Field label="用量到 % 换下">
                  <input type="number" min={1} max={100} className={inputClass} value={threshold} onChange={event => setThreshold(Number(event.target.value) || 95)} />
                </Field>
                <Field label="这次最多用几个新成员" hint="0 = 不限，备用用完为止">
                  <input type="number" min={0} className={inputClass} value={maxMembers} onChange={event => setMaxMembers(Number(event.target.value) || 0)} />
                </Field>
                <Field label="号在台子上停了（封禁等）" hint="换 = 当成跑完了，踢出换下一个">
                  <select className={inputClass} value={replaceDead ? 'yes' : 'no'} onChange={event => setReplaceDead(event.target.value === 'yes')}>
                    <option value="yes">换下一个</option>
                    <option value="no">不管，只看用量</option>
                  </select>
                </Field>
                <Field label="备用用完后母号自己顶上" hint="母号也占一个席位上到台子（不会被踢）">
                  <select className={inputClass} value={adminLast ? 'yes' : 'no'} onChange={event => setAdminLast(event.target.value === 'yes')}>
                    <option value="yes">是</option>
                    <option value="no">否</option>
                  </select>
                </Field>
              </div>
            </details>
            <div className="mt-5 flex flex-wrap items-center justify-end gap-2">
              <button type="button" className={buttonClass} onClick={() => setPicking(false)} disabled={busy}>取消</button>
              <button type="button" className={buttonClass} onClick={() => start(true)} disabled={busy || chosen.length === 0} title="只读记录和台子上的用量，不开浏览器、不踢人">只查看</button>
              <button type="button" className={`${primaryClass} px-5 py-2 text-[14px]`} onClick={() => start(false)} disabled={busy || chosen.length === 0}>
                开始上号{chosen.length ? `（${chosen.length} 个台子）` : ''}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

function Tile({ label, value, tone }: { label: string; value: string; tone?: string }) {
  return (
    <div className="rounded-md border border-line bg-surface px-3 py-2">
      <div className="text-[11.5px] text-ink-faint">{label}</div>
      <div className={`text-[18px] font-semibold tabular-nums ${tone || ''}`}>{value}</div>
    </div>
  )
}

function Meter({ value, limit }: { value?: number | null; limit: number }) {
  if (value == null) return <span className="text-ink-faint">—</span>
  const tone = value > limit ? 'bg-red-500' : value >= limit * 0.8 ? 'bg-amber-400' : 'bg-emerald-500'
  return (
    <span className="flex items-center gap-2">
      <span className="h-1.5 w-16 overflow-hidden rounded-full bg-raised">
        <span className={`block h-full ${tone}`} style={{ width: `${Math.min(100, Math.max(0, value))}%` }} />
      </span>
      <span className="tabular-nums">{Math.round(value)}%</span>
    </span>
  )
}

function inTeam(email: string, domain: string): boolean {
  if (!domain) return false
  const host = email.split('@').pop() || ''
  return host === domain || host.endsWith(`.${domain}`)
}

function maxOf(values: (number | null | undefined)[]): number | null {
  const known = values.filter((value): value is number => typeof value === 'number')
  return known.length ? Math.max(...known) : null
}

function percent(value?: number | null): string {
  return value == null ? '—' : `${Math.round(value)}%`
}

function seatText(seat?: string): string {
  if (!seat) return '—'
  if (seat === 'team_tier_1') return '高级'
  if (seat === 'team_standard') return '标准'
  return seat
}

function onboardText(person: Person, seen: MonitorRow[]): React.ReactNode {
  const marks = Object.entries(person.onboard || {})
  if (marks.length === 0 && seen.length === 0) return <span className="text-ink-faint">还没上</span>
  if (marks.length === 0) return seen.map(row => row.platform).join('、')
  return marks.map(([label, ok]) => (
    <span key={label} className={`mr-2 ${ok ? 'text-emerald-400' : 'text-amber-300'}`}>{ok ? '✓' : '…'} {label}</span>
  ))
}

function stateText(person: Person, seen: MonitorRow[]): React.ReactNode {
  const bad = seen.find(row => row.level === 'bad')
  if (person.dead || bad) return <span className="text-red-400" title={person.dead || bad?.detail}>在台子上停了{bad?.label ? `（${bad.label}）` : ''}</span>
  if (person.leaving) return <span className="text-amber-300">跑满了，等新成员来换</span>
  if (seen.length) return <span className={LEVELS[seen[0].level]?.tone || ''}>{seen[0].label || '在跑'}</span>
  return <span className="text-ink-dim">在队</span>
}

function moneyText(person: Person, seen: MonitorRow[]): string {
  const parts = Object.entries(person.money || {}).map(([label, items]) => `${label}：${items.map(([name, value]) => `${name} ${value}`).join(' · ')}`)
  if (parts.length) return parts.join('；')
  const fromRows = seen.map(row => rowMoney(row.money)).filter(text => text !== '—')
  return fromRows.join('；') || '—'
}

function rowMoney(money?: string): string {
  if (!money) return '—'
  try {
    const items = JSON.parse(money) as [string, string][]
    return items.map(([label, value]) => `${label} ${value}`).join(' · ') || '—'
  } catch {
    return '—'
  }
}

/** Dollars a team has run through on the platforms: per account the largest "$…" figure it reports (累计 ≥ 今日). */
function totalSpent(people: Person[], rows: MonitorRow[]): string {
  const dollars = (text: string) => {
    const found = /\$\s*([\d,]+(?:\.\d+)?)/.exec(text)
    return found ? Number(found[1].replace(/,/g, '')) : 0
  }
  const largest = (items: [string, string][]) => Math.max(0, ...items.map(([, value]) => dollars(value)))
  // the rotation's board and the monitor name a platform differently, so one source per person: the board when it has figures
  const spent = new Map<string, number>()
  for (const person of people) {
    const figures = Object.values(person.money || {})
    if (figures.length) spent.set(person.name, figures.reduce((sum, items) => sum + largest(items), 0))
  }
  const fromRows = new Map<string, number>()
  for (const row of rows) {
    if (spent.has(row.email)) continue
    try {
      fromRows.set(row.email, (fromRows.get(row.email) ?? 0) + largest(JSON.parse(row.money || '[]') as [string, string][]))
    } catch { /* not money */ }
  }
  const total = [...spent.values(), ...fromRows.values()].reduce((sum, value) => sum + value, 0)
  return spent.size + fromRows.size === 0 ? '—' : `$${total.toFixed(2)}`
}
