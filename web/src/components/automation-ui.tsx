'use client'

import { useEffect, useRef, useState } from 'react'

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: string; actions?: React.ReactNode }) {
  return (
    <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="text-[18px] font-semibold tracking-tight">{title}</h1>
        {subtitle && <p className="mt-1 text-[12.5px] text-ink-dim">{subtitle}</p>}
      </div>
      <div className="flex items-center gap-2">{actions}</div>
    </div>
  )
}

export function ErrorNote({ message }: { message: string | null }) {
  if (!message) return null
  return <div className="mb-3 rounded-md border border-red-500/40 bg-red-500/10 px-3 py-2 text-[12.5px] text-red-300">{message}</div>
}

export function Note({ children }: { children: React.ReactNode }) {
  return <div className="rounded-md border border-line bg-raised/40 px-3 py-2 text-[12.5px] text-ink-dim">{children}</div>
}

export function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="flex flex-col gap-1 text-[12.5px]">
      <span className="text-ink-dim">{label}</span>
      {children}
      {hint && <span className="text-[11.5px] text-ink-faint">{hint}</span>}
    </label>
  )
}

export const inputClass =
  'rounded-md border border-line bg-surface px-2.5 py-1.5 text-[12.5px] text-ink outline-none focus:border-signal'
export const buttonClass =
  'rounded-md border border-line bg-raised px-3 py-1.5 text-[12.5px] text-ink transition-colors hover:border-signal disabled:cursor-not-allowed disabled:opacity-50'
export const primaryClass =
  'rounded-md bg-signal px-3 py-1.5 text-[12.5px] font-medium text-white transition-opacity hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50'

export function LogPane({ lines, empty = '还没有日志' }: { lines: string[]; empty?: string }) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const node = ref.current
    if (node) node.scrollTop = node.scrollHeight
  }, [lines])
  return (
    <div ref={ref} className="h-[300px] overflow-auto rounded-md border border-line bg-[#0f1115] p-3 font-mono text-[11.5px] leading-relaxed text-[#c9d1d9]">
      {lines.length === 0 ? <div className="text-[#6b7280]">{empty}</div> : lines.map((line, index) => <div key={index} className="whitespace-pre-wrap break-all">{line}</div>)}
    </div>
  )
}

export function StatusPill({ state }: { state?: string }) {
  const tone =
    state === 'running' ? 'text-signal border-signal/50' : state === 'done' ? 'text-emerald-400 border-emerald-500/40' : state === 'failed' ? 'text-red-400 border-red-500/40' : 'text-ink-faint border-line'
  return <span className={`rounded-full border px-2 py-0.5 text-[11px] ${tone}`}>{state || '未运行'}</span>
}

export function usePolling(callback: () => void, ms: number) {
  const saved = useRef(callback)
  saved.current = callback
  useEffect(() => {
    void saved.current()
    const timer = window.setInterval(() => void saved.current(), ms)
    return () => window.clearInterval(timer)
  }, [ms])
}

export function useInterval(callback: () => void | Promise<void>, ms: number) {
  const saved = useRef(callback)
  saved.current = callback
  const [ready, setReady] = useState(false)
  useEffect(() => {
    void saved.current()
    setReady(true)
    const timer = window.setInterval(() => void saved.current(), ms)
    return () => window.clearInterval(timer)
  }, [ms])
  return ready
}
