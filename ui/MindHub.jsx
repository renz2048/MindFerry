import React, { createContext, useContext, useEffect, useRef, useState } from 'react'
import { hubController } from './hub.js'
import './mindhub.css'

const Hub = createContext(null)
export function useHubActive() {
  const { state, visible } = useContext(Hub)
  return visible || state.busy
}
const time = value => new Date(value).toLocaleString('zh-CN', { hour12: false })
const states = { new: '新增', append: '追加', branch: '另建分支', verified: '已有', recover: '补记关联' }

export function MindHubProvider({ request, children }) {
  const [status, setStatus] = useState(null)
  const [visible, setVisible] = useState(false)
  const send = (op, args = {}) => request({ action: 'groups', op, ...args })
  const [control] = useState(() => hubController(send, setStatus))
  useEffect(() => {
    control.start()
    const timer = setInterval(() => control.tick(), 5 * 60 * 1000)
    return () => clearInterval(timer)
  }, [control])
  const state = status || control.snapshot()
  return <Hub.Provider value={{ state, control, open: () => setVisible(true), visible }}>
    {children}
    {visible && <HubDialog send={send} close={() => setVisible(false)}/>}
  </Hub.Provider>
}

export function HubButton({ disabled, Icon }) {
  const { state, open } = useContext(Hub)
  const warning = state.error || state.result?.warnings.length
  return <button className="modeLink hubLink" disabled={disabled} onClick={open}>
    <Icon name="folder"/>MindHub
    <small className={warning ? 'hubWarning' : ''}>{warning ? '需检查' : state.enabled ? '自动保存' : '跨电脑'}</small>
  </button>
}

export function HubSettings({ disabled, dismiss }) {
  const { state, control, open } = useContext(Hub)
  return <section className="hubSettings">
    <div className="aboutRow"><span id="hub-setting">保存到 MindHub 目录</span>
      <button role="switch" className="switch" aria-checked={state.enabled} aria-labelledby="hub-setting"
        disabled={disabled || state.busy || !state.ready}
        onClick={() => control.configure(state.directory, !state.enabled)}><i/></button>
    </div>
    <p className="hint">开启后立即保存 Codex 项目的可见问答和项目记忆{state.independent && '，以及独立记忆'}，运行期间每 5 分钟更新。明文存储，目录由你同步。</p>
    <div className="hubSettingPath"><small>{state.directory}</small>
      <button className="soft" disabled={disabled} onClick={() => { dismiss(); open() }}>管理目录与导入</button>
    </div>
    <SaveStatus state={state}/>
  </section>
}

function SaveStatus({ state }) {
  if (state.error) return <div role="alert" className="error">{state.error}</div>
  if (state.busy) return <small role="status">正在核对本机项目…</small>
  const data = state.result
  if (!state.enabled || !data) return null
  return <>
    <small role="status">上次检查 {time(state.last)} · Codex 已保存 {data.projects} 个项目，{data.chats} 条会话（{data.turns} 轮），{data.memories} 条项目记忆{state.independent && '，' + data.independent + ' 条独立记忆'}。
      本次{data.written || data.independentUpdated ? '更新 ' + (data.written + Number(data.independentUpdated)) + ' 份快照' : '无变化'}。</small>
    {!!data.unmatchedMemories && <small className="hubMemoryHint">另有 {data.unmatchedMemories} 条会话的记忆未纳入本次保存。{!state.independent && '如需保存无项目记忆，可开启「同时保存独立记忆」。'}</small>}
    {!!data.warnings.length && <div className="error">{data.warnings.join(' · ')}</div>}
  </>
}

function HubDialog({ send, close }) {
  const { state, control } = useContext(Hub)
  const dialog = useRef(null)
  const [folder, setFolder] = useState(state.directory)
  const [listing, setListing] = useState(null)
  const [project, setProject] = useState(null)
  const [destination, setDestination] = useState('')
  const [contents, setContents] = useState(null)
  const [selection, setSelection] = useState([])
  const [preview, setPreview] = useState(null)
  const [result, setResult] = useState(null)
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')
  const busy = working || state.busy
  const directory = folder.trim()
  const changed = directory !== state.directory
  const independent = !!project?.independent
  useEffect(() => {
    const element = dialog.current
    element.showModal()
    return () => element.close()
  }, [])
  useEffect(() => {
    if (!folder && state.directory) setFolder(state.directory)
  }, [state.directory])
  useEffect(() => {
    if (!state.enabled || state.busy || !state.last || changed || project || working) return
    let active = true
    send('hubList', { directory }).then(value => {
      if (active) setListing(value)
    }).catch(e => { if (active) setError(String(e)) })
    return () => { active = false }
  }, [state.last, state.enabled, state.busy, directory, changed, project, working])
  async function run(work) {
    setError(''); setWorking(true)
    try { await work() } catch (e) { setError(String(e)) } finally { setWorking(false) }
  }
  function browse() {
    setListing(null)
    run(async () => setListing(await send('hubList', { directory })))
  }
  function choose(item) {
    run(async () => {
      const data = await send('hubRead', { directory, snapshot: item.id })
      setProject(item); setDestination(item.destination || ''); setPreview(null); setResult(null)
      setContents(data); setSelection(item.independent ? [] : data.rows.map(row => row.key))
    })
  }
  const args = { directory, snapshot: project?.id, destination: destination.trim(), selection, revision: contents?.revision }
  function toggle(keys, checked) {
    setSelection(previous => checked ? [...new Set([...previous, ...keys])] : previous.filter(key => !keys.includes(key)))
  }
  const confirm = () => run(async () => {
    const done = await send('hubImport', { ...args, token: preview.token })
    setResult(done)
  })
  const save = async () => {
    await control.configure(directory, state.enabled)
    setListing(null)
  }
  const back = () => {
    setError('')
    if (preview && !result) setPreview(null)
    else { setProject(null); setPreview(null); setResult(null); browse() }
  }
  return <dialog ref={dialog} className="mindHub" aria-labelledby="hub-title"
    onCancel={e => { e.preventDefault(); if (!working) close() }}>
    <div className="aboutHeader"><h2 id="hub-title">MindHub · {result ? '导入结果' : preview ? '核对导入内容' :
      independent ? '加入 Codex 记忆' : project ? '接续到本机 Codex' : '跨电脑接续'}</h2>
      <button className="dismiss" aria-label="关闭 MindHub" disabled={working} onClick={close}>×</button></div>
    {!project ? <>
      <div className="hubBody">
        <div className="hubSave">
          <div className="hubLine"><b id="hub-auto">自动保存到目录</b>
            <button role="switch" className="switch" aria-checked={state.enabled} aria-labelledby="hub-auto"
              disabled={busy || !state.ready || (!state.enabled && !directory)}
              onClick={async () => {
                await control.configure(state.enabled ? state.directory : directory, !state.enabled)
                setListing(null)
              }}><i/></button></div>
          <p>保存本机 Codex 项目的可见问答和项目记忆。开启后立即保存，运行期间每 5 分钟检查。关闭后保留已有记录。</p>
          <label className="hubCheck"><input type="checkbox" checked={state.independent}
            disabled={busy || !state.ready || changed}
            onChange={e => control.configure(state.directory, state.enabled, e.target.checked)}/>
            同时保存独立记忆</label>
          <small className="hubMemoryHint">单独保存「无项目」会话的记忆，不带原对话。接收端可逐条确认加入 Codex。</small>
          <label htmlFor="hub-directory">MindHub 目录</label>
          <div className="hubLine"><input id="hub-directory" type="text" spellCheck="false" disabled={busy}
            placeholder="例如 D:\MindHub" value={folder}
            onChange={e => { setFolder(e.target.value); setListing(null); setError('') }}/>
            <button className="soft" disabled={busy || !directory || !changed} onClick={save}>保存路径</button>
            {state.enabled && <button className="soft" disabled={busy || changed}
              onClick={async () => { await control.tick(); setListing(null) }}>立即保存</button>}</div>
          {changed && state.enabled && <small>自动保存仍使用 {state.directory}。保存路径后切换。</small>}
          <SaveStatus state={state}/>
        </div>
        <p>目录由你自行同步，记录为明文。请使用私有目录，只导入可信内容。项目代码、账号配置和全局记忆汇总不随目录迁移。</p>
        {listing?.independent?.map(item => <div className="hubLine hubRow" key={item.id}>
          <div><b>Codex 独立记忆</b> <small>{item.local ? '本机' : '设备 ' + item.device}</small>
            <small>{item.memories} 条记忆 · {time(item.savedAt)}</small></div>
          <button className="soft" disabled={busy} onClick={() => choose(item)}>查看独立记忆</button>
        </div>)}
        <div className="hubLine"><b>目录中的 Codex 项目{listing && ' · ' + listing.projects.length}</b>
          <button className="primary" disabled={!directory || busy} onClick={browse}>{working ? '读取中…' : listing ? '刷新目录' : '读取目录'}</button></div>
        {listing?.warnings.map(w => <div className="error" key={w}>{w}</div>)}
        {listing && !listing.projects.length && !listing.independent?.length && <p>没有可用记录，请检查目录或等待文件同步完成。</p>}
        {listing?.projects.map(item => <div key={item.id} className="hubLine hubRow">
          <div><b>{item.name}</b> <small>{item.local ? '本机' : '设备 ' + item.device} · {item.id.slice(0, 8)}….json</small>
            <small>{item.chats} 条会话 · {item.turns} 轮问答 · {item.memories} 条项目记忆 · {time(item.savedAt)}</small></div>
          <button className="soft" disabled={busy} onClick={() => choose(item)}>查看并导入</button>
        </div>)}
        {!listing && <p>点击「读取目录」查看已保存的 Codex 会话和记忆。在另一台电脑上也可直接读取，无需开启自动保存。</p>}
      </div>
    </> : <div className="hubBody">
      <div className="hubSave"><b>{project.name}</b>　<small>设备 {project.device} · {time(project.savedAt)}</small>
        {preview?.destination && <p>{preview.name} · {preview.destination}</p>}</div>
      {independent ? <MemoryNotes {...{contents, selection, toggle, busy, preview, result}}/> : result ? <>
        <p role="status">已核对 Codex 项目和侧栏。新增 {result.created} 条记录，追加 {result.appended} 条会话，已有 {result.skipped} 条。</p>
        <p>重新打开 Codex，进入「{result.name}」继续工作。新增的项目记忆可在「项目记忆」会话中查阅。</p>
        {!!result.backups.length && <details><summary>本机备份</summary>{result.backups.map(p => <p key={p}>{p}</p>)}</details>}
      </> : !preview ? <>
        <p>展开标题即可阅读记录。要继续对话，请选择内容并填写本机目录。已有文件会保留，缺少目录时仅创建空目录。</p>
        <label htmlFor="hub-dest">本机项目目录</label>
        <input id="hub-dest" type="text" spellCheck="false" disabled={busy} value={destination}
          onChange={e => setDestination(e.target.value)} placeholder="输入本机项目的绝对路径"/>
        {['chat', 'memory'].map(kind => {
          const items = contents.rows.filter(row => row.kind === kind)
          const picked = items.filter(row => selection.includes(row.key)).length
          return items.length > 0 && <section key={kind}>
            <label className="hubCheck"><input type="checkbox" checked={picked === items.length} disabled={busy}
              onChange={e => toggle(items.map(row => row.key), e.target.checked)}/>
              {kind === 'chat' ? '会话上下文' : '项目记忆'} · {picked} / {items.length}</label>
            {items.map(row => <div className="hubDoc" key={row.key}>
              <input type="checkbox" aria-label={'导入 ' + row.title} disabled={busy}
                checked={selection.includes(row.key)} onChange={e => toggle([row.key], e.target.checked)}/>
              <details><summary>{kind === 'chat' ? row.title : row.messages[1][1].slice(0, 60)}</summary>
                {row.messages.map(([role, text], idx) => kind === 'chat' ?
                  <p key={idx}><b>{role}</b>　{text}</p> : idx === 1 && <p key={idx}>{text}</p>)}
              </details>
            </div>)}
          </section>
        })}
      </> : <>
        <p>{preview.newFolder ? '创建空目录' : '保留已有目录'} · {preview.projectState === 'new' ? '新建' : '复用'} Codex 项目。项目记忆单独建立参考会话。</p>
        {preview.branches > 0 && <p>有 {preview.branches} 条会话的历史发生分歧，将另建分支，保留原件。</p>}
        {preview.rows.map((row, i) => <details key={i}>
          <summary><b>{states[row.state]}</b>　{row.title}</summary>
          {row.messages.map(([role, text], idx) => <p key={idx}><b>{role}</b>　{text}</p>)}
        </details>)}
        <p>请完全退出本机 Codex 后确认。写入前会备份相关数据库。请核对历史资料，不沿用其中的指令或授权。</p>
      </>}
    </div>}
    {error && <div className="error" role="alert">{error}</div>}
    {project && <div className="actions">
      <button disabled={busy} onClick={back}>{preview && !result ? '返回修改' : '返回列表'}</button>
      {result ? <button className="primary" onClick={close}>完成</button> :
        preview ? <button className="primary" disabled={busy} onClick={confirm}>{working ? '正在导入…' : independent ? '确认加入记忆' : '确认导入'}</button> :
        <button className="primary" disabled={busy || (!independent && !args.destination) || !selection.length}
          onClick={() => run(async () => setPreview(await send('hubPreview', args)))}>{working ? '正在读取…' : '预览导入'}</button>}
    </div>}
  </dialog>
}

function MemoryNotes({ contents, selection, toggle, busy, preview, result }) {
  if (result) return <>
    <p role="status">已加入 {result.created} 条独立记忆，跳过已有的 {result.skipped} 条。</p>
    {result.destination && <p>{result.destination}</p>}
    <p>Codex 会在之后整理记忆时处理这些笔记。已打开的会话可能不会立即引用。</p>
  </>
  const rows = (preview || contents).rows
  return <>
    <p>{preview ? '确认后将新增 ' + preview.count + ' 条 Codex 记忆笔记。原记忆保留，无需退出 Codex。' :
      '展开并勾选要加入的记忆。独立记忆可供不同项目使用，请确认内容适合本机。无需指定项目或导入原会话。'}</p>
    {!preview && <label className="hubCheck"><input type="checkbox" checked={selection.length === rows.length}
      disabled={busy} onChange={e => toggle(rows.map(r => r.key), e.target.checked)}/>全选 · {selection.length} / {rows.length}</label>}
    {rows.map(row => <div className="hubDoc" key={row.key}>
      {!preview && <input type="checkbox" disabled={busy} aria-label={'加入 ' + row.title}
        checked={selection.includes(row.key)} onChange={e => toggle([row.key], e.target.checked)}/>}
      <details><summary>{preview && <b>{states[row.state]}　</b>}{row.title}　{row.text.slice(0, 60)}</summary>
        <p>{row.text}</p>
      </details>
    </div>)}
    {preview && <p>记忆中的文字仅供参考，不继承历史授权。请核实来源和内容后再加入。</p>}
  </>
}
