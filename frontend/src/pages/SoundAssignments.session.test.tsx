import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { afterEach, describe, expect, it, vi } from "vitest"
import SoundAssignments from "./SoundAssignments"

type Call = { url: string; method: string; csrf: string | null; body: string | null }

const calls: Call[] = []
const routes = new Map<string, () => Response>()

function json(body: unknown, status = 200) {
  return () => Response.json(body, { status })
}

function installFetch() {
  calls.length = 0
  routes.clear()
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    const method = (init?.method ?? "GET").toUpperCase()
    const csrf = new Headers(init?.headers).get("X-CSRF-Token")
    const body = typeof init?.body === "string" ? init.body : null
    calls.push({ url, method, csrf, body })
    const handler = routes.get(`${method} ${url}`)
    if (!handler) return Response.json({ error: `unmocked ${method} ${url}` }, { status: 500 })
    return handler()
  }))
}

function roster() {
  routes.set("GET /api/sound-assignments/posters", json([]))
  routes.set("GET /api/sound-assignments/pages", json({ pages: [] }))
  routes.set("GET /api/sound-assignments/sounds?active_only=false", json([]))
  routes.set("GET /api/sound-assignments/playlists", json({}))
  routes.set("GET /api/sound-assignments/status", json({
    bot_running: false,
    sounds_bot_configured: false,
    sounds_bot_running: false,
    poster_count: 0,
    total_inventory: 0,
    schedule: {},
  }))
}

function memoryStorage() {
  const store = new Map<string, string>()
  return {
    get length() { return store.size },
    clear() { store.clear() },
    getItem(key: string) { return store.get(key) ?? null },
    setItem(key: string, value: string) { store.set(key, value) },
    removeItem(key: string) { store.delete(key) },
    key(index: number) { return [...store.keys()][index] ?? null },
  }
}

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <SoundAssignments />
    </QueryClientProvider>,
  )
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.resetModules()
})

describe("Sound Assignments operator page", () => {
  it("does not fetch the roster until login, then sends CSRF and returns to sign-in on logout", async () => {
    installFetch()
    const local = memoryStorage()
    const sessionStore = memoryStorage()
    vi.stubGlobal("localStorage", local)
    vi.stubGlobal("sessionStorage", sessionStore)
    routes.set("GET /api/sound-assignments/session", json({ authenticated: false }))
    renderPage()
    expect(await screen.findByLabelText("Operator password")).toBeInTheDocument()
    expect(calls.map((call) => call.url)).toEqual(["/api/sound-assignments/session"])

    routes.set("POST /api/sound-assignments/login", json({ authenticated: true, csrf_token: "login-token" }))
    roster()
    routes.set("POST /api/sound-assignments/sync", json({
      active_campaigns: 0, completed_campaigns: 0, sounds_added: 0, sounds_deactivated: 0,
      sounds_reactivated: 0, matched_deterministic: 0, matched_ai: 0, unmatched: [], errors: [],
    }))
    await userEvent.type(screen.getByLabelText("Operator password"), "operator-password")
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }))
    expect(await screen.findByRole("button", { name: "Sign out" })).toBeInTheDocument()
    expect(await screen.findByText(/Pick a sound/)).toBeInTheDocument()
    const login = calls.find((call) => call.url === "/api/sound-assignments/login")
    expect(login).toMatchObject({ method: "POST", csrf: null, body: JSON.stringify({ password: "operator-password" }) })
    expect(calls.some((call) => call.url === "/api/sound-assignments/posters")).toBe(true)

    await userEvent.click(screen.getByRole("button", { name: "Sync Sounds" }))
    await waitFor(() => {
      expect(calls.some((call) => call.url === "/api/sound-assignments/sync" && call.csrf === "login-token")).toBe(true)
    })
    expect(local.length).toBe(0)
    expect(sessionStore.length).toBe(0)

    routes.set("POST /api/sound-assignments/logout", json({ authenticated: false }))
    await userEvent.click(screen.getByRole("button", { name: "Sign out" }))
    expect(await screen.findByLabelText("Operator password")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Sign out" })).not.toBeInTheDocument()
  })

  it("recovers the CSRF token from the session and returns to sign-in when it expires", async () => {
    installFetch()
    vi.resetModules()
    routes.set("GET /api/sound-assignments/session", json({ authenticated: true, csrf_token: "recovered-token" }))
    roster()
    routes.set("POST /api/sound-assignments/sync", json({ error: "Operator login required." }, 401))
    const fresh = await import("./SoundAssignments")
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <fresh.default />
      </QueryClientProvider>,
    )
    expect(await screen.findByRole("button", { name: "Sync Sounds" })).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: "Sync Sounds" }))
    expect(await screen.findByRole("alert")).toHaveTextContent("Operator session expired. Sign in again.")
    expect(screen.getByLabelText("Operator password")).toBeInTheDocument()
    const sync = calls.find((call) => call.url === "/api/sound-assignments/sync")
    expect(sync).toMatchObject({ method: "POST", csrf: "recovered-token" })
  })

  it("hides sign-out when the session endpoint is the older HTML fallback", async () => {
    installFetch()
    routes.set("GET /api/sound-assignments/session", () => new Response("<!doctype html>", {
      status: 200,
      headers: { "Content-Type": "text/html" },
    }))
    roster()
    renderPage()
    expect(await screen.findByText(/Pick a sound/)).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Sign out" })).not.toBeInTheDocument()
    expect(calls.filter((call) => call.url !== "/api/sound-assignments/session").every((call) => call.csrf === null)).toBe(true)
    expect(calls.some((call) => call.url === "/api/sound-assignments/posters")).toBe(true)
  })
})
