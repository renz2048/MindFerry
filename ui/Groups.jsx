import React, { useEffect, useRef, useState } from 'react'
import { Settings } from './Settings.jsx'
import { Extensions, NativeReview } from './SyncTools.jsx'
import { WslContinue } from './WslContinue.jsx'
import { HubButton } from './MindHub.jsx'
import { agents, marks, handoffOnly } from './agents.js'
import './groups.css'

const roles = { both: '参与同步', send: '仅提供', receive: '仅接收', paused: '暂停' }
const labels = {
  new: '待生成', verified: '已核对', recover: '待补回执', offline: '成员离线',
  blocked: '文件异常，已暂停', failed: '未完成，需复核'
}
const kinds = { chat: '会话摘录', memory: '记忆材料', note: '独立摘要' }
const toggle = (ids, id) => ids.includes(id) ? ids.filter(x => x !== id) : [...ids, id]
const fullPath = m => m.roots.join(' · ')
const receiver = m => ['receive', 'both'].includes(m.role)
const provider = m => ['send', 'both'].includes(m.role)
function Badge({ agent }) {
  return <span className="agent"><i className={agent}>{marks[agent]}</i>{agents[agent]}</span>
}
function ProjectInfo({ item }) {
  return <div className="projectInfo">
    <strong title={item.name}>{item.name}</strong>
    <small title={item.reason || item.scope}>{item.scope}
      {item.count != null && ' · ' + item.count + ' 条登记'}
      {item.agent === 'antigravity' && ' · 接收仅限交接文件'}
      {item.connected === false && ' · 不可用'}</small>
    <div title={fullPath(item)}>{fullPath(item)}</div>
  </div>
}

function EditGroup({ draft, setDraft, data, busy, onSync }) {
  const [query, setQuery] = useState('')
  const [wslOnly, setWslOnly] = useState(false)
  const entries = new Map(data.projects.map(p => [p.id, p]))
  for (const p of draft.members) if (!entries.has(p.id)) entries.set(p.id, { ...p, offline: true })
  const results = [...entries.values()].filter(p => (!wslOnly || p.wsl) &&
    [agents[p.agent], p.name, p.scope, ...p.roots].join(' ').toLowerCase().includes(query.trim().toLowerCase()))
  function role(p, value) {
    const members = draft.members.filter(m => m.id !== p.id)
    if (value) members.push({ ...p, role: value })
    setDraft({ ...draft, members })
  }
  return <>
    <div className="summaryFields">
      <label>同步组名称<input value={draft.name} maxLength={80} disabled={busy} placeholder="例如 MindFerry"
        onChange={e => setDraft({ ...draft, name: e.target.value })}/></label>
      <label>查找项目<input type="search" value={query} placeholder="搜索 Agent、设备、目录或项目名称"
        onChange={e => setQuery(e.target.value)}/></label>
    </div>
    <div className="wslFilters">
      <button aria-pressed={!wslOnly} onClick={() => setWslOnly(false)}>全部项目</button>
      <button aria-pressed={wslOnly} onClick={() => setWslOnly(true)}>WSL 项目</button>
      <small>{wslOnly ? '可直接同步到本机，或勾选为同步组来源。' : '勾选本机或 WSL 项目后建组。'}</small>
    </div>
    <div className="groupContent paper">
      {results.map(p => {
        const chosen = draft.members.find(m => m.id === p.id)
        const offline = p.offline || p.connected === false
        return <div className={'projectChoice' + (chosen ? ' chosen' : '') + (p.wsl ? ' fromWsl' : '')} key={p.id}>
          <label>
            <input type="checkbox" checked={!!chosen} disabled={busy || (offline && !chosen)} aria-label={'加入 ' + agents[p.agent] + ' ' + p.name + ' ' + p.scope}
              onChange={() => role(p, chosen ? null : p.wsl ? 'send' : p.readable ? 'both' : 'receive')}/>
            <Badge agent={p.agent}/><ProjectInfo item={p}/>
          </label>
          {p.wsl && <button className="soft" title={p.reason || p.destination}
            disabled={busy || offline} onClick={() => onSync(p)}>同步到本机</button>}
          {chosen ? <select aria-label={agents[p.agent] + ' 成员角色'} value={chosen.role} disabled={busy}
            onChange={e => role(p, e.target.value)}>
            {Object.entries(roles).filter(([k]) => p.wsl ? ['send','paused'].includes(k) :
              p.readable || ['receive','paused'].includes(k))
              .map(([k, label]) => <option value={k} key={k}>{label}</option>)}
          </select> : <small>{offline ? '未连接' : p.wsl ? '仅提供' : p.readable ? '可提供内容' : '仅接收材料'}</small>}
          {p.wsl && offline && <small className="wslReason">{p.reason || '请启动对应发行版后刷新'}</small>}
        </div>
      })}
      {!results.length && <div className="empty">{busy ? '正在查找本机项目…' :
        query ? '没有匹配项，请调整搜索条件。' : wslOnly ?
          '尚未发现 WSL 项目。请在 ZCode 中连接发行版，确认已登记项目后刷新。' :
          '没有找到可绑定的项目，请检查客户端的数据目录。'}</div>}
    </div>
  </>
}

function Sources({ member, view, chosen, setChosen }) {
  const [focus, setFocus] = useState(null)
  const [q, setQ] = useState('')
  const results = view.items.filter(r => (r.title + kinds[r.kind]).toLowerCase().includes(q.trim().toLowerCase()))
  const active = results.find(r => r.id === focus) || results[0]
  return <>
    <div className="groupHint">{agents[member.agent]} · {member.name}　请检查实际正文，含其他成员私密上下文的内容请改用独立摘要。</div>
    {member.agent === 'antigravity' && <small>仅提取空闲会话中的用户请求和末条答复。运行中的会话请在结束后重新读取。暂不读取独立记忆。</small>}
    {view.warnings.length > 0 && <div className="error">{view.warnings.join(' · ')}</div>}
    <section className="panels">
      <div className="items">
        <label className="search"><input type="search" value={q} placeholder="搜索标题或类型" onChange={e => setQ(e.target.value)}/></label>
        <div className="scroll">
          {results.map(r => <div key={r.id} className={'sourceChoice row' + (active === r ? ' focus' : '')}>
            <input type="checkbox" checked={!!chosen[r.id]} aria-label={'选择 ' + r.title}
              onChange={() => {
                const next = { ...chosen }
                if (next[r.id]) delete next[r.id]
                else next[r.id] = { source: member.id, id: r.id, revision: r.revision, kind: r.kind }
                setChosen(next); setFocus(r.id)
              }}/>
            <button onClick={() => setFocus(r.id)}><b>{r.title}</b><small>{kinds[r.kind]}{member.agent === 'antigravity' && r.messages && ' · ' + r.messages.length / 2 + ' 轮'} · {r.body.length} 字</small></button>
          </div>)}
          {!results.length && <div className="empty">没有可选内容</div>}
        </div>
      </div>
      <article key={active?.id}>{active && <><h3>{active.title}</h3>
        {active.notice && <div className="error">{active.notice}</div>}<p>{active.body}</p></>}</article>
    </section>
  </>
}

function Review({ group, rows, items = [], records, onRead, busy }) {
  return <section className="groupContent paper reviewPaper">
    {records && <p className="groupHint">最近 50 份本地材料，已重新检查文件。可复制路径，按需交给对应成员。</p>}
    {items.map(item => <details className="doc" key={item.id}>
      <summary>{item.origin} · {kinds[item.kind]}　{item.title}{item.notice && ' · ' + item.notice}</summary>
      <p>{item.body}</p>
    </details>)}
    {!rows.length && <div className="empty">该组还没有交接记录。</div>}
    {rows.map(row => {
      const m = group.members.find(member => member.id === row.target)
      const doc = items.find(d => d.id === row.item)
      return <div className={'reviewRow' + (records ? ' saved' : '')} key={row.operation}>
        <Badge agent={m.agent}/>
        <div className="projectInfo">
          <strong title={fullPath(m)}>{doc?.title || m.name} · {m.scope}</strong>
          <details><summary>本机路径 · {row.operation.slice(0, 10)}</summary>
            <div className="outPath">{row.path || '请检查交接目录'}</div>
          </details>
        </div>
        <small className={'tag ' + row.status}>{labels[row.status]}</small>
        {records && <button className="soft" disabled={busy || row.status !== 'verified'}
          onClick={() => onRead(row.operation)}>查看材料</button>}
      </div>
    })}
  </section>
}

export function WslProject({ plan, busy, error, onCancel, onConfirm, send, run, onDone }) {
  const dialog = useRef(null)
  const [checked, setChecked] = useState([])
  const [shared, setShared] = useState(false)
  useEffect(() => {
    const element = dialog.current
    element.showModal()
    return () => element.close()
  }, [])
  const state = { new: '新增本机项目', exists: '目录已登记', blocked: '暂不可用', repair: '修复侧栏关联',
    registered: '登记成功', failed: '未完成' }
  const descriptions = { codex: '本机侧栏项目', dsh: '本机工作区', workbuddy: '本地工作空间，未关联团队' }
  return <dialog ref={dialog} className={'wslDialog' + (shared ? '' : ' localCodex')} aria-labelledby="wsl-title"
    onCancel={e => {e.preventDefault(); if (!busy) onCancel()}}>
    {!shared ? <WslContinue {...{plan, busy, error, send, run, onCancel, onDone}}
      onShared={onConfirm && (() => run(async () => setShared(true)))}/> : <>
    <h2 id="wsl-title">{plan.results ? '本机登记结果' : '同步 WSL 项目到本机'}</h2>
    <div className="wslPath"><strong>{plan.name}</strong><div className="outPath">{plan.destination}</div></div>
    <p>所有目标都将使用同一份 WSL 文件。请保持发行版运行。此次仅登记项目，不复制文件、会话或记忆。</p>
    {(plan.results || plan.targets).map(r => <label className="wslTarget" key={r.agent}>
      {!plan.results && <input type="checkbox" disabled={busy || !['new','repair'].includes(r.state)}
        checked={checked.includes(r.agent)} onChange={() => setChecked(toggle(checked, r.agent))}/>}
      <Badge agent={r.agent}/>
      <div><b>{state[r.state]}</b><small>{r.reason || descriptions[r.agent]}</small>
        {r.backup && <details><summary>备份目录</summary><div className="outPath">{r.backup}</div></details>}</div>
    </label>)}
    {!plan.results && <p>请完全退出勾选的本机客户端。登记前会备份目标索引，已有目录会跳过。</p>}
    {error && <div className="error" role="alert">{error}</div>}
    <div className="actions">
      {!plan.results && <button className="soft" disabled={busy} onClick={() => run(async () => setShared(false))}>在 Codex 本机接续</button>}
      <button disabled={busy} onClick={onCancel}>{plan.results ? '完成' : '取消'}</button>
      {!plan.results && <button className="primary" disabled={busy || !checked.length}
        onClick={() => onConfirm(Object.fromEntries(plan.targets.filter(t => checked.includes(t.agent))
          .map(t => [t.agent, t.token])))}>{busy ? '正在同步…' : '确认同步'}</button>}
    </div>
    </>}
  </dialog>
}

function DeleteGroup({ group, preview, busy, error, onCancel, onConfirm }) {
  const dialog = useRef(null)
  const [cleanup, setCleanup] = useState(false)
  useEffect(() => {
    const element = dialog.current
    element.showModal()
    return () => element.close()
  }, [])
  return <dialog className="deleteDialog" ref={dialog} aria-labelledby="delete-title" aria-describedby="delete-scope"
    onCancel={event => { event.preventDefault(); if (!busy) onCancel() }}>
    <h2 id="delete-title">删除同步组「{group.name}」？</h2>
    <p id="delete-scope">将移除这个组、{group.members.length} 个成员的绑定和组内交接记录。各 Agent 的原始项目、会话、记忆及项目文件均不受影响。</p>
    {!!preview.eligible && <label>
      <input type="checkbox" checked={cleanup} disabled={busy} onChange={e => setCleanup(e.target.checked)}/>
      一并清理 {preview.eligible} 份历史交接材料
    </label>}
    {cleanup ? <p className="dangerText">将永久删除本组生成且内容未变的本地材料，无法撤销。</p> :
      <p>{preview.eligible ? '默认保留本地材料。删除组后，可在以下目录查看文件。' : '没有可清理的交接材料。'}</p>}
    {preview.protected > 0 && <p>另有 {preview.protected} 份已变动或无法核对的材料，将保留原状。</p>}
    {preview.missing > 0 && <p>另有 {preview.missing} 份记录未找到文件。</p>}
    {(preview.eligible > 0 || preview.protected > 0) && <div className="outPath">{preview.folder}</div>}
    {error && <div className="error" role="alert">{error}</div>}
    <div className="actions">
      <button disabled={busy} onClick={onCancel}>取消</button>
      <button className="confirmDelete" disabled={busy} onClick={() => onConfirm(cleanup)}>
        {busy ? '正在删除…' : '确认删除'}
      </button>
    </div>
  </dialog>
}

const empty = { name: '', members: [] }
export function Groups({ request, Brand, Icon, onImport }) {
  const [data, setData] = useState({ projects: [], groups: [], warnings: [] })
  const [group, setGroup] = useState(null)
  const [draft, setDraft] = useState(empty)
  const [screen, setScreen] = useState('edit')
  const [busy, setBusy] = useState(false)
  const [installing, setInstalling] = useState(false)
  const [error, setError] = useState('')
  const [chosen, setChosen] = useState({})
  const [targets, setTargets] = useState([])
  const [note, setNote] = useState('')
  const [source, setSource] = useState(null)
  const [review, setReview] = useState(null)
  const [records, setRecords] = useState([])
  const [material, setMaterial] = useState(null)
  const [deletion, setDeletion] = useState(null)
  const [wsl, setWsl] = useState(null)
  const [notice, setNotice] = useState(null)
  const online = new Map(data.projects.map(p => [p.id, p]))
  const selections = Object.values(chosen)
  const dirty = selections.length > 0 || !!note.trim() || targets.length > 0
  const editing = screen === 'edit'
  const locked = busy || installing
  const switchLocked = locked || !!wsl || (!editing && screen !== 'group') ||
    (editing ? !!(group || draft.name || draft.members.length) : dirty)
  const send = (op, params = {}) => request({ action: 'groups', op, ...params })
  const scope = { group: group?.id, version: group?.version }
  const plan = { ...scope, targets, selections, note }
  const title = { edit: group ? '管理成员' : '创建项目同步组', group: group?.name, wsl: 'ZCode · WSL 项目',
    native: '原生会话同步', extensions: '扩展同步',
    source: '选择来源内容', review: '预览交接文件', result: '交接文件生成结果', records: '交接记录', read: '本地交接材料' }
  function change(page) { setScreen(page); setError('') }
  function clear() { setChosen({}); setTargets([]); setNote(''); setSource(null); setReview(null) }
  function open(g) {
    clear(); setNotice(null); setRecords([]); setMaterial(null)
    setGroup(g || null); setDraft(g || empty); change(g ? 'group' : 'edit')
  }
  async function run(fn) {
    setBusy(true); setError('')
    try { await fn() } catch (e) { setError(String(e)) } finally { setBusy(false) }
  }
  async function refresh(id = group?.id) {
    const list = await send('list')
    setData(list)
    open(list.groups.find(g => g.id === id) || list.groups[0])
  }
  useEffect(() => { run(() => refresh()) }, [])
  function previewWsl(p, picked) {
    run(async () => setWsl({ ...await send('wslPreview', { source: p.id }), picked }))
  }
  function syncWsl(targets) {
    run(async () => {
      const reply = await send('wslConfirm', { source: wsl.source, targets })
      setWsl({ ...wsl, results: reply.results })
      setData(await send('list'))
    })
  }
  function save() {
    run(async () => {
      const saved = await send('save', { ...scope, name: draft.name, members: draft.members.map(({ id, role }) => ({ id, role })) })
      setData({ ...data, groups: [...data.groups.filter(g => g.id !== saved.id), saved] })
      open(saved)
    })
  }
  function remove(cleanup) {
    run(async () => {
      const result = await send('delete', { ...scope, cleanup, confirmed: true,
        token: cleanup ? deletion.cleanupToken : deletion.token })
      setDeletion(null)
      setData({ ...data, groups: result.groups })
      open(result.groups[0])
      const messages = ['已删除同步组「' + group.name + '」。']
      if (cleanup) messages.push('已清理 ' + result.removed + ' 份材料。')
      else if (result.eligible) messages.push('已保留 ' + result.eligible + ' 份材料。')
      if (result.protected) messages.push(result.protected + ' 份有变动或无法核对，已跳过。')
      if (result.failed) messages.push(result.failed + ' 份清理失败，请检查文件占用或权限。')
      const retained = !cleanup && result.eligible || result.protected || result.failed
      setNotice({ text: messages.join(''), folder: retained ? result.folder : '', warning: !!result.failed })
    })
  }
  const selectedCount = selections.length + (note.trim() ? 1 : 0)
  const fileOnly = handoffOnly(targets, online)
  const nativeReady = !fileOnly && targets.length && selections.length && !note.trim() && selections.every(s => s.kind === 'chat')
  const selectedWsl = selections.length && online.get(selections[0].source)
  const localResume = selectedWsl?.wsl && !note.trim() && selections.every(s =>
    s.kind === 'chat' && s.source === selectedWsl.id) && (!targets.length || (targets.length === 1 &&
    online.get(targets[0])?.agent === 'codex'))
  const tools = { group, run, send, busy: locked, back: () => change('group'), finish: () => open(group) }
  const executable = review?.deliveries?.some(row => ['recover', 'new'].includes(row.status))
  return <div className="app groups">
    <aside>
      <Brand/>
      {(!editing || group) && <button className="newGroup" disabled={switchLocked}
        onClick={() => open(null)}>＋　新建同步组</button>}
      <div className="sideLabel">项目同步组 <span>{data.groups.length}</span></div>
      <nav>
        {data.groups.map(g => <button key={g.id} disabled={switchLocked} title={g.name}
          className={g.id === group?.id ? 'active' : ''} onClick={() => open(g)}>
          <Icon name="folder"/><span>{g.name}<small className="deviceName">{g.members.length} 个成员</small></span>
        </button>)}
        {!data.groups.length && !busy && <p>创建后，可在这里切换项目。</p>}
      </nav>
      <HubButton Icon={Icon} disabled={switchLocked}/>
      <button className="modeLink" disabled={switchLocked} onClick={onImport}><Icon name="swap"/>单次导入</button>
      <Settings blocked={switchLocked} onInstall={setInstalling}/>
      <div className="privacy"><Icon name="shield"/>确认后才写入</div>
    </aside>
    <main>
      <header>
        <h1 title={title[screen]}>{title[screen]}</h1>
        {screen === 'group' && <>
          <button className="soft" disabled={locked || dirty} onClick={() => change('extensions')}>扩展同步</button>
          <button className="soft" disabled={locked || dirty} onClick={() => change('wsl')}>
            <Icon name="cloud"/>WSL 项目</button>
          <button className="soft" disabled={locked || dirty}
            onClick={() => {setDraft(group); change('edit')}}>管理成员</button>
          <button className="soft" disabled={locked} onClick={() => run(async () => {
            setRecords((await send('records', scope)).records); change('records')
          })}>交接记录</button>
        </>}
        {screen === 'wsl' ? <button className="refresh" disabled={locked}
          onClick={() => run(async () => setData(await send('list')))}><Icon name="refresh"/>刷新</button> :
        editing && group ? <button className="deleteLink" disabled={locked}
          onClick={() => run(async () => setDeletion(await send('deletePreview', scope)))}>删除同步组</button> :
        (screen === 'group' || editing) && <button className="refresh" disabled={switchLocked}
          onClick={() => run(() => refresh())}><Icon name="refresh"/>刷新</button>}
      </header>
      {error && !deletion && !wsl && <div className="error" role="alert">{error}</div>}
      {notice && (editing || screen === 'group') && <div role="status" className={'groupNotice' + (notice.warning ? ' warning' : '')}>
        <div>{notice.text}{notice.folder && <div className="outPath">{notice.folder}</div>}</div>
        <button aria-label="关闭删除提示" onClick={() => setNotice(null)}>×</button>
      </div>}
      {data.warnings.length > 0 && (editing || screen === 'group' || screen === 'wsl') &&
        <div className="error">{data.warnings.join(' · ')}</div>}
      {editing && <EditGroup key={draft.id || 'new'} draft={draft} setDraft={setDraft} data={data} busy={locked}
        onSync={previewWsl}/>}
      {screen === 'wsl' && <>
        <div className="groupHint">选择来源项目，在本机 Codex 继续会话。也可以只登记原 WSL 目录。</div>
        <section className="groupContent paper">
          {data.projects.filter(p => p.wsl).map(p =>
            <div key={p.id} className="projectChoice">
              <div><ProjectInfo item={p}/>{!p.connected && <small className="wslReason">{p.reason}</small>}</div>
              <button className="soft" disabled={locked || !p.connected}
                onClick={() => previewWsl(p)}>同步到本机</button>
            </div>)}
          {!data.projects.some(p => p.wsl) && <div className="empty">请在 ZCode 中连接 WSL 发行版后刷新。</div>}
        </section>
      </>}
      {screen === 'group' && <>
        <div className="groupHint">{fileOnly ?
          'Antigravity 接收会话时请使用交接文件。要向其他成员写入原生会话，请取消勾选 Antigravity 后单独同步。' : localResume ?
          <button className="soft" disabled={locked} onClick={() => previewWsl(selectedWsl, selections)}>
            将选中的 {selections.length} 条 WSL 会话接续到本机 Codex</button> :
          '要在目标客户端继续对话，勾选会话和接收成员后点「原生同步」。交接文件仅供手动查看。'}</div>
        <section className="groupContent paper">
          {group.members.map(m => {
            const item = online.get(m.id)
            const selected = selections.filter(r => r.source === m.id).length
            return <div key={m.id} className={'memberRow' + (targets.includes(m.id) ? ' chosen' : '')}>
              <Badge agent={m.agent}/><ProjectInfo item={item || m}/>
              <small>{item && item.connected !== false ? roles[m.role] : '成员离线'}</small>
              <div>{provider(m) && item && item.connected !== false && <button className="soft" disabled={locked} onClick={() => run(async () => {
                const view = await send('inspect', { ...scope, source: m.id })
                const next = { ...chosen }
                let reset = false
                for (const r of selections) if (r.source === m.id && !view.items.some(i => i.id === r.id && i.revision === r.revision)) {
                  delete next[r.id]; reset = true
                }
                if (reset) { setChosen(next); view.warnings.push('内容已变化，请重新选择。') }
                setSource({ member: item, view }); change('source')
              })}>{selected ? '已选 ' + selected + ' 项' : '读取内容'}</button>}</div>
              {receiver(m) ? <label><input type="checkbox" disabled={locked || !item}
                checked={targets.includes(m.id)} onChange={() => setTargets(toggle(targets, m.id))}/>接收</label> : <span/>}
            </div>
          })}
        </section>
        <label className="noteField">交接摘要 <small>可单独发送 · 请仅填写已获准共享的内容</small>
          <textarea value={note} maxLength={20000} disabled={locked} rows={2} placeholder="填写独立摘要，或从上方读取会话与记忆"
            onChange={e => setNote(e.target.value)}/>
        </label>
      </>}
      {screen === 'native' && <NativeReview {...tools} initial={review} plan={plan}/>}
      {screen === 'extensions' && <Extensions {...tools} online={online}/>}
      {screen === 'source' && <Sources {...source} chosen={chosen} setChosen={setChosen}/>}
      {screen === 'records' && <Review group={group} rows={records} records busy={locked}
        onRead={operation => run(async () => {
          setMaterial(await send('read', { ...scope, operation })); change('read')
        })}/>}
      {screen === 'read' && <>
        <div className="groupHint outPath">{material.path}</div>
        <article className="paper"><p>{material.body}</p></article>
      </>}
      {['review','result'].includes(screen) && <>
        <div className="groupHint">{screen === 'review' ? '只生成本机明文文件，不会在接收端创建会话。请核对共享范围与敏感信息。' : fileOnly ?
          '展开「本机路径」，在 Antigravity 对应项目的新会话中附加已核对的文件，作为接续参考。' :
          '已核对表示文件可回读。尚未写入接收端会话。可复制文件路径，或返回同步组使用原生同步。'}</div>
        <Review group={group} rows={review.deliveries} items={review.items}/>
      </>}
      {!['native','extensions'].includes(screen) && <footer className="groupFooter">
        {editing && <>
          <div><b>已选 {draft.members.length} 个成员</b>
            <small>{group ? '移除成员会停止后续交接，保留已有材料。' : '至少选择两个项目，可跨目录或选择同一产品的不同项目。'}</small></div>
          {(group || data.groups.length > 0 || draft.name || draft.members.length > 0) ?
            <button disabled={locked} onClick={() => open(group || data.groups[0])}>取消</button> : null}
          <button className="primary" disabled={locked || !draft.name.trim() || draft.members.length < 2}
            onClick={save}>{group ? '保存修改' : '创建同步组'}</button>
        </>}
        {screen === 'group' && <>
          <div><b>已选 {selectedCount} 项内容 · {targets.length} 个接收成员</b>
            <small>{fileOnly ? '本次生成本地交接文件。' : nativeReady ? '原生同步会把会话写入接收端。' : '仅选会话和接收者可原生同步。'}</small></div>
          {dirty && <button disabled={locked} onClick={clear}>清空选择</button>}
          <button className={nativeReady ? 'soft' : 'primary'} disabled={locked || !targets.length || !selectedCount}
            title="生成 .txt 文件，不写入客户端会话"
            onClick={() => run(async () => { setReview(await send('preview', plan)); change('review') })}>预览交接文件</button>
          <button className={nativeReady ? 'primary' : 'soft'} disabled={locked || !nativeReady}
            title="预览要写入接收端的会话、增量与分支"
            onClick={() => run(async () => { setReview(await send('nativePreview', plan)); change('native') })}>原生同步<Icon name="arrow"/></button>
        </>}
        {['source', 'records', 'wsl'].includes(screen) && <>
          <div>{screen === 'source' ? '已选 ' + selections.length + ' 项来源内容' :
            screen === 'wsl' ? '本机已有目录不会被覆盖' : '只显示当前成员的交接记录'}</div>
          <button className="primary" disabled={locked} onClick={() => {setSource(null);change('group')}}>返回同步组</button>
        </>}
        {screen === 'read' && <button className="primary" onClick={() => {setMaterial(null);change('records')}}>返回记录</button>}
        {screen === 'review' && <>
          <div><b>预计新建 {review.writes} 份 · 共 {review.deliveries.length} 份</b><small>已核对的文件将跳过，不覆盖已有文件。</small></div>
          <button disabled={locked} onClick={() => change('group')}>返回修改</button>
          <button className="primary" disabled={locked || !executable} onClick={() => run(async () => {
            setReview(await send('confirm', { ...plan, token: review.token })); change('result')
          })}>{review.writes ? '确认生成' : '补记回执'}</button>
        </>}
        {screen === 'result' && <>
          <div><b>新建 {review.written} 份 · 已核对 {review.verified} / {review.deliveries.length} 份</b>
            <small>离线、异常和失败项需重新核对。</small></div>
          {review.verified < review.deliveries.length && <button onClick={() => change('group')}>返回复核</button>}
          <button className="primary" onClick={() => open(group)}>完成</button>
        </>}
      </footer>}
    </main>
    {wsl && <WslProject plan={wsl} busy={locked} error={error} onConfirm={syncWsl}
      send={send} run={run} onDone={id => run(async () => {
        const list = await send('list')
        setData(list); setWsl(null)
        if (id && !(editing && (group || draft.name || draft.members.length))) {
          open(list.groups.find(g => g.id === id))
        }
      })}
      onCancel={() => {setWsl(null);setError('')}}/>}
    {deletion && <DeleteGroup group={group} preview={deletion} busy={locked} error={error}
      onCancel={() => {setDeletion(null); setError('')}} onConfirm={remove}/>}
  </div>
}
