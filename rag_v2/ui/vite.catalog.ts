const env = (globalThis as { process?: { env?: Record<string, string | undefined> } }).process?.env
const privateCatalog = env?.RAG_VAULT_PATH ? env.RAG_V2_CATALOG_OUTPUT : undefined

export const catalogAlias = privateCatalog
  ? [{ find: './knowledge-contract.generated.json', replacement: privateCatalog.replace(/\\/g, '/') }]
  : []
