import React, { useState } from 'react'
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
  const read = () => run(async () => {
    const view = await send('wslContext', { source: plan.source, destination: path.trim() })
    setPreview(view)
    setPicked(view.items.slice(0, 1).map(c => c.id))
    setOnlyProject(false)
  })
  const confirm = () => run(async () => {
    const selections = onlyProject ? [] : preview.items.filter(c => picked.includes(c.id))
      .map(({ id, revision }) => ({ id, revision }))
    setResult(await send('wslContinue', { source: plan.source, destination: preview.destination,
      token: preview.token, selections, projectOnly: onlyProject }))
  })
  const close = () => onDone(result.group)
  const alert = error && <div className="error" role="alert">{error}</div>
  if (result?.review && !finished) return <>
    <h2 id="wsl-title">本机项目已就绪 · 核对会话分支</h2>
    {alert}
    <NativeReview group={result} plan={result.request} initial={result.review}
      send={send} run={run} busy={busy} back={() => setFinished(true)} finish={close}/>
  </>
  if (result) {
    const incomplete = result.error || finished || result.targets.some(t => t.state !== 'verified')
    return <>
      <h2 id="wsl-title">{incomplete ? '会话尚未全部同步' : onlyProject ? '本机项目已就绪' : '已同步到 Codex'}</h2>
      <div className="wslPath"><strong>{result.name}</strong><div className="outPath">{result.destination}</div></div>
      <p>{result.copied ? '已复制 WSL 项目文件。' : '已保留本机原文件。'}
        {!onlyProject && !finished && '本次写入 ' + result.written + ' 条会话。'}</p>
      {result.error && <div className="error" role="alert">{result.error}</div>}
      <Backup path={result.backup}/>
      {result.targets.map(t => <div key={t.key} className="wslOutcome">
        <b>{t.title}</b><span>{t.state === 'verified' ? (t.added ? '新增 ' + t.added + ' 轮' : '已是最新') : t.reason || '待核对'}</span>
        <Backup path={t.backup}/>
      </div>)}
      <p>{incomplete ? '请重新核对后再试。已复制的文件和已完成的会话会保留。' :
        '重新打开 Codex，在「' + result.name + '」中' + (onlyProject ? '查看本机项目。' : '选择上述会话继续。')}</p>
      {alert}
      <div className="actions"><button className="primary" disabled={busy} onClick={close}>完成</button></div>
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
        <b>{preview.copy ? '复制项目文件' : '复用本机目录'} · {actions[preview.state]}「{preview.name}」</b>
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
            <p>{c.body}</p>
          </details>
        </div>)}
        {!preview.items.length && <p>没有可接续的完整会话，可仅准备本机项目。</p>}
      </div>
      <label className="wslOnly"><input type="checkbox" checked={onlyProject} disabled={busy}
        onChange={e => setOnlyProject(e.target.checked)}/>仅准备本机项目，不导入会话</label>
      <small>{!onlyProject && (preview.groupName ? '复用同步组「' + preview.groupName + '」。' : '会自动创建同步组，便于下次增量同步。')}
        确认前请完全退出 Codex。写入前会备份索引。会话只含可见问答，不含工具状态和独立记忆。</small>
    </>}
    {alert}
    <div className="actions">
      <button disabled={busy} onClick={onCancel}>取消</button>
      {preview && <button disabled={busy} onClick={() => run(async () => setPreview(null))}>修改目录</button>}
      <button className="primary" disabled={busy || (preview ? !onlyProject && !picked.length : !path.trim() || !!plan.local.error)}
        onClick={preview ? confirm : read}>{busy ? (preview ? '正在同步…' : '正在读取…') :
          !preview ? '检查目录并读取会话' : onlyProject ? '确认准备项目' : '确认同步并接续'}</button>
    </div>
  </>
}
