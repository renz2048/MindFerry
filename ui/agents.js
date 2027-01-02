export const agents = {
  codex: 'Codex', zcode: 'ZCode', dsh: 'DSH', workbuddy: 'WorkBuddy', antigravity: 'Antigravity'
}

export const marks = { codex: '›_', zcode: 'Z', dsh: 'D', workbuddy: 'W', antigravity: 'A' }

export function handoffOnly(targets, members) {
  return targets.some(id => members.get(id)?.agent === 'antigravity')
}
