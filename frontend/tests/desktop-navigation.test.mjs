import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import vm from 'node:vm'

async function loadDesktop() {
  const actions = []
  const context = vm.createContext({ window: { offerDesktop: {
    select: role => actions.push(['select', role]), back: () => actions.push(['web-back']),
  } } })
  const vue = new vm.SyntheticModule(['reactive', 'ref'], function () {
    this.setExport('reactive', value => value)
    this.setExport('ref', value => ({ value }))
  }, { context })
  const module = new vm.SourceTextModule(await fs.readFile(new URL('../src/desktop.js', import.meta.url), 'utf8'), { context })
  await module.link(() => vue); await module.evaluate()
  return { desktop: module.namespace, actions }
}

test('return to collection works from a native page with no website history', async () => {
  const { desktop, actions } = await loadDesktop()
  desktop.desktopState.active = 'company'
  desktop.desktopState.canBack = false
  const router = { push: async path => { actions.push(['route', path]); return 'completed' } }
  const result = await desktop.returnToCollection(router)
  assert.deepEqual(actions, [['select', 'manage'], ['route', '/collect']])
  assert.equal(result, 'completed')
});

test('return targets the collection root even when the stored page is a media or BOSS task', async () => {
  const { desktop, actions } = await loadDesktop()
  desktop.desktopState.active = 'manage'
  const router = { currentRoute: { value: { path: '/collect', query: { tab: 'company' } } },
    push: async path => { actions.push(['route', path]) },
    back: () => { throw Error('must not use route history') } }
  await desktop.returnToCollection(router)
  assert.deepEqual(actions, [['select', 'manage'], ['route', '/collect']])
  assert.equal(desktop.desktopState.bossRole, 'company')
});
