import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import ts from 'typescript'

const source = await readFile(new URL('../vite.catalog.ts', import.meta.url), 'utf8')
const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext } }).outputText

test('private catalog is used only when a vault is configured', async () => {
  const vault = process.env.RAG_VAULT_PATH
  const output = process.env.RAG_V2_CATALOG_OUTPUT
  try {
    delete process.env.RAG_VAULT_PATH
    process.env.RAG_V2_CATALOG_OUTPUT = 'C:\\synthetic\\catalog.json'
    const publicModule = await import(`data:text/javascript;base64,${Buffer.from(js + '\n// public').toString('base64')}`)
    assert.deepEqual(publicModule.catalogAlias, [])
    process.env.RAG_VAULT_PATH = 'synthetic-vault'
    const privateModule = await import(`data:text/javascript;base64,${Buffer.from(js + '\n// private').toString('base64')}`)
    assert.deepEqual(privateModule.catalogAlias, [{ find: './knowledge-contract.generated.json', replacement: 'C:/synthetic/catalog.json' }])
  } finally {
    if (vault === undefined) delete process.env.RAG_VAULT_PATH; else process.env.RAG_VAULT_PATH = vault
    if (output === undefined) delete process.env.RAG_V2_CATALOG_OUTPUT; else process.env.RAG_V2_CATALOG_OUTPUT = output
  }
})
