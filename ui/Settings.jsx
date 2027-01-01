import React, { useEffect, useRef, useState } from 'react'
import { Channel, invoke } from '@tauri-apps/api/core'
import { version } from '../src-tauri/tauri.conf.json'
import { updateController } from './update.js'
import { HubSettings, useHubActive } from './MindHub.jsx'

function invokeUpdater(command, args, onProgress) {
  return invoke(command, onProgress ? { ...args, progress: new Channel(onProgress) } : args)
}

export function Settings({ blocked, onInstall }) {
  const dialog = useRef(null)
  const safe = useRef(false)
  const hubActive = useHubActive()
  safe.current = !blocked && !hubActive
  const [latest, setLatest] = useState(null)
  const [control] = useState(() => updateController({
    getItem: key => localStorage.getItem(key),
    setItem: (key, value) => localStorage.setItem(key, value)
  }, invokeUpdater, setLatest, () => safe.current))
  const state = latest || control.snapshot()
  const installing = state.phase === 'installing'
  const locked = !['idle', 'available', 'error'].includes(state.phase)
  useEffect(() => {
    const timer = setTimeout(() => {
      if (!dialog.current?.open) control.run('auto')
    }, 4000)
    return () => clearTimeout(timer)
  }, [control])
  useEffect(() => { onInstall(installing) }, [installing, onInstall])
  return <>
    <button className="settings" onClick={() => dialog.current.showModal()} aria-haspopup="dialog">
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
        <path d="M9.6 2h4.8l.7 2.5 2.1 1.2 2.5-.6 2.4 4.1-1.8 1.9v2l1.8 1.8-2.4 4.1-2.5-.6-2.1 1.2-.7 2.4H9.6l-.7-2.4-2.1-1.2-2.5.6-2.4-4.1 1.8-1.8v-2L1.9 9.2l2.4-4.1 2.5.6 2.1-1.2Z"/>
        <circle cx="12" cy="12" r="3.5"/>
      </svg>设置
      {['available','installed'].includes(state.phase) && <i aria-label="更新通知" />}
    </button>
    <dialog ref={dialog} className="about" aria-labelledby="about-title">
      <div className="aboutHeader"><h2 id="about-title">设置与版本</h2>
        <button className="dismiss" aria-label="关闭" onClick={() => dialog.current.close()}>×</button>
      </div>
      <div className="aboutRow"><span>版本 <b>v{version}</b></span>
        <button className="soft" disabled={locked} onClick={() => control.run('manual')}>
          {state.phase === 'checking' ? '检查中…' : '检查更新'}
        </button>
      </div>
      <div className="aboutRow"><span id="auto-label">自动更新</span>
        <button role="switch" className="switch" aria-checked={state.enabled}
          aria-labelledby="auto-label" disabled={installing} onClick={() => control.toggle(!state.enabled)}><i /></button>
      </div>
      <p className="hint">{state.enabled ? '启动时自动检查并安装已签名的新版本。' : '已关闭自动更新，仍可手动检查和安装。'}</p>
      {state.message && <div role="status" className={'updateStatus ' + state.phase}>
        <span>{state.message}</span>
        {state.phase === 'available' && <button className="primary" disabled={blocked}
          onClick={() => control.run('install')}>立即更新</button>}
      </div>}
      <HubSettings disabled={blocked || installing} dismiss={() => dialog.current.close()}/>
    </dialog>
  </>
}
