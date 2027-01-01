import React, { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { invoke } from '@tauri-apps/api/core'
import './style.css'
import { Settings } from './Settings.jsx'
import { Groups, WslProject } from './Groups.jsx'
import { HubButton, MindHubProvider } from './MindHub.jsx'

const names = { codex: 'Codex', zcode: 'ZCode' }
const icons = {
  cloud: 'M6 18a4.5 4.5 0 0 1-.5-9A6.7 6.7 0 0 1 18 8a5 5 0 0 1 0 10Z',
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

const modes = {
  wsl: ['WSL 原目录', '单次导入使用 WSL 原目录，需保持发行版运行。要在本机磁盘上工作并继续会话，请选择「在 Codex 本机接续」。'],
  bind: ['本地项目 · Docker 挂载', 'Codex 将使用容器绑定的本机目录，修改会反映到挂载的文件中。'],
  remote: ['远程项目 · SSH', 'Codex 将使用远程主机和原目录。首次连接可能需要在 Codex 配置 SSH 登录。不会复制凭据。']
}
const keyOf = p => p?.remoteId || p?.path
function ProjectIcon({ project }) {
  if (!project.remoteId) return <Icon name="folder" />
  return <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.8" strokeLinecap="round" aria-hidden="true">
    <path d={icons.cloud}/>
    {!project.connected && <path d="M3 3L21 21" stroke="#ff7878" strokeWidth="2.8"/>}
  </svg>
}

function DeviceDetails({ project, detail, busy, onRead, onContinue }) {
  const [type, description] = modes[project.mode]
  return <section className="devicePanel">
    <div className="deviceHeader"><ProjectIcon project={project}/><b>{project.device}</b>
      <small>{project.connected ? '已连接' : project.containerRunning ? '无可用挂载' : '未连接'}</small></div>
    <dl>
      <dt>设备目录</dt><dd>{project.path || '暂无目录信息'}</dd>
      <dt>同步为</dt><dd>{type}</dd>
      <dt>Codex 项目</dt><dd>{detail.targetName || project.targetName}</dd>
      {project.connected && <><dt>{project.mode === 'remote' ? '远程主机' : '本地目录'}</dt>
        <dd>{project.mode === 'remote' ? project.device : project.destination}</dd></>}
    </dl>
    <p>{project.connected ? description : project.reason}</p>
    {project.connected && project.continueId && <button className="primary" disabled={busy}
      onClick={onContinue}>在 Codex 本机接续<Icon name="arrow"/></button>}
    {detail.revision && <div className="deviceRead">
      <button className="soft" disabled={busy} onClick={onRead}><Icon name="chat"/>
        {detail.loaded ? '返回会话和记忆' : busy ? '正在读取…' : '读取会话和记忆'}</button>
      <small>{project.mode === 'remote' ? '通过 SSH 读取预览，选中的内容将写入远端 Codex。' :
        '从设备读取预览，选中的内容将写入本机 Codex。'}</small>
    </div>}
  </section>
}

const empty = { chats: [], memories: [], warnings: [] }
const request = params => invoke('exchange', { request: params })
function SingleImport({ onGroups }) {
  const [origin, setOrigin] = useState('codex')
  const [projects, setProjects] = useState([])
  const [project, setProject] = useState(null)
  const [detail, setDetail] = useState(empty)
  const [showDevice, setShowDevice] = useState(true)
  const [tab, setTab] = useState('chats')
  const [focused, setFocused] = useState(null)
  const [selected, setSelected] = useState({ chats: [], memories: [] })
  const [search, setSearch] = useState('')
  const [busy, setBusy] = useState(false)
  const [installing, setInstalling] = useState(false)
  const [error, setError] = useState('')
  const [modal, setModal] = useState(null)
  const [result, setResult] = useState(null)
  const [wsl, setWsl] = useState(null)
  const send = (op, args) => request({ action: 'groups', op, ...args })
  const continueLocal = () => perform(async () => setWsl(await send('wslPreview', { source: project.continueId })))
  const target = origin === 'codex' ? 'zcode' : 'codex'
  const total = selected.chats.length + selected.memories.length
  const visible = detail[tab].filter(x => x.title.toLowerCase().includes(search.trim().toLowerCase()))
  const ready = project && detail.revision
  const current = visible.find(x => x.id === focused) || visible[0]
  const params = { origin, path: project?.path, remoteId: project?.remoteId, ...selected }
  const action = selected.chats.length ? (project?.remoteId ? '同步所选' : '共享记忆') :
    selected.memories.length ? '同步记忆' : '同步项目'
  async function perform(fn) {
    setBusy(true); setError('')
    try { await fn() } catch (e) { setError(String(e)) } finally { setBusy(false) }
  }
  function reset() {
    setSelected({ chats: [], memories: [] }); setTab('chats'); setSearch('')
    setDetail(empty); setShowDevice(true); setFocused(null); setResult(null); setModal(null)
  }
  function readDevice() {
    if (detail.loaded) return setShowDevice(false)
    perform(async () => {
      const data = await request({ ...params, action: 'inspect', content: true })
      const loaded = !!(data.chats.length || data.memories.length || !data.warnings.length)
      setDetail({ ...data, loaded })
      setTab(!data.chats.length && data.memories.length ? 'memories' : 'chats')
      setShowDevice(!loaded)
    })
  }
  async function loadProject(item, from) {
    reset(); setProject(item || null)
    if (item && (!item.remoteId || item.connected)) {
      setDetail(await request({ action: 'inspect', origin: from, path: item.path, remoteId: item.remoteId }))
    }
  }
  function refresh(from = origin, keep = true) {
    perform(async () => {
      reset(); setProject(null); setProjects([]); setOrigin(from)
      const list = await request({ action: 'projects', origin: from })
      setProjects(list)
      const next = list.find(p => keep && keyOf(p) === keyOf(project)) || list.find(p => !p.remoteId && p.name === 'MindFerry')
      await loadProject(next, from)
    })
  }
  useEffect(() => { refresh() }, [])
  useEffect(() => {
    const close = event => { if (event.key === 'Escape' && !busy && !wsl) { setModal(null); setResult(null); setError('') } }
    window.addEventListener('keydown', close)
    return () => window.removeEventListener('keydown', close)
  }, [busy, wsl])
  function toggle(ids, checked) {
    if (busy || modal) return
    const picked = new Set(selected[tab])
    ids.forEach(id => checked ? picked.add(id) : picked.delete(id))
    setSelected({ ...selected, [tab]: [...picked] })
  }
  function preview() {
    const revision = !total && detail.projectRevision ? detail.projectRevision : detail.revision
    perform(async () => setModal(await request({ ...params, action: 'preview', revision })))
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
      <button className="modeLink" disabled={busy || installing || !!modal || !!result || total > 0}
        onClick={onGroups}><Icon name="folder" />项目同步组</button>
      <div className="sideLabel">来源项目 <span>{projects.length}</span></div>
      <nav>
        {projects.map(p => <button key={keyOf(p)} title={p.remoteId ? [p.device,p.path,p.reason].filter(Boolean).join(' · ') : p.path} disabled={busy}
          className={keyOf(project) === keyOf(p) ? 'active' : ''}
          onClick={() => perform(() => loadProject(p, origin))}>
          <ProjectIcon project={p}/><span>{p.name}{p.remoteId &&
            <small className="deviceName">{p.connected ? p.device : (p.containerRunning ? '无可用挂载 · ' : '未连接 · ') + p.device}</small>}</span></button>)}
        {!projects.length && <p>{busy ? '正在读取…' : '没有可用的项目'}</p>}
      </nav>
      <HubButton Icon={Icon} disabled={busy || installing || !!modal || !!result || !!wsl || total > 0}/>
      <Settings blocked={busy || !!modal || !!result || !!wsl || total > 0} onInstall={setInstalling}/>
      <div className="privacy"><Icon name="shield" />确认后才写入</div>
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
          <div><h1>{project.name}</h1><div className="path" title={project.path}>
            {project.remoteId && project.device + ' · '}{project.path}</div></div>
          {project.remoteId && !showDevice && <button className="soft deviceLink" disabled={busy}
            onClick={() => setShowDevice(true)}><Icon name="cloud"/>设备详情</button>}
          {ready && <span className={'pill ' + (detail.exists ? 'exists' : '')}>
            {detail.exists ? names[target] + ' 已有此项目' : '将在 ' + names[target] + ' 新建项目'}</span>}
        </div>
        {detail.warnings.length > 0 && <div className="error">{detail.warnings.join(' · ')}</div>}
        {project.remoteId && showDevice ?
          <DeviceDetails project={project} detail={detail} busy={busy || installing} onRead={readDevice} onContinue={continueLocal}/> :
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
        </section>}
        <footer>
          {project.remoteId && !detail.loaded ? <div><b>{!project.connected ? '暂时无法同步' :
            detail.exists ? 'Codex 已关联此项目' : '仅同步项目'}</b>
            <small>{project.connected ? '需要同步内容时，请先读取会话和记忆。' : '请检查设备状态或挂载目录。'}</small>
          </div> : <div><b>已选 {selected.chats.length} 条会话 · {selected.memories.length} 条记忆</b>
            <small>{total ? '先预览导入清单，确认后才会写入。' : detail.exists ? '项目已关联，勾选会话或记忆即可继续。' : '不勾选内容时，仅关联原项目目录。'}</small>
          </div>}
          <button className="primary" disabled={installing || busy || !ready || (!total && detail.exists)}
            onClick={preview}>{busy ? '正在处理…' : project.mode === 'wsl' && !total ? '仅关联 WSL 原目录' : action}<Icon name="arrow" /></button>
        </footer>
      </>}
    </main>
    {wsl && <WslProject plan={wsl} busy={busy || installing} send={send} run={perform} error={error}
      onCancel={() => { setWsl(null); setError('') }} onDone={() => { setWsl(null); refresh() }}/>}
    {(modal || result) && <div className="overlay"><div className="dialog" role="dialog" aria-modal="true">
      {modal ? <>
        <h2>确认同步到 {names[target]}</h2>
        <p className="summary">{modal.targetName || project.name} · {modal.repair ? '修复 Codex 侧栏归属' : modal.added ? '关联原目录' : '使用已有项目'}</p>
        {modal.remote && <p>{modes[modal.mode][0]} · {project.device}<br/>{modal.destination}</p>}
        <div className="review">
          <div>新增 {modal.count} 条会话 · 已选 {selected.memories.length} 条记忆 · 跳过 {modal.skipped} 个重复项</div>
          {modal.titles.map((t, i) => <p key={i}>{t}</p>)}
          {detail.memories.filter(m => selected.memories.includes(m.id)).map(m => <p key={m.id}>记忆 · {m.title}</p>)}
        </div>
        {modal.remote && <p>{modes[modal.mode][1]}</p>}
        {!!selected.memories.length && <p>勾选的记忆会写入目标记忆库，并作为背景加入每条新会话。只选记忆时，将创建一条项目记忆会话。</p>}
        {modal.mode === 'remote' && total > 0 ?
          <p>会话和记忆写入远端 Codex，本机登记项目和会话归属。请先退出本机和远端 Codex。两端写入前各自备份，备份和导入内容均为明文。</p> :
          <p>请先完全退出 {names[target]}。写入前会在本机备份相关数据库，备份和导入内容均为明文。</p>}
        {errorBox}
        <div className="actions"><button disabled={busy} onClick={() => { setModal(null); setError('') }}>取消</button>
          <button className="primary" disabled={busy} onClick={confirm}>{busy ? '处理中…' : modal.count || modal.added ? '确认同步' : modal.repair ? '确认修复' : '确认无变化'}</button></div>
      </> : <>
        <h2>{result.backup ? '同步完成' : '内容已是最新'}</h2>
        <p>{result.added ? '已关联项目目录。' : ''}{result.count > 0 && '新增 ' + result.count + ' 条会话。'}重新打开 {names[target]}，在「{result.targetName || project.name}」中查看。</p>
        {result.backup && <div className="review">本地备份<p>{result.backup}</p></div>}
        {result.remoteBackup && <div className="review">远端备份<p>{result.remoteBackup}</p></div>}
        <div className="actions"><button className="primary" onClick={() => refresh()}>完成</button></div>
      </>}
    </div></div>}
  </div>
}
function App() {
  const [single, setSingle] = useState(false)
  return single ? <SingleImport onGroups={() => setSingle(false)} /> :
    <Groups request={request} Brand={Brand} Icon={Icon} onImport={() => setSingle(true)}/>
}
createRoot(document.getElementById('root')).render(<MindHubProvider request={request}><App /></MindHubProvider>)
