const BASE = "/api/sound-assignments"
const LOGIN_REQUIRED = "Operator login required."
export const SOUND_OPERATOR_EXPIRED = "sound-operator-expired"

let csrfToken: string | undefined

class SoundOperatorLoginRequired extends Error {
  constructor() {
    super(LOGIN_REQUIRED)
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const method = (init.method ?? "GET").toUpperCase()
  const token = csrfToken
  const headers = new Headers(init.headers)
  if (init.body) headers.set("Content-Type", "application/json")
  if (method !== "GET" && token) headers.set("X-CSRF-Token", token)

  const response = await fetch(`${BASE}${path}`, {
    ...init,
    headers,
    credentials: "same-origin",
    mode: "same-origin",
    cache: "no-store",
    redirect: "error",
  })
  if (response.ok) return response.json()

  const body = await response.json().catch(() => null)
  // Content Lab can also return 401. The Hub gate has a specific error.
  const loginRequired = body?.error === LOGIN_REQUIRED
    || (path === "/session" && body?.authenticated === false)
  if (response.status === 401 && loginRequired) {
    if (token && token === csrfToken && !init.signal?.aborted) {
      csrfToken = undefined
      window.dispatchEvent(new Event(SOUND_OPERATOR_EXPIRED))
    }
    throw new SoundOperatorLoginRequired()
  }
  throw new Error(body?.detail || body?.error || `Request failed (${response.status})`)
}

export async function soundOperatorApi<T>(path: string, init?: RequestInit): Promise<T> {
  if (!csrfToken) throw new SoundOperatorLoginRequired()
  return request<T>(path, init)
}

type SessionResponse = { authenticated: boolean; csrf_token?: string }

export async function operatorSession(signal?: AbortSignal): Promise<boolean> {
  const token = csrfToken
  const session = await request<SessionResponse>("/session", { signal }).catch((error): SessionResponse => {
    if (error instanceof SoundOperatorLoginRequired) return { authenticated: false }
    throw error
  })
  signal?.throwIfAborted()
  if (token === csrfToken) {
    // Some versions of the session endpoint only return the authentication flag.
    csrfToken = session.authenticated === true
      ? (typeof session.csrf_token === "string" && session.csrf_token) || token
      : undefined
  }
  return Boolean(csrfToken)
}

export async function operatorLogin(password: string): Promise<void> {
  const session = await request<SessionResponse>("/login", {
    method: "POST",
    body: JSON.stringify({ password }),
  })
  if (session.authenticated !== true || typeof session.csrf_token !== "string" || !session.csrf_token) {
    throw new Error("Operator login did not return a session token.")
  }
  csrfToken = session.csrf_token
}

export async function operatorLogout(): Promise<void> {
  try {
    await soundOperatorApi<SessionResponse>("/logout", { method: "POST" })
  } catch (error) {
    if (!(error instanceof SoundOperatorLoginRequired)) throw error
    return
  }
  csrfToken = undefined
}
