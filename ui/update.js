const key = 'mindferry.autoUpdate'

export function updateController(storage, invoke, notify, canInstall) {
  // Only an absent preference defaults to enabled. On unreadable storage, fail closed.
  let enabled = false
  let warning = ''
  try { enabled = (storage.getItem(key) ?? 'true') === 'true' }
  catch { warning = '无法读取设置，本次已关闭自动更新。' }
  let state = { enabled, phase: 'idle', message: warning, version: null }
  let revision = 0
  function set(patch) {
    state = { ...state, ...patch }
    notify(state)
  }
  function toggle(value) {
    try { storage.setItem(key, String(value)) }
    catch { set({ message: '无法保存设置，请检查本机存储。' }); return }
    revision++
    const keep = ['available', 'installed', 'downloading'].includes(state.phase)
    set({ enabled: value, message: keep ? state.message : '' })
  }
  async function install(version, valid) {
    set({ phase: 'downloading', message: '正在下载并验证 v' + version + '…' })
    let active = true
    try {
      await invoke('download_update', { version }, ({ received, total, retry }) => {
        if (!active) return
        const amount = total ? Math.floor(100 * received / total) + '%' : (received / 1048576).toFixed(1) + ' MiB'
        const message = retry ? `下载中断，已收到 ${amount}，正在第 ${retry} 次重试…`
          : received === total ? `正在验证 v${version} 的签名…` : `正在下载 v${version}，已收到 ${amount}`
        set({ message })
      })
    } finally {
      active = false
    }
    if (!valid() || !canInstall()) {
      await invoke('finish_update', { install: false })
      set({ phase: 'available', message: '发现新版本 v' + version + '，尚未安装。' })
      return
    }
    set({ phase: 'installing', message: '正在安装 v' + version + '…' })
    await invoke('finish_update', { install: true })
    set({ phase: 'installed', message: '已安装 v' + version + '，重启 MindFerry 后生效。' })
  }
  async function run(mode) {
    const automatic = mode === 'auto'
    if ((automatic && (!state.enabled || state.phase !== 'idle')) ||
        !['idle', 'available', 'error'].includes(state.phase)) return
    const start = revision
    const valid = () => !automatic || (state.enabled && start === revision)
    try {
      if (mode === 'install' && state.version && state.phase === 'available') {
        // Recheck in case an interrupted automatic download consumed the staged update.
        const selected = state.version
        set({ phase: 'checking', message: '正在确认版本…' })
        const version = await invoke('check_update')
        if (version === selected) return await install(version, valid)
        set({ version, phase: version ? 'available' : 'idle',
          message: version ? '可用版本已变更为 v' + version : '当前已是最新版本。' })
        return
      }
      set({ phase: 'checking', message: '正在检查更新…', version: null })
      const version = await invoke('check_update')
      if (!valid()) { set({ phase: 'idle', message: '' }); return }
      if (!version) { set({ phase: 'idle', message: '当前已是最新版本。' }); return }
      set({ version, phase: 'available', message: '发现新版本 v' + version })
      if (automatic && canInstall()) await install(version, valid)
    } catch (error) {
      set({ phase: 'error', message: String(error) })
    }
  }
  return { run, toggle, snapshot: () => state }
}
