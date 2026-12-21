'use client'

import { useEffect } from 'react'

/** Platform monitoring now lives on the same page as onboarding and rotation; old links land there. */
export default function PlatformMonitorRedirect() {
  useEffect(() => { window.location.replace('/rotate/') }, [])
  return <div className="p-6 text-[12.5px] text-ink-dim">平台监控已经并进「上号与监控」，正在跳转…</div>
}
