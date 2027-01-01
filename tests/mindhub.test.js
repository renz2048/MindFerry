import test from 'node:test'
import assert from 'node:assert/strict'
import { hubController } from '../ui/hub.js'

function setup(enabled) {
  const calls = []
  let pref = { enabled, directory: 'D:/MindHub' }
  const control = hubController(async (op, args) => {
    calls.push(op)
    if (op === 'hubConfigure') pref = { ...args }
    if (op === 'hubSave') return { enabled: true, projects: 2, written: 1, chats: 3, memories: 1, warnings: [] }
    return pref
  }, () => {})
  return { calls, control }
}

test('disabled never saves on startup or periodic checks, enabling saves immediately', async () => {
  const { control, calls } = setup(false)
  await control.start()
  await control.tick()
  assert.deepEqual(calls, ['hubSettings'])
  await control.configure('D:/MindHub', true)
  assert.equal(control.snapshot().result.chats, 3)
  await control.tick()
  await control.configure('D:/MindHub', false)
  await control.tick()
  assert.equal(calls.filter(op => op === 'hubSave').length, 2)
  assert.equal(control.snapshot().enabled, false)
})

test('enabled resumes on startup, failures stay visible and retry on the next tick', async () => {
  let saves = 0
  const control = hubController(async op => {
    if (op === 'hubSettings') return { enabled: true, directory: 'C:/MindHub' }
    if (++saves === 1) throw Error('disk offline')
    return { enabled: true, projects: 1, written: 1, warnings: [] }
  }, () => {})
  await control.start()
  assert.match(control.snapshot().error, /disk offline/)
  await control.tick()
  assert.equal(control.snapshot().error, '')
  assert.equal(control.snapshot().result.written, 1)
})

test('periodic saves never overlap and a disabled backend takes precedence', async () => {
  let release, calls = 0
  const control = hubController(async op => {
    if (op === 'hubSettings') return { enabled: true, directory: 'C:/MindHub' }
    calls++
    return new Promise(resolve => { release = resolve })
  }, () => {})
  const first = control.start()
  await new Promise(resolve => setImmediate(resolve))
  await control.tick()
  assert.equal(calls, 1)
  release({ enabled: false })
  await first
  assert.equal(control.snapshot().enabled, false)
})

test('independent memory is opt-in and survives changing the save folder', async () => {
  const { control } = setup(false)
  await control.start()
  assert.equal(control.snapshot().independent, false)
  await control.configure('D:/MindHub', true, true)
  assert.equal(control.snapshot().independent, true)
  await control.configure('D:/Moved', true)
  assert.equal(control.snapshot().independent, true)
  await control.configure('D:/Moved', true, false)
  assert.equal(control.snapshot().independent, false)
  assert.equal(control.snapshot().enabled, true)
})
