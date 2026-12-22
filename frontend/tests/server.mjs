import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { createInterface } from 'node:readline'
import { once } from 'node:events'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const testsDir = dirname(fileURLToPath(import.meta.url))
const frontendDir = resolve(testsDir, '..')
const repoRoot = resolve(frontendDir, '..')

export async function startAtlas(mode, extraEnv = {}) {
  const env = {
    ...process.env,
    ATLAS_WEB_DIST: process.env.ATLAS_WEB_DIST || resolve(frontendDir, 'dist-c2'),
    ...extraEnv,
  }
  const python = process.env.PYTHON || (process.platform === 'win32'
    ? resolve(repoRoot, '.venv/Scripts/python.exe')
    : resolve(repoRoot, '.venv/bin/python'))
  const server = spawn(
    python,
    [resolve(testsDir, 'atlas_server.py'), mode],
    { stdio: ['pipe', 'pipe', 'inherit'], env },
  )
  async function close() {
    if (server.exitCode == null) {
      server.stdin.end()
      await once(server, 'exit')
    }
  }
  const lines = createInterface({ input: server.stdout })[Symbol.asyncIterator]()
  const port = (await lines.next()).value
  assert.match(port, /^\d+$/)
  return {
    close,
    url: 'http://127.0.0.1:' + port + '/',
    async rotate() {
      server.stdin.write('rotate\n')
      if ((await lines.next()).value !== 'rotated') throw Error('Token rotation failed')
    },
  }
}
