// The adapter rechecks its persisted opt-in on every save, including background ticks.
export function hubController(send, notify) {
  let state = { enabled: false, independent: false, directory: '', busy: false, ready: false, result: null, error: '' }
  const set = patch => { state = { ...state, ...patch }; notify(state) }
  async function run(work) {
    if (state.busy) return
    set({ busy: true, error: '' })
    try { await work() }
    catch (error) { set({ error: String(error) }) }
    finally { set({ busy: false }) }
  }
  async function save() {
    if (!state.enabled) return
    const result = await send('hubSave')
    if (!result.enabled) set({ ...await send('hubSettings'), enabled: false, result: null })
    else set({ result, last: Date.now() })
  }
  return {
    snapshot: () => state,
    start: () => run(async () => {
      set({ ...await send('hubSettings'), ready: true })
      await save()
    }),
    configure: (directory, enabled, independent = state.independent) => run(async () => {
      set({ ...await send('hubConfigure', { directory, enabled, independent }), result: null, ready: true })
      await save()
    }),
    tick: () => state.enabled && run(save)
  }
}
