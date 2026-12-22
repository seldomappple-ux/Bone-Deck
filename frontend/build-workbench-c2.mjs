// Clean, self-contained C2 builder: builds purely from frontend/src/ with ZERO legacy dist or prototype dependencies.
import { build } from 'vite'
import { cp, copyFile, mkdir, readdir, readFile, rm, writeFile } from 'node:fs/promises'
import { createHash } from 'node:crypto'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const frontendDir = fileURLToPath(new URL('.', import.meta.url))
process.chdir(frontendDir)

const argIdx = process.argv.indexOf('--out-dir')
const outRoot = resolve(
  argIdx >= 0 && process.argv[argIdx + 1]
    ? process.argv[argIdx + 1]
    : process.env.ATLAS_BUILD_OUT || 'dist-c2',
)
const dest = resolve(outRoot, 'workbench-c2')

await rm(dest, { recursive: true, force: true })
await mkdir(resolve(dest, 'build'), { recursive: true })

// 1. Build React dashboard widget (WorkBenchDashboard) from frontend/src/workbench.tsx
await build({
  configFile: false,
  publicDir: false,
  define: { 'process.env.NODE_ENV': '"production"' },
  build: {
    outDir: resolve(dest, 'build'),
    emptyOutDir: true,
    lib: {
      entry: 'src/workbench.tsx',
      name: 'WorkBenchDashboard',
      formats: ['iife'],
      fileName: () => 'dashboard.js',
    },
  },
})

// 2. Build React C2 free desktop engine (C2) from frontend/src/desktop/index.tsx
await build({
  configFile: false,
  publicDir: false,
  define: { 'process.env.NODE_ENV': '"production"' },
  build: {
    outDir: dest,
    emptyOutDir: false,
    lib: {
      entry: 'src/desktop/index.tsx',
      name: 'C2',
      formats: ['iife'],
      fileName: () => 'desktop.js',
    },
  },
})

// 3. Copy clean shell source, CSS, icons, and demo assets directly from frontend/src/shell/
await copyFile('src/desktop/desktop.css', resolve(dest, 'desktop.css'))
for (const file of [
  'index.html',
  'deck.svg',
  'icons.js',
  'detail.js',
  'workspace.js',
  'lab.js',
  'filter-layout.js',
  'assistant.js',
  'atlas-bridge.js',
  'atlas-live.js',
]) {
  await copyFile(resolve('src/shell', file), resolve(dest, file))
}
await cp('src/shell/styles', resolve(dest, 'styles'), { recursive: true })
await cp('src/shell/assets', resolve(outRoot, 'assets'), { recursive: true })

// Keep the dashboard, its live data adapter and styles on the same build after refresh.
const hash = createHash('sha256')
for (const file of (await readdir(dest, { recursive: true })).sort()) {
  if (/\.(js|css|html)$/.test(file)) hash.update(file).update(await readFile(resolve(dest, file)))
}
const version = hash.digest('hex').slice(0, 16)
const index = resolve(dest, 'index.html')
const html = await readFile(index, 'utf8')
await writeFile(index, html.replace(/(src|href)="([^"]+\.(?:js|css))"/g, `$1="$2?v=${version}"`))

console.log(`Built C2 cleanly from source -> ${dest}`)
