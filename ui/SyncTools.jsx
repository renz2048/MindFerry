import React, { useState } from 'react'
import { agents as names } from './agents.js'
import './syncTools.css'

const states = {
  new: '新建副本', append: '追加轮次', conflict: '分支待处理', skip: '已跳过', fork: '另建分支',
  verified: '已核对', blocked: '已暂停', failed: '未完成', offline: '离线', recover: '补记回执', covered: '同批已包含', waiting: '待退出'
}
const kinds = { skill: 'Skill', plugin: 'Plugin', bundle: 'Bundle', mcp: 'MCP' }
const toggle = (arr, key) => arr.includes(key) ? arr.filter(i => i !== key) : arr.concat(key)
const label = m => names[m.agent] + ' · ' + m.name + ' · ' + m.scope

export function NativeReview({ group, plan, send, run, busy, back, finish, initial, onSubmitted }) {
  const [result, setResult] = useState(initial)
  const [choices, setChoices] = useState({})
  const submitted = result.written !== undefined
  const pending = result.targets.filter(row => row.state === 'conflict')
  const ready = result.targets.filter(row => row.added > 0 && row.state !== 'blocked')
  const preview = resolutions => run(async () => {
    const next = await send('nativePreview', { ...plan, resolutions })
    setResult(next)
    setChoices(resolutions)
  })
  return <>
    <div className="groupHint">{plan.continuation === 'live' ? '在线接续可另建分支，保留已有会话。' : submitted ?
      '已核对表示本机记录已回读。重启目标客户端后请检查会话入口和续聊效果。' :
      '请退出接收端。写入前会备份。DSH 与 WorkBuddy 为实验性支持，续聊可能触发日志上传、索引或记忆提取。'}</div>
    <section className="groupContent paper syncBody">
      {result.items.map(d => <details key={d.id} className="doc">
        <summary>{d.origin} · {d.title}　查看来源正文{d.notice && ' · ' + d.notice}</summary>
        {d.messages.map(([role, text], i) => <p key={i}><b>{role}</b>　{text}</p>)}
      </details>)}
      {result.targets.map(row => {
        const m = group.members.find(x => x.id === row.target)
        const conflict = result.conflicts.find(c => c.key === row.conflictId)
        return <div className="nativeRow" key={row.key}>
          <div className="syncLine">
            <div><strong>{label(m)}</strong><small>{row.title} · {row.total} 轮　{m.roots.join(' · ')}</small></div>
            <span className={'tag ' + row.state}>{states[row.state]}{!submitted && row.added > 0 && ' · ' + row.added + ' 轮'}</span>
          </div>
          {row.reason && <p className="error">{row.reason}</p>}
          {!!row.joinedReplies && <small>同一轮的多段答复按原顺序合并，保留全部可见文字。</small>}
          {row.backup && <details><summary>查看备份位置</summary><div className="outPath">{row.backup}</div></details>}
          {!submitted && conflict && <div className="forkChoice">
            <b>{conflict.reason}</b>　共同 {conflict.common} 轮，来源另有 {conflict.sourceExtra} 轮，目标另有 {conflict.targetExtra} 轮。
            <div className="forkCompare">{[conflict.sourceText, conflict.targetText].map((part, i) =>
              <div key={i}><b>{i ? '目标' : '来源'} · 首处分歧</b>
                {part[0]?.map(([role, body], j) => <p key={j}>{role}　{body}</p>) || <p>已到末尾</p>}</div>)}</div>
            <div className="actions">
              {['skip','fork'].map(k => <button key={k} className={choices[conflict.key] === k ? 'primary' : 'soft'}
                disabled={busy} onClick={() => preview({ ...choices, [conflict.key]: k })}>
                {k === 'skip' ? '跳过此项' : '保留原件，另建分支'}</button>)}
            </div>
          </div>}
        </div>
      })}
    </section>
    <footer className="groupFooter">
      <div><b>{submitted ? '已写入 ' + result.written + ' 项' : '预计写入 ' + ready.length + ' 项 · ' + pending.length + ' 项待处理'}</b>
        <small>{submitted ? '未完成的目标可重新预览后重试。' : '仅向已核对的受管副本追加，保留原始会话。'}</small></div>
      {!submitted && <button disabled={busy} onClick={back}>返回修改</button>}
      {submitted ? <button className="primary" disabled={busy} onClick={finish}>完成</button> :
        <button className="primary" disabled={busy || !result.writes || !!pending.length}
          onClick={() => run(async () => {
            const reply = await send('nativeConfirm', { ...plan, resolutions: choices, token: result.token })
            if (onSubmitted) onSubmitted(reply)
            else setResult(reply)
          })}>{busy ? '正在处理…' : '确认写入'}</button>}
    </footer>
  </>
}

export function Extensions({ group, online, send, run, busy, back, finish }) {
  const origins = group.members.filter(m => online.has(m.id) && online.get(m.id).connected !== false && ['both','send'].includes(m.role))
  const [member, setMember] = useState(origins[0]?.id || '')
  const [data, setData] = useState(null)
  const [picked, setPicked] = useState([])
  const [targets, setTargets] = useState([])
  const [query, setQuery] = useState('')
  const [review, setReview] = useState(null)
  const [install, setInstall] = useState(false)
  const scope = { group: group.id, version: group.version, member }
  const targetsList = group.members.filter(m => m.id !== member && !m.wsl && online.has(m.id) && ['both','receive'].includes(m.role))
  const shown = data?.items.filter(x => [x.name, x.kind, x.scope, x.package].join(' ').toLowerCase().includes(query.toLowerCase())) || []
  const enabled = !busy && picked.length && targets.length
  const canInstall = enabled && data?.items.filter(x => picked.includes(x.id)).every(x => x.installable &&
    (x.kind !== 'mcp' || targets.every(id => ['codex', 'zcode'].includes(online.get(id)?.agent))))
  const preview = install => run(async () => {
    const next = await send('extensionPreview', { ...scope, selected: picked, targets, install })
    setInstall(install)
    setReview(next)
  })
  const submitted = review?.written !== undefined
  if (review) return <>
    <div className="groupHint">{install ?
      '写入项目目录，其他使用该项目的成员也可能发现配置。MCP 默认停用。请核对正文、地址及实际共享范围。' :
      '仅生成本机扩展清单，不安装插件、不启动服务、不复制认证。清单中的包缓存不代表已启用。'}</div>
    <section className="groupContent paper syncBody">
      {review.items.map(x => <details className="doc" key={x.id} open={install}>
        <summary>{x.name || x.title} · 查看内容</summary><p>{x.body}</p>
      </details>)}
      {review.deliveries.map((r,i) => <div className="nativeRow" key={i}>
        <div className="syncLine"><strong>{label(group.members.find(m => m.id === r.target))}</strong>
          <span className={'tag ' + r.status}>{r.status === 'new' ? '待写入' : states[r.status]}</span></div>
        {r.matches != null && <small>目标已有 {r.matches} / {picked.length} 项同名同版本声明</small>}
        <div className="outPath">{r.path}</div>
        {r.reason && <p className="error">{r.reason}</p>}
        {r.backup && <div className="outPath">备份　{r.backup}</div>}
      </div>)}
    </section>
    <footer className="groupFooter">
      <div>{submitted ? '已写入 ' + review.written + ' 份' : '预计写入 ' + review.writes + ' 份'}</div>
      {submitted ? <button className="primary" onClick={finish}>完成</button> : <>
        <button disabled={busy} onClick={() => setReview(null)}>返回修改</button>
        <button className="primary" disabled={busy || (!review.writes && !review.deliveries.some(x => x.status === 'recover'))}
          onClick={() => run(async () => setReview(await send('extensionConfirm', {
            ...scope, selected: picked, targets, install, token: review.token
          })))}>{install ? '确认安装' : '确认同步'}</button>
      </>}
    </footer>
  </>
  return <>
    <div className="extensionBar">
      <select aria-label="扩展来源" value={member} disabled={busy}
        onChange={e => {setMember(e.target.value); setPicked([]); setTargets([]); setData(null)}}>
        {origins.map(m => <option key={m.id} value={m.id}>{label(m)}</option>)}
      </select>
      <button className="soft" disabled={busy || !member}
        onClick={() => run(async () => { setData(await send('extensions', scope)); setPicked([]) })}>扫描扩展</button>
      <input type="search" placeholder="搜索名称、类型、来源" value={query} onChange={e => setQuery(e.target.value)}/>
    </div>
    <div className="extensionTargets">
      <b>接收成员</b>
      {targetsList.map(m => <label key={m.id} title={label(m)}>
        <input type="checkbox" disabled={busy} checked={targets.includes(m.id)}
          onChange={() => setTargets(toggle(targets,m.id))}/>{names[m.agent]} · {m.name}</label>)}
      {!targetsList.length && <small>没有可接收的本机成员</small>}
    </div>
    <section className="groupContent paper">
      {online.get(member)?.agent === 'antigravity' && <div className="extensionCount">
        扫描本机内置、用户、项目及插件声明。同名入口按来源保留，清单不代表已启用。MCP 仅支持清单。
      </div>}
      {data && <div className="extensionCount">共 {data.items.length} 项　较上次扫描新增 {data.diff.added.length}，变化 {data.diff.changed.length}，减少 {data.diff.removed.length}</div>}
      {shown.map(x => <label key={x.id} className="extensionChoice">
        <input type="checkbox" checked={picked.includes(x.id)} disabled={busy} onChange={() => setPicked(toggle(picked,x.id))}/>
        <b>{kinds[x.kind]}</b>
        <div><strong>{x.name}</strong><small>{[x.scope,x.package,x.version,x.transport].filter(Boolean).join(' · ')}</small></div>
        <small>{x.installable ? '可安装到项目' : '仅清单'}</small>
      </label>)}
      {!shown.length && <div className="empty">{!origins.length ? '请先添加能提供扩展的本机成员' :
        busy ? '正在扫描…' : data ? '没有匹配的扩展' : '选择来源后扫描用户、项目和插件目录。WSL 来源仅同步清单。'}</div>}
    </section>
    <footer className="groupFooter">
      <div><b>已选 {picked.length} 项</b><small>可安装独立技能或单个受支持的 HTTPS 服务。</small></div>
      <button disabled={busy} onClick={back}>返回同步组</button>
      <button className="soft" disabled={!canInstall} onClick={() => preview(true)}>预览安装</button>
      <button className="primary" disabled={!enabled} onClick={() => preview(false)}>预览清单</button>
    </footer>
  </>
}
