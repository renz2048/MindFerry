import React, { useEffect, useState } from 'react'
import { NativeReview } from './SyncTools.jsx'
import './wslContinue.css'

const actions = { new: '新建 Codex 项目', repair: '修复 Codex 侧栏', exists: '复用 Codex 项目' }
function fileSize(bytes) {
  if (bytes < 1024) return bytes + ' B'
  return bytes < 1048576 ? (bytes / 1024).toFixed(1) + ' KiB' : (bytes / 1048576).toFixed(1) + ' MiB'
}
function Backup({ path }) {
  return path && <details><summary>查看备份目录</summary><div className="outPath">{path}</div></details>
}

export function WslContinue({ plan, send, run, onCancel, onShared, onDone, busy, error }) {
  const [path, setPath] = useState(plan.local.destination)
  const [preview, setPreview] = useState(null)
  const [picked, setPicked] = useState([])
  const [onlyProject, setOnlyProject] = useState(false)
  const [result, setResult] = useState(null)
  const [finished, setFinished] = useState(false)
  const [mode, setMode] = useState('wait')
  const [waiting, setWaiting] = useState(null)
  const read = () => run(async () => {
    const view = await send('wslContext', { source: plan.source, destination: path.trim() })
    setPreview(view)
    setMode(view.running ? 'live' : 'wait')
    setPicked(plan.picked?.length ? view.items.filter(c => plan.picked.some(s => s.id === c.id &&
      s.revision === c.revision)).map(c => c.id) : view.items.slice(0, 1).map(c => c.id))
    setOnlyProject(false)
  })
  const submit = async request => {
    const response = await send('wslContinue', request)
    if (response.waiting) setWaiting({ request })
    else setResult(response)
  }
  useEffect(() => {
    if (!waiting) return
    let cancelled = false, timer
    const check = async () => {
      try {
        const status = await send('wslStatus')
        if (cancelled) return
        if (status.running) timer = setTimeout(check, 2000)
        else {
          setWaiting(null)
          run(() => submit(waiting.request))
        }
      } catch (err) {
        if (cancelled) return
        setWaiting(null)
        run(async () => { throw err })
      }
    }
    timer = setTimeout(check, 1500)
    return () => { cancelled = true; clearTimeout(timer) }
  }, [waiting])
  const confirm = () => run(async () => {
    const selections = onlyProject ? [] : preview.items.filter(c => picked.includes(c.id))
      .map(({ id, revision }) => ({ id, revision }))
    await submit({ source: plan.source, destination: preview.destination, mode,
      token: preview.token, selections, projectOnly: onlyProject })
  })
  const reviewAgain = () => run(async () => {
    const view = await send('wslContext', { source: plan.source, destination: preview.destination })
    setPicked(view.items.filter(c => picked.includes(c.id) && preview.items.some(old =>
      old.id === c.id && old.revision === c.revision)).map(c => c.id))
    setPreview(view)
    setResult(null)
    setFinished(false)
    setMode('wait')
  })
  const close = () => onDone(result.group)
  const alert = error && <div className="error" role="alert">{error}</div>
  if (waiting) return <>
    <h2 id="wsl-title">等待 Codex 正常退出</h2>
    <p role="status">请退出 Codex 和使用同一目录的后台进程。保持 MindFerry 打开，检测到退出后会自动核对、同步并打开本机项目。</p>
    <div className="wslPath"><strong>{preview.name} · {waiting.request.selections.length} 条会话</strong>
      <div className="outPath">{preview.destination}</div></div>
    <small>等待期间尚未写入。取消等待会保留你的选择。</small>
    <div className="actions"><button disabled={busy} onClick={() => setWaiting(null)}>取消等待</button></div>
  </>
  if (result?.review && !finished) return <>
    <h2 id="wsl-title">本机项目已就绪 · 核对会话分支</h2>
    {alert}
    <NativeReview group={result} plan={result.request} initial={result.review}
      send={send} run={run} busy={busy} back={() => setFinished(true)} finish={close}
      onSubmitted={reply => setResult({ ...result, ...reply, review: null })}/>
  </>
  if (result) {
    const incomplete = result.error || finished || result.targets.some(t => t.state !== 'verified')
    const pending = result.sidebarReady === false
    return <>
      <h2 id="wsl-title">{incomplete ? '接续尚未完成' : pending ? '已写入 Codex，侧栏待更新' :
        onlyProject ? '本机项目已就绪' : '已同步到 Codex'}</h2>
      <div className="wslPath"><strong>{result.name}</strong><div className="outPath">{result.destination}</div></div>
      <p>{result.copied ? '已复制 WSL 项目文件。' : '已保留本机原文件。'}
        {!onlyProject && !finished && '本次写入 ' + result.written + ' 条会话。'}</p>
      {result.error && <div className="error" role="alert">{result.error}</div>}
      <Backup path={result.backup}/>
      <Backup path={result.sidebarBackup}/>
      {result.targets.map(t => <div key={t.key} className="wslOutcome">
        <b>{t.title}</b><span>{t.state === 'verified' ? (t.added ? '新增 ' + t.added + ' 轮' : '已是最新') : t.reason || '待核对'}</span>
        {t.state === 'verified' && <button className="soft" disabled={busy}
          onClick={() => run(() => send('openCodexThread', { group: result.group, tid: t.tid }))}>打开会话</button>}
        <Backup path={t.backup}/>
      </div>)}
      {incomplete && <p>已复制的文件和已完成的会话会保留。重新核对后可继续。</p>}
      {pending && <p>桌面侧栏还缺少项目或会话关联。可先打开已核对的会话，也可选择退出后补齐关联。</p>}
      {result.openError && <p className="error">{result.openError}</p>}
      {!incomplete && !pending && !result.openError && <p>{result.opened ? '已请求 Codex 打开本机项目。' :
        '项目和侧栏记录已核对。若当前窗口尚未刷新，可从这里打开会话。'}</p>}
      {alert}
      <div className="actions">{(pending || incomplete) &&
        <button disabled={busy} onClick={reviewAgain}>{mode === 'live' ? '改为退出后继续' : '重新核对'}</button>}
        <button className="primary" disabled={busy} onClick={close}>完成</button></div>
    </>
  }
  return <>
    <div className="wslHeading"><h2 id="wsl-title">在 Codex 本机接续</h2>
      {onShared && !preview && <button className="soft" disabled={busy} onClick={onShared}>仅登记 WSL 原目录</button>}
    </div>
    <div className="wslPath"><strong>{plan.name}</strong>　<small>{plan.scope}</small>
      <div className="outPath">{plan.destination}</div>
    </div>
    {!preview ? <>
      <label className="wslDestination">Windows 本机项目目录
        <input disabled={busy} list="local-folders" value={path} onChange={e => setPath(e.target.value)}
          placeholder="选择候选目录或填写完整路径"/>
      </label>
      <datalist id="local-folders">{plan.local.choices.map(p => <option key={p} value={p}/>)}</datalist>
      {!plan.local.destination && !plan.local.error && <p>找到多个候选目录，请核对后选择。同名目录可能来自不同项目。</p>}
      {plan.local.error && <div className="error">{plan.local.error}</div>}
      <p>已有目录保留原文件。缺少目录时，确认后复制 WSL 项目文件。随后复用或新建 Codex 项目，写入你选择的会话。</p>
      <small>下一步会检查目录并读取可接续的完整问答，暂不写入。</small>
    </> : <>
      <div className="wslSummary">
        <b>{preview.copy ? '复制项目文件' : '复用本机目录'} · {mode === 'live' && preview.state === 'repair' ?
          '复用 Codex 项目，侧栏待更新' : actions[preview.state]}「{preview.name}」</b>
        <div className="outPath">{preview.destination}</div>
        {preview.copy ? <small>{preview.files.count} 个文件 · {fileSize(preview.files.size)}，含隐藏文件，可能含密钥或本机配置。</small> :
          <small>已有目录不会补写或覆盖文件，请确认与 WSL 项目对应。</small>}
        {!!preview.files.skipped.length && <details><summary>跳过 {preview.files.skipped.length} 个链接或特殊文件</summary>
          {preview.files.skipped.map(p => <div className="outPath" key={p}>{p}</div>)}</details>}
      </div>
      {!!preview.warnings.length && <div className="error">{preview.warnings.join(' · ')}</div>}
      <div className="wslHeading"><b>选择接续会话 · {onlyProject ? 0 : picked.length} / {preview.items.length}</b>
        <button className="soft" disabled={busy || onlyProject || !preview.items.length}
          onClick={() => setPicked(picked.length === preview.items.length ? [] : preview.items.map(c => c.id))}>
          {picked.length === preview.items.length ? '清空' : '全选'}</button></div>
      <div className="wslChats">
        {preview.items.map((c, i) => <div key={c.id}>
          <input type="checkbox" aria-label={'接续 ' + c.title} disabled={busy || onlyProject}
            checked={!onlyProject && picked.includes(c.id)}
            onChange={e => setPicked(e.target.checked ? [...picked, c.id] : picked.filter(k => k !== c.id))}/>
          <details><summary>{c.title}　<small>{i === 0 && '最近 · '}{c.turns} 轮 · {c.stamp}</small></summary>
            {c.joinedReplies > 0 && <small>同一轮的多段答复将按原顺序合并，保留全部可见文字。</small>}
            <p>{c.body}</p>
          </details>
        </div>)}
        {!preview.items.length && <p>没有可接续的完整会话，可仅准备本机项目。</p>}
      </div>
      <label className="wslOnly"><input type="checkbox" checked={onlyProject} disabled={busy}
        onChange={e => setOnlyProject(e.target.checked)}/>仅准备本机项目，不导入会话</label>
      <fieldset className="wslModes" disabled={busy}>
        <legend>接续方式 · {preview.running ? '检测到 Codex 正在运行' : '当前未检测到 Codex 进程'}</legend>
        <label><input type="radio" name="resumeMode" checked={mode === 'live'} onChange={() => setMode('live')}/>
          <span><b>保持 Codex 运行</b><small>通过本机服务导入，提供会话入口。侧栏可能延迟，已有会话追加需退出后继续。</small></span></label>
        <label><input type="radio" name="resumeMode" checked={mode === 'wait'} onChange={() => setMode('wait')}/>
          <span><b>退出后自动接续</b><small>等你正常退出后写入，核对侧栏并打开本机项目。若已退出会直接开始。</small></span></label>
      </fieldset>
      <small>{!onlyProject && (preview.groupName ? '复用同步组「' + preview.groupName + '」。' : '会自动创建同步组，便于下次增量同步。')}
        写入前会备份索引。会话只含可见问答，不含工具状态和独立记忆。</small>
    </>}
    {alert}
    <div className="actions">
      <button disabled={busy} onClick={onCancel}>取消</button>
      {preview && <button disabled={busy} onClick={() => run(async () => setPreview(null))}>修改目录</button>}
      {preview && error && <button disabled={busy} onClick={reviewAgain}>重新核对</button>}
      <button className="primary" disabled={busy || (preview ? !onlyProject && !picked.length : !path.trim() || !!plan.local.error)}
        onClick={preview ? confirm : read}>{busy ? (preview ? '正在同步…' : '正在读取…') :
          !preview ? '检查目录并读取会话' : onlyProject ? '确认准备项目' : '确认同步并接续'}</button>
    </div>
  </>
}
