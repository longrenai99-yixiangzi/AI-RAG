import test from 'node:test'
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { spawnSync } from 'node:child_process'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const sync = resolve(here, '../../scripts/sync_knowledge_contract.mjs')
const catalog = resolve(here, '../src/data/knowledge-contract.generated.json')
const digest = () => createHash('sha256').update(readFileSync(catalog)).digest('hex')

test('public prebuild preserves empty catalog without a vault', () => {
  const env = { ...process.env }
  delete env.RAG_VAULT_PATH
  const before = digest()
  const result = spawnSync(process.execPath, [sync], { env, encoding: 'utf8' })
  assert.equal(result.status, 0)
  assert.equal(digest(), before)
})

test('private generation fails explicitly if the configured interpreter is unavailable', () => {
  const env = { ...process.env, RAG_VAULT_PATH: 'synthetic-vault', RAG_SYNC_PYTHON: 'nonexistent-rag-python-test' }
  const before = digest()
  const result = spawnSync(process.execPath, [sync], { env, encoding: 'utf8' })
  assert.notEqual(result.status, 0)
  assert.equal(digest(), before)
})
