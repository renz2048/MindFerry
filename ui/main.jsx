import React, { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { invoke } from '@tauri-apps/api/core'
import './style.css'
import { Settings } from './Settings.jsx'

const names = { codex: 'Codex', zcode: 'ZCode' }
const icons = {
  folder: 'M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z',
  swap: 'M3 7h17l-4-4M21 17H4l4 4',
  arrow: 'M3 12h18m-7-7 7 7-7 7',
  refresh: 'M20 10a8 8 0 1 0-1 7M20 4v6h-6',
  chat: 'M20 15a3 3 0 0 1-3 3H9l-5 3V6a3 3 0 0 1 3-3h10a3 3 0 0 1 3 3ZM8 9h8M8 13h5',
  memory: 'M12 3 2 8l10 5 10-5ZM2 12l10 5 10-5M2 16l10 5 10-5',
  shield: 'M12 2 4 5v6q0 7 8 11 8-4 8-11V5ZM8 12l3 3 5-6',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5 6 6',
  check: 'M4 12l5 5L20 6', close: 'M6 6l12 12M6 18 18 6'
}
function Icon({ name, size = 17 }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={icons[name]} /></svg>
}
function Brand() {
  return <div className="brand"><svg width="34" height="34" viewBox="0 0 36 36" aria-hidden="true">
    <path d="M2 16 33 4 24 31 16 22 9 27 10 19Z" fill="#cff392"/>
    <path d="M10 19 33 4 16 22 9 27Z" fill="#60bb96"/></svg>MindFerry</div>
}
function Agent({ name }) {
  return <span className="agent"><i className={name}>{name === 'codex' ? '›_' : 'Z'}</i>{names[name]}</span>
}

const empty = { chats: [], memories: [], warnings: [] }
const request = params => invoke('exchange', { request: params })
function App() {
  const [origin, setOrigin] = useState('codex')
  const [projects, setProjects] = useState([])
  const [project, setProject] = useState(null)
  const [detail, setDetail] = useState(empty)
  const [tab, setTab] = useState('chats')
  const [focused, setFocused] = useState(null)
  const [selected, setSelected] = useState({ chats: [], memories: [] })
  const [search, setSearch] = useState('')
  const [busy, setBusy] = useState(false)
  const [installing, setInstalling] = useState(false)
  const [error, setError] = useState('')
  const [modal, setModal] = useState(null)
  const [result, setResult] = useState(null)
  const target = origin === 'codex' ? 'zcode' : 'codex'
  const total = selected.chats.length + selected.memories.length
  const visible = detail[tab].filter(x => x.title.toLowerCase().includes(search.trim().toLowerCase()))
  const ready = project && detail.revision
  const current = visible.find(x => x.id === focused) || visible[0]
  const params = { origin, path: project?.path, ...selected }
  const action = selected.chats.length ? '共享记忆' : selected.memories.length ? '同步记忆' : '同步项目'
  async function perform(fn) {
    setBusy(true); setError('')
    try { await fn() } catch (e) { setError(String(e)) } finally { setBusy(false) }
  }
  function reset() {
    setSelected({ chats: [], memories: [] }); setTab('chats'); setSearch('')
    setDetail(empty); setFocused(null); setResult(null); setModal(null)
  }
  async function loadProject(item, from) {
    reset(); setProject(item || null)
    if (item) setDetail(await request({ action: 'inspect', origin: from, path: item.path }))
  }
  function refresh(from = origin, keep = true) {
    perform(async () => {
      reset(); setProject(null); setProjects([]); setOrigin(from)
      const list = await request({ action: 'projects', origin: from })
      setProjects(list)
      const next = list.find(p => keep && p.path === project?.path) || list.find(p => p.name === 'MindFerry')
      await loadProject(next, from)
    })
  }
  useEffect(() => { refresh() }, [])
  useEffect(() => {
    const close = event => { if (event.key === 'Escape' && !busy) { setModal(null); setResult(null); setError('') } }
    window.addEventListener('keydown', close)
    return () => window.removeEventListener('keydown', close)
  }, [busy])
  function toggle(ids, checked) {
    const picked = new Set(selected[tab])
    ids.forEach(id => checked ? picked.add(id) : picked.delete(id))
    setSelected({ ...selected, [tab]: [...picked] })
  }
  function preview() {
    perform(async () => setModal(await request({ ...params, action: 'preview', revision: detail.revision })))
  }
  function confirm() {
    perform(async () => {
      const reply = await request({ ...params, action: 'confirm', token: modal.token })
      setModal(null); setResult(reply)
      setDetail({ ...detail, exists: true })
      setSelected({ chats: [], memories: [] })
    })
  }
  const errorBox = error && <div role="alert" className="error">{error}</div>
  return <div className="app">
    <aside>
      <Brand />
      <div className="sideLabel">来源项目 <span>{projects.length}</span></div>
      <nav>
        {projects.map(p => <button key={p.path} title={p.path} disabled={busy}
          className={project?.path === p.path ? 'active' : ''}
          onClick={() => perform(() => loadProject(p, origin))}>
          <Icon name="folder" /><span>{p.name}</span></button>)}
        {!projects.length && <p>{busy ? '正在读取…' : '没有可用的本机项目'}</p>}
      </nav>
      <Settings blocked={busy || !!modal || !!result || total > 0} onInstall={setInstalling}/>
      <div className="privacy"><Icon name="shield" />会话仅在本机传输</div>
    </aside>
    <main>
      <header>
        <span className="muted">同步方向</span>
        <div className="direction"><Agent name={origin} /><Icon name="arrow" /><Agent name={target} /></div>
        <button className="soft" disabled={busy} onClick={() => refresh(target, false)}><Icon name="swap" />交换方向</button>
        <button className="refresh" disabled={busy} onClick={() => refresh()}><Icon name="refresh" />刷新</button>
      </header>
      {!modal && errorBox}
      {!project ? <section className="blank"><Icon name="folder" size={38} />
        <h2>{busy ? '正在读取项目' : '选择来源项目'}</h2>
        <p>从左侧选择 {names[origin]} 项目，查看可以同步到 {names[target]} 的会话和记忆。</p></section> :
      <>
        <div className="project">
          <div><h1>{project.name}</h1><div className="path" title={project.path}>{project.path}</div></div>
          {ready && <span className={'pill ' + (detail.exists ? 'exists' : '')}>
            {detail.exists ? names[target] + ' 已有此项目' : '将在 ' + names[target] + ' 新建项目'}</span>}
        </div>
        {detail.warnings.length > 0 && <div className="error">{detail.warnings.join(' · ')}</div>}
        <section className="panels">
          <div className="items">
            <div className="tabs">{['chats', 'memories'].map(key =>
              <button key={key} className={tab === key ? 'on' : ''} onClick={() => {
                setTab(key); setSearch(''); setFocused(null)
              }}><Icon name={key === 'chats' ? 'chat' : 'memory'}/>{key === 'chats' ? '会话' : '记忆'}
                <small>{detail[key].length}</small></button>)}</div>
            <label className="search"><Icon name="search" /><input placeholder="搜索标题" value={search} onChange={e => setSearch(e.target.value)} /></label>
            {!!visible.length && <label className="selectAll"><input type="checkbox"
              checked={visible.every(x => selected[tab].includes(x.id))}
              onChange={e => toggle(visible.map(x => x.id), e.target.checked)} />全选当前列表</label>}
            <div className="scroll">
              {visible.map(x => <div key={x.id} className={'row ' + (x === current ? 'focus' : '')}>
                <input aria-label={'选择 ' + x.title} type="checkbox" checked={selected[tab].includes(x.id)}
                  onChange={e => { toggle([x.id], e.target.checked); setFocused(x.id) }} />
                <button title={x.title} onClick={() => setFocused(x.id)}><b>{x.title}</b>
                  <small>{x.messages ? x.stamp + '  ·  ' + x.messages.length + ' 条消息' : x.text.length + ' 字'}</small></button>
              </div>)}
              {!visible.length && <div className="empty">{busy ? '正在读取…' : search ? '没有匹配的标题' : '暂无' + (tab === 'chats' ? '可见会话' : '项目记忆')}</div>}
            </div>
          </div>
          <div className="preview">
            <div className="previewTitle"><span>内容预览</span>{current && <small>{selected[tab].includes(current.id) ? '已选择' : '仅预览'}</small>}</div>
            <article key={current?.id}>
              {current ? <>
                <h3>{current.title}</h3>
                {current.messages ? current.messages.map(([role, body], i) => <div className="message" key={i}>
                  <strong><i className={role === '用户' ? 'user' : ''} />{role === '用户' ? '你' : names[origin]}</strong><p>{body}</p>
                </div>) : <p>{current.text}</p>}
              </> : <div className="empty">选择一条记录查看正文</div>}
            </article>
          </div>
        </section>
        <footer>
          <div><b>已选 {selected.chats.length} 条会话 · {selected.memories.length} 条记忆</b>
            <small>{total ? '先预览导入清单，确认后才会写入。' : detail.exists ? '项目已关联，勾选会话或记忆即可继续。' : '不勾选内容时，仅关联原项目目录。'}</small>
          </div>
          <button className="primary" disabled={installing || busy || !ready || (!total && detail.exists)}
            onClick={preview}>{busy ? '正在处理…' : action}<Icon name="arrow" /></button>
        </footer>
      </>}
    </main>
    {(modal || result) && <div className="overlay"><div className="dialog" role="dialog" aria-modal="true">
      {modal ? <>
        <h2>确认同步到 {names[target]}</h2>
        <p className="summary">{project.name} · {modal.repair ? '修复 Codex 侧栏归属' : modal.added ? '关联原目录' : '使用已有项目'}</p>
        <div className="review">
          <div>新增 {modal.count} 条会话 · 共享 {selected.memories.length} 条记忆 · 跳过 {modal.skipped} 个重复项</div>
          {modal.titles.map((t, i) => <p key={i}>{t}</p>)}
          {detail.memories.filter(m => selected.memories.includes(m.id)).map(m => <p key={m.id}>记忆 · {m.title}</p>)}
        </div>
        <p>项目文件留在原目录。勾选的记忆会写入目标记忆库，并作为背景加入每条新会话。只选记忆时，将创建一条项目记忆会话。</p>
        <p>请先完全退出 {names[target]}。写入前会在本机备份相关数据库，备份和导入内容均为明文。</p>
        {errorBox}
        <div className="actions"><button disabled={busy} onClick={() => { setModal(null); setError('') }}>取消</button>
          <button className="primary" disabled={busy} onClick={confirm}>{busy ? '处理中…' : modal.count || modal.added ? '确认同步' : modal.repair ? '确认修复' : '确认无变化'}</button></div>
      </> : <>
        <h2>{result.backup ? '同步完成' : '内容已是最新'}</h2>
        <p>{result.added ? '已关联项目目录。' : ''}新增 {result.count} 条会话。重新打开 {names[target]}，在「{project.name}」中查看。</p>
        {result.backup && <div className="review">本地备份<p>{result.backup}</p></div>}
        <div className="actions"><button className="primary" onClick={() => refresh()}>完成</button></div>
      </>}
    </div></div>}
  </div>
}
createRoot(document.getElementById('root')).render(<App />)
