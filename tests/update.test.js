import test from 'node:test'
import assert from 'node:assert/strict'
import { updateController } from '../ui/update.js'

function fixture(saved, hook = () => {}) {
  const calls = []
  const storage = { getItem: () => saved, setItem: (_, value) => { saved = value } }
  const run = async (command, args) => {
    calls.push([command, args])
    hook(command)
    if (command === 'check_update') return '1.2.3'
  }
  const create = () => updateController(storage, run, () => {}, () => true)
  return { calls, control: create(), create }
}

test('enabled by default and installs the checked version', async () => {
  const { calls, control } = fixture()
  assert.equal(control.snapshot().enabled, true)
  await control.run('auto')
  assert.deepEqual(calls, [['check_update', undefined], ['download_update', { version: '1.2.3' }],
    ['finish_update', { install: true }]])
})

test('disabled survives restart and allows manual check without silent installation', async () => {
  const { calls, control, create } = fixture()
  control.toggle(false)
  const restarted = create()
  await restarted.run('auto')
  assert.equal(calls.length, 0)
  await restarted.run('manual')
  assert.deepEqual(calls, [['check_update', undefined]])
  await restarted.run('install')
  assert.deepEqual(calls.at(-1), ['finish_update', { install: true }])
  assert.equal(restarted.snapshot().enabled, false)
})

test('disabling while a download is pending discards it', async () => {
  const { calls, control } = fixture('true', command => {
    if (command === 'download_update') control.toggle(false)
  })
  await control.run('auto')
  assert.deepEqual(calls.at(-1), ['finish_update', { install: false }])
})

test('automatic check cannot take over a pending manual decision', async () => {
  const { calls, control } = fixture()
  await control.run('manual')
  control.toggle(false)
  control.toggle(true)
  await control.run('auto')
  assert.equal(control.snapshot().phase, 'available')
  assert.match(control.snapshot().message, /1\.2\.3/)
  assert.deepEqual(calls, [['check_update', undefined]])
})

test('failed verification never installs', async () => {
  const { calls, control } = fixture('true', command => {
    if (command === 'download_update') throw Error('invalid signature')
  })
  await control.run('auto')
  assert.equal(control.snapshot().phase, 'error')
  assert.ok(!calls.some(([name]) => name === 'finish_update'))
})

test('download reports progress and recovery, and a late message cannot hide a failure', async () => {
  const messages = []
  let report
  const control = updateController({ getItem: () => null }, async (command, args, progress) => {
    if (command === 'check_update') return '1.2.3'
    if (command === 'download_update') {
      report = progress
      progress({ received: 5, total: 10, retry: 0 })
      progress({ received: 5, total: 10, retry: 1 })
      throw new Error('下载中断')
    }
    assert.fail('an incomplete update must not be installed')
  }, state => messages.push(state.message), () => true)
  await control.run('auto')
  assert.ok(messages.some(text => text.includes('50%')))
  assert.ok(messages.some(text => text.includes('重试')))
  report({ received: 10, total: 10, retry: 0 })
  assert.match(control.snapshot().message, /下载中断/)
})

test('no background installation when a transfer is in progress', async () => {
  const calls = []
  const control = updateController({ getItem: () => null }, async command => {
    calls.push(command)
    return '1.2.3'
  }, () => {}, () => false)
  await control.run('auto')
  assert.deepEqual(calls, ['check_update'])
  assert.equal(control.snapshot().phase, 'available')
})
