const BASE = "/api/sound-assignments"
const LOGIN_REQUIRED = "Operator login required."
export const SOUND_OPERATOR_EXPIRED = "sound-operator-expired"

let csrfToken: string | undefined
// True while the deployed Hub has no operator session endpoint (the gate ships
// separately). The proxy then accepts requests without a session, as before.
let gateMissing = false

class SoundOperatorGateMissing extends Error {}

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
  if (path === "/session") {
    // An unregistered route answers 404, or 200 with the SPA's index.html.
    const json = response.headers.get("Content-Type")?.includes("application/json")
    if (response.status === 404 || (response.ok && !json)) throw new SoundOperatorGateMissing()
  }
  if (response.ok) return response.json()

  const body = await response.json().catch(() => null)
  // Content Lab can also return 401. The Hub gate has a specific error.
  const loginRequired = body?.error === LOGIN_REQUIRED
    || (path === "/session" && body?.authenticated === false)
  if (response.status === 401 && loginRequired) {
    if (((token && token === csrfToken) || (!token && gateMissing)) && !init.signal?.aborted) {
      csrfToken = undefined
      gateMissing = false
      window.dispatchEvent(new Event(SOUND_OPERATOR_EXPIRED))
    }
    throw new SoundOperatorLoginRequired()
  }
  throw new Error(body?.detail || body?.error || `Request failed (${response.status})`)
}

export async function soundOperatorApi<T>(path: string, init?: RequestInit): Promise<T> {
  if (!csrfToken && !gateMissing) throw new SoundOperatorLoginRequired()
  return request<T>(path, init)
}

/** Whether the Hub has operator login; false while the session endpoint is absent. */
export function operatorLoginAvailable(): boolean {
  return !gateMissing
}

type SessionResponse = { authenticated: boolean; csrf_token?: string; missing?: boolean }

export async function operatorSession(signal?: AbortSignal): Promise<boolean> {
  const token = csrfToken
  const session = await request<SessionResponse>("/session", { signal }).catch((error): SessionResponse => {
    if (error instanceof SoundOperatorLoginRequired) return { authenticated: false }
    if (error instanceof SoundOperatorGateMissing) return { authenticated: false, missing: true }
    throw error
  })
  signal?.throwIfAborted()
  gateMissing = session.missing === true
  if (gateMissing) {
    csrfToken = undefined
    return true
  }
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
