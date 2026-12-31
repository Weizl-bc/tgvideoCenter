let tokenPromise: Promise<string> | null = null

async function token(): Promise<string> {
  if (!tokenPromise) {
    tokenPromise = fetch('/api/v1/session').then(async response => {
      if (!response.ok) throw new Error('无法连接本机服务')
      return (await response.json() as { token: string }).token
    }).catch(error => { tokenPromise = null; throw error })
  }
  return tokenPromise
}

export async function get<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch('/api/v1' + path, { signal })
  return read<T>(response)
}

export async function post<T>(path: string, body: unknown = {}): Promise<T> {
  const response = await fetch('/api/v1' + path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Local-Token': await token() },
    body: JSON.stringify(body),
  })
  if (response.status === 403) tokenPromise = null
  return read<T>(response)
}

async function read<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const error = await response.json().catch(() => ({})) as { message?: string }
    throw new Error(error.message || '本机服务请求失败')
  }
  return await response.json() as T
}

export function requestId(): string {
  return crypto.randomUUID()
}

export function query(values: Record<string, string | number | boolean | null | undefined>): string {
  const params = new URLSearchParams()
  Object.entries(values).forEach(([key, value]) => {
    if (value !== null && value !== undefined && value !== '' && value !== false) params.set(key, String(value))
  })
  return params.toString()
}
