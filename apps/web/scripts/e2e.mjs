import { spawnSync } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { fileURLToPath } from 'node:url'

const args = process.argv.slice(2)
const projectOption = args.findIndex((arg) => arg === '--project' || arg.startsWith('--project='))
const engine = projectOption < 0 ? 'chromium'
  : args[projectOption].split('=')[1] ?? args[projectOption + 1]
if (!['chromium', 'firefox', 'webkit'].includes(engine)) {
  throw new Error('Select one browser project per run: chromium, firefox, or webkit')
}
const cli = fileURLToPath(new URL('../node_modules/@playwright/test/cli.js', import.meta.url))
const result = spawnSync(process.execPath, [
  cli, 'test', ...(projectOption < 0 ? ['--project=chromium'] : []), ...args,
], {
  stdio: 'inherit', env: { ...process.env, SCHEDULER_E2E_ENGINE: engine, SCHEDULER_E2E_RUN: randomUUID() },
})
if (result.error) throw result.error
process.exitCode = result.status ?? 1
