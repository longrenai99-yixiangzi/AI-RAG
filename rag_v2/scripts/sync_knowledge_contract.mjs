import { spawnSync } from 'node:child_process'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const folder = dirname(fileURLToPath(import.meta.url))
if (!process.env.RAG_VAULT_PATH) {
  console.log('RAG_VAULT_PATH is not set; using the empty public catalog.')
  process.exit(0)
}
const root = resolve(folder, '../..')
const python = process.env.RAG_SYNC_PYTHON || resolve(root, process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python')
const result = spawnSync(python, [resolve(folder, 'sync_knowledge_contract.py')], { cwd: root, stdio: 'inherit' })
if (result.error) throw result.error
process.exit(result.status ?? 1)
