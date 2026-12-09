'use client'

import { useCallback, useEffect, useMemo, useState } from 'react'

import { ErrorNote, Field, LogPane, Note, PageHeader, StatusPill, buttonClass, inputClass, primaryClass, useInterval } from '@/components/automation-ui'
import { automationAPI, parseEmailList, type GlobalStatus, type IdentityView, type TeamSummary } from '@/lib/automation-api'

const PLATFORMS = [
  { key: 'ccmax_s1', label: 'ccmax S1' },
  { key: 'suphive', label: 'suphive' },
  { key: 'ccgateways', label: 'ccgateways' },
  { key: 'distill5', label: 'D5 (distill5)' },
]

export default function OpenTeamPage() {
  const [identities, setIdentities] = useState<IdentityView[]>([])
  const [teams, setTeams] = useState<TeamSummary[]>([])
  const [admin, setAdmin] = useState('')
  const [members, setMembers] = useState('')
  const [seats, setSeats] = useState(3)
  const [standard, setStandard] = useState(0)
  const [joinMode, setJoinMode] = useState<'sso' | 'invite'>('sso')
  const [platforms, setPlatforms] = useState<string[]>(['ccmax_s1'])
  const [proxyText, setProxyText] = useState('')
  const [rotate, setRotate] = useState(false)
  const [consoleCredits, setConsoleCredits] = useState(false)
  const [dryRun, setDryRun] = useState(false)
  const [resume, setResume] = useState('')
  const [job, setJob] = useState<GlobalStatus | null>(null)
  const [stageDomain, setStageDomain] = useState('')
  const [stageStages, setStageStages] = useState<{ key: string; label: string; done: boolean; detail: string }[]>([])
  const [stageJob, setStageJob] = useState<GlobalStatus | null>(null)
  const [stepStart, setStepStart] = useState(1)
  const [stepStop, setStepStop] = useState(11)
  const [ssoPhase, setSsoPhase] = useState<'all' | 'setup' | 'finish'>('all')
  const [stageCount, setStageCount] = useState(0)
  const [motherProxy, setMotherProxy] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const [list, nextTeams, defaults, nextJob] = await Promise.all([
        automationAPI.identities(),
        automationAPI.teams(),
        automationAPI.scriptDefaults('domain_fill').catch(() => ({ values: {} as Record<string, unknown> })),
        automationAPI.globalStatus('domain_fill'),
      ])
      setIdentities(list)
      setTeams(nextTeams)
      setJob(nextJob)
      if (stageDomain) {
        const [stages, stageStatus] = await Promise.all([
          automationAPI.teamStages(stageDomain),
          automationAPI.globalStatus('team_stage', stageDomain),
        ])
        setStageStages(stages.stages)
        setStageJob(stageStatus)
      }
      if (!proxyText) {
        const pool = (defaults.values?.member_proxies as string) || ''
        if (pool) setProxyText(pool)
      }
    } catch (loadError) {
      setError(String(loadError))
    }
  }, [proxyText])

  useInterval(load, 5000)

  async function runStage(stage: 'auto' | 'login' | 'inspect' | 'domain' | 'admin' | 'sso' | 'members' | 'onboard') {
    const domain = stageDomain || (admin.includes('@') ? admin.split('@').pop() || '' : '')
    if (!admin) {
      setError('先选母号')
      return
    }
    if (!domain) {
      setError('给队伍域名（或先选母号）')
      return
    }
    setBusy(true)
    setError(null)
    setStageDomain(domain)
    try {
      const started = await automationAPI.runTeamStage(domain, {
        stage,
        admin_email: admin,
        domain,
        member_emails: memberList,
        join_mode: joinMode,
        count: stageCount,
        seats,
        seats_standard: standard,
        start: stepStart,
        stop: stepStop,
        phase: ssoPhase,
        platforms,
        dry_run: dryRun,
        proxy: motherProxy,
        assume_sso: stage === 'members',
      })
      setStageJob(started)
    } catch (stageError) {
      setError(String(stageError))
    } finally {
      setBusy(false)
    }
  }

  const mothers = useMemo(
    () => identities.filter(item => (item.note || '').startsWith('母号·已注册') || (item.group || '') === '母号'),
    [identities],
  )
  const memberList = parseEmailList(members)

  useEffect(() => {
    if (!admin && mothers.length) setAdmin(mothers[0].email || mothers[0].name)
  }, [admin, mothers])

  useEffect(() => {
    const count = Math.max(2, Math.min(50, memberList.length || 3))
    if (memberList.length) setSeats(count)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [members])

  async function start() {
    if (!admin) {
      setError('先选母号')
      return
    }
    if (!memberList.length) {
      setError('先粘贴成员邮箱列表')
      return
    }
    setBusy(true)
    setError(null)
    try {
      const started = await automationAPI.openTeam({
        admin_email: admin,
        member_emails: memberList,
        seats,
        seats_standard: standard,
        platforms,
        member_proxies: proxyText,
        join_mode: joinMode,
        rotate,
        console_credits: consoleCredits,
        dry_run: dryRun,
        resume,
      })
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
      await automationAPI.cancelGlobal('domain_fill')
    } catch (stopError) {
      setError(String(stopError))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="p-6">
      <PageHeader
        title="开 team 车"
        subtitle="选母号（按邮箱）→ 粘成员邮箱列表 → 订阅席位 → 配 SSO → 成员 SSO 进队 → 上架平台。会真实扣款。"
        actions={
          <>
            <StatusPill state={job?.state} />
            {job?.state === 'running' || stageJob?.state === 'running' ? (
              <button type="button" className={buttonClass} onClick={stop} disabled={busy}>停止</button>
            ) : (
              <>
                <button type="button" className={primaryClass} onClick={() => runStage('auto')} disabled={busy}>
                  已付款：配 SSO + 拉成员
                </button>
                <button type="button" className={buttonClass} onClick={start} disabled={busy}>
                  新开一队并订阅（扣款）
                </button>
              </>
            )}
          </>
        }
      />

      <ErrorNote message={error} />

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_360px]">
        <div className="flex flex-col gap-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="母号邮箱（直接输入）" hint="已经注册/已经付过款的母号；没有本地身份会自动按这个邮箱建一个">
              <input
                className={inputClass}
                list="mother-emails"
                value={admin}
                onChange={event => setAdmin(event.target.value)}
                placeholder="mother@yourdomain.com"
                spellCheck={false}
              />
              <datalist id="mother-emails">
                {mothers.map(item => <option key={item.name} value={item.email || item.name} />)}
              </datalist>
            </Field>
            <Field label="接着做中断的一队（可选）" hint="选了就只做这一队，沿用它的席位和记录">
              <select className={inputClass} value={resume} onChange={event => setResume(event.target.value)}>
                <option value="">不接着做，开新队</option>
                {teams.map(team => (
                  <option key={team.domain} value={team.domain}>{team.domain}（{team.state || '未完成'}）</option>
                ))}
              </select>
            </Field>
          </div>

          <Field label={`成员邮箱列表（${memberList.length} 个，一行一个）`} hint="已经是 Claude 账号的邮箱；每个邮箱一个固定指纹配置，用 SSO 进队。多出来的当备用，轮换时顶上。">
            <textarea className={`${inputClass} h-[160px] font-mono`} value={members} onChange={event => setMembers(event.target.value)} spellCheck={false} placeholder={'member1@domain.com\nmember2@domain.com'} />
          </Field>

          <div className="grid gap-3 sm:grid-cols-4">
            <Field label="高级席位">
              <input type="number" min={0} max={50} className={inputClass} value={seats} onChange={event => setSeats(Number(event.target.value) || 0)} />
            </Field>
            <Field label="标准席位">
              <input type="number" min={0} max={50} className={inputClass} value={standard} onChange={event => setStandard(Number(event.target.value) || 0)} />
            </Field>
            <Field label="成员怎么进队" hint="SSO 需要 domain-ops 服务和 IdP 白名单；没有就走邀请链接">
              <select className={inputClass} value={joinMode} onChange={event => setJoinMode(event.target.value as 'sso' | 'invite')}>
                <option value="sso">SSO 登录</option>
                <option value="invite">邀请链接（Join team）</option>
              </select>
            </Field>
            <Field label="只查看（不扣款）">
              <select className={inputClass} value={dryRun ? 'yes' : 'no'} onChange={event => setDryRun(event.target.value === 'yes')}>
                <option value="no">否，真实执行</option>
                <option value="yes">是</option>
              </select>
            </Field>
            <Field label="配好 SSO 后启动轮换">
              <select className={inputClass} value={rotate ? 'yes' : 'no'} onChange={event => setRotate(event.target.value === 'yes')}>
                <option value="no">不启动</option>
                <option value="yes">启动（用量满了踢换）</option>
              </select>
            </Field>
          </div>

          <div className="grid gap-2">
            <span className="text-[12.5px] text-ink-dim">上架平台（轮换的用量从这些平台读）</span>
            <div className="flex flex-wrap gap-3 text-[12.5px]">
              {PLATFORMS.map(item => (
                <label key={item.key} className="flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={platforms.includes(item.key)}
                    onChange={event => setPlatforms(current => event.target.checked ? [...current, item.key] : current.filter(key => key !== item.key))}
                  />
                  {item.label}
                </label>
              ))}
            </div>
          </div>

          <Field label="成员代理池（一行一条，一队用一条）" hint="来自引擎 config/member_proxies.txt；这里改了会整份替换池子。">
            <textarea className={`${inputClass} h-[110px] font-mono`} value={proxyText} onChange={event => setProxyText(event.target.value)} spellCheck={false} />
          </Field>

          <label className="flex items-center gap-2 text-[12.5px] text-ink-dim">
            <input type="checkbox" checked={consoleCredits} onChange={event => setConsoleCredits(event.target.checked)} />
            配好 SSO 后在 Console 买 API 额度（真实扣款）
          </label>

          {job?.message && <Note>{job.message}</Note>}
          <LogPane lines={job?.log ?? []} empty="还没有开始过" />
        </div>

        <div className="flex flex-col gap-3">
          <div className="rounded-md border border-line p-3">
            <div className="mb-2 flex items-center justify-between text-[12.5px] font-medium">
              <span>分段执行（每一段都能单独跑）</span>
              <span className="text-[11px] text-ink-faint">{stageDomain || '选一队'}</span>
            </div>
            <div className="mb-2 grid grid-cols-2 gap-2">
              <Field label="队伍域名">
                <input className={inputClass} value={stageDomain} onChange={event => setStageDomain(event.target.value)} placeholder="自动取母号域名" />
              </Field>
              <Field label="让几个成员进队（0=席位）">
                <input type="number" min={0} className={inputClass} value={stageCount} onChange={event => setStageCount(Number(event.target.value) || 0)} />
              </Field>
              <Field label="母号从第几步开始">
                <input type="number" min={1} className={inputClass} value={stepStart} onChange={event => setStepStart(Number(event.target.value) || 1)} />
              </Field>
              <Field label="做到第几步（0=最后）">
                <input type="number" min={0} className={inputClass} value={stepStop} onChange={event => setStepStop(Number(event.target.value) || 0)} />
              </Field>
              <Field label="SSO 段">
                <select className={inputClass} value={ssoPhase} onChange={event => setSsoPhase(event.target.value as 'all' | 'setup' | 'finish')}>
                  <option value="all">全做</option>
                  <option value="setup">只第一段</option>
                  <option value="finish">只第二段</option>
                </select>
              </Field>
              <Field label="母号代理（新建身份时写入）" hint="socks5://user:pass@host:port 或 http://…；留空 = 走本机网络">
                <input className={inputClass} value={motherProxy} onChange={event => setMotherProxy(event.target.value)} placeholder="socks5://…" spellCheck={false} />
              </Field>
              <Field label="当前状态">
                <div className="px-1 py-1 text-[11.5px] text-ink-dim">{stageStages.filter(item => item.done).length}/{stageStages.length || 5} 段完成</div>
              </Field>
            </div>
            <div className="flex flex-wrap gap-2">
              <button type="button" className={primaryClass} disabled={busy} onClick={() => runStage('members')}>只拉成员（SSO 已配好）</button>
              <button type="button" className={buttonClass} disabled={busy} onClick={() => runStage('login')}>登录母号</button>
              <button type="button" className={buttonClass} disabled={busy} onClick={() => runStage('auto')}>SSO + 拉成员（用我的 authentik）</button>
              <button type="button" className={buttonClass} disabled={busy} onClick={() => runStage('inspect')}>只看状态</button>
              <button type="button" className={buttonClass} disabled={busy} onClick={() => runStage('domain')}>配域名解析</button>
              <button type="button" className={buttonClass} disabled={busy} onClick={() => runStage('admin')}>母号段</button>
              <button type="button" className={buttonClass} disabled={busy} onClick={() => runStage('sso')}>配 SSO</button>
              <button type="button" className={buttonClass} disabled={busy} onClick={() => runStage('members')}>拉成员</button>
              <button type="button" className={buttonClass} disabled={busy} onClick={() => runStage('onboard')}>上架</button>
              {stageJob?.state === 'running' && (
                <button type="button" className={buttonClass} disabled={busy} onClick={() => automationAPI.cancelGlobal('team_stage', stageDomain)}>停止这一段</button>
              )}
            </div>
            <div className="mt-2 flex flex-col gap-1 text-[11.5px]">
              {stageStages.map(item => (
                <div key={item.key} className="flex items-start gap-2">
                  <span className={item.done ? 'text-emerald-400' : 'text-ink-faint'}>{item.done ? '✓' : '·'}</span>
                  <span className="text-ink-dim">{item.label}</span>
                  <span className="truncate text-ink-faint" title={item.detail}>{item.detail}</span>
                </div>
              ))}
              {stageStages.length === 0 && <span className="text-ink-faint">还没有这一队的记录；先跑「母号段」或「配 SSO」。</span>}
            </div>
            {stageJob?.message && <div className="mt-1 text-[11.5px] text-ink-dim">{stageJob.message}</div>}
          </div>

          <LogPane lines={stageJob?.log ?? []} empty="这一段还没有跑过" />

          <Note>
            <div className="font-medium text-ink">这一队会做什么</div>
            <ol className="mt-2 list-decimal space-y-1 pl-4">
              <li>母号登录 → 建 Team → 付款页填卡 → 订阅（真实扣款）</li>
              <li>配置 SSO（验证域名 → Custom SAML → 测试登录 → 开 JIT）</li>
              <li>成员逐个建配置、SSO 登录进队、占席位</li>
              <li>勾了平台就上架（ccmax / suphive / ccgateways / D5）</li>
              <li>勾了轮换就交给「团队轮换」继续踢换</li>
            </ol>
          </Note>
          <Note>
            <div className="font-medium text-ink">已有的队 {teams.length}</div>
            <div className="mt-1 max-h-[220px] space-y-1 overflow-auto">
              {teams.map(team => (
                <div key={team.domain} className="flex items-center justify-between gap-2 border-b border-line/60 py-1 last:border-0">
                  <span className="truncate font-mono text-[11.5px]">{team.domain}</span>
                  <span className="shrink-0 text-[11px] text-ink-faint">{team.state || '—'} · {team.members.length} 人</span>
                </div>
              ))}
              {teams.length === 0 && <div className="text-ink-faint">还没有</div>}
            </div>
          </Note>
          <Note>管理员的卡从「设置 → 卡库」来；没有卡就用 secrets.ini 的 [team_billing]。</Note>
        </div>
      </div>
    </div>
  )
}
