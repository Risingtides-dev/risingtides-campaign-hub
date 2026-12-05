import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

const fetchMock = vi.fn<typeof fetch>()
let client: typeof import("./soundOperatorApi")

function respond(body: object, status = 200) {
  fetchMock.mockResolvedValueOnce(Response.json(body, { status }))
}

function csrfHeader() {
  return new Headers(fetchMock.mock.lastCall?.[1]?.headers).get("X-CSRF-Token")
}

beforeEach(async () => {
  vi.resetModules()
  fetchMock.mockReset()
  vi.stubGlobal("fetch", fetchMock)
  client = await import("./soundOperatorApi")
})

afterEach(() => vi.unstubAllGlobals())

describe("Sound Assignments operator client", () => {
  it("uses same-origin cookies and sends the CSRF token on writes only", async () => {
    respond({ authenticated: true, csrf_token: "session-token" })
    await expect(client.operatorSession()).resolves.toBe(true)

    respond([])
    await client.soundOperatorApi("/sounds")
    expect(csrfHeader()).toBeNull()

    respond({})
    await client.soundOperatorApi("/pages/1/playlist/songs/2", { method: "DELETE" })
    expect(fetchMock).toHaveBeenLastCalledWith("/api/sound-assignments/pages/1/playlist/songs/2",
      expect.objectContaining({ credentials: "same-origin", mode: "same-origin", method: "DELETE" }))
    expect(csrfHeader()).toBe("session-token")
  })

  it("uses the token returned by login on subsequent writes and logout", async () => {
    respond({ authenticated: true, csrf_token: "login-token" })
    await client.operatorLogin("operator-password")
    expect(fetchMock).toHaveBeenLastCalledWith("/api/sound-assignments/login",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ password: "operator-password" }) }))
    expect(csrfHeader()).toBeNull()

    respond({ authenticated: true })
    await expect(client.operatorSession()).resolves.toBe(true)
    respond({})
    await client.soundOperatorApi("/sync", { method: "POST" })
    expect(csrfHeader()).toBe("login-token")

    respond({ authenticated: false })
    await client.operatorLogout()
    expect(fetchMock).toHaveBeenLastCalledWith("/api/sound-assignments/logout",
      expect.objectContaining({ method: "POST" }))
    expect(csrfHeader()).toBe("login-token")
    await expect(client.soundOperatorApi("/sounds")).rejects.toThrow("Operator login required.")
    expect(fetchMock).toHaveBeenCalledTimes(4)
  })

  it("surfaces Hub session expiry without treating upstream 401s as expiry", async () => {
    respond({ authenticated: true, csrf_token: "session-token" })
    await client.operatorSession()

    const expired = vi.fn()
    window.addEventListener(client.SOUND_OPERATOR_EXPIRED, expired)
    try {
      respond({ error: "Content Lab credentials rejected" }, 401)
      await expect(client.soundOperatorApi("/posters")).rejects.toThrow("Content Lab credentials rejected")
      expect(expired).not.toHaveBeenCalled()

      respond({ error: "Operator login required." }, 401)
      await expect(client.soundOperatorApi("/sync", { method: "POST" })).rejects.toThrow("Operator login required.")
      expect(csrfHeader()).toBe("session-token")
      expect(expired).toHaveBeenCalledOnce()
      await expect(client.soundOperatorApi("/sounds")).rejects.toThrow("Operator login required.")
      expect(fetchMock).toHaveBeenCalledTimes(3)
    } finally {
      window.removeEventListener(client.SOUND_OPERATOR_EXPIRED, expired)
    }
  })

  it.each([
    [{ authenticated: false }, 401],
    [{ authenticated: false }, 200],
    [{ authenticated: true }, 200],
  ] as const)("requires login when a fresh session check has no token (%j, %i)", async (body, status) => {
    respond(body, status)
    await expect(client.operatorSession()).resolves.toBe(false)
  })

  it("resumes a valid session after a reload and keeps its token on a later poll", async () => {
    // A reload or second tab still has the cookie but no token in module memory.
    respond({ authenticated: true, csrf_token: "cookie-token" })
    await expect(client.operatorSession()).resolves.toBe(true)

    respond({})
    await client.soundOperatorApi("/sync", { method: "POST" })
    expect(csrfHeader()).toBe("cookie-token")

    // A later poll against an older Hub that omits the token keeps the resumed one.
    respond({ authenticated: true })
    await expect(client.operatorSession()).resolves.toBe(true)
    respond({})
    await client.soundOperatorApi("/pages/1/playlist/songs/2", { method: "DELETE" })
    expect(csrfHeader()).toBe("cookie-token")
  })

  it("keeps the token when logout fails", async () => {
    respond({ authenticated: true, csrf_token: "session-token" })
    await client.operatorSession()

    respond({ error: "Logout unavailable" }, 503)
    await expect(client.operatorLogout()).rejects.toThrow("Logout unavailable")
    respond({})
    await client.soundOperatorApi("/sync", { method: "POST" })
    expect(csrfHeader()).toBe("session-token")
  })

  it.each([
    ["an unregistered route", new Response("Not Found", { status: 404, headers: { "Content-Type": "text/html" } })],
    ["the SPA fallback", new Response("<!doctype html>", { status: 200, headers: { "Content-Type": "text/html" } })],
  ])("keeps working without a session when the Hub lacks the session endpoint (%s)", async (_, response) => {
    fetchMock.mockResolvedValueOnce(response)
    await expect(client.operatorSession()).resolves.toBe(true)
    expect(client.operatorLoginAvailable()).toBe(false)

    respond({})
    await client.soundOperatorApi("/sync", { method: "POST" })
    expect(csrfHeader()).toBeNull()

    const expired = vi.fn()
    window.addEventListener(client.SOUND_OPERATOR_EXPIRED, expired)
    try {
      respond({ error: "Operator login required." }, 401)
      await expect(client.soundOperatorApi("/sounds")).rejects.toThrow("Operator login required.")
      expect(expired).toHaveBeenCalledOnce()
      expect(client.operatorLoginAvailable()).toBe(true)
      await expect(client.soundOperatorApi("/sounds")).rejects.toThrow("Operator login required.")
      expect(fetchMock).toHaveBeenCalledTimes(3)
    } finally {
      window.removeEventListener(client.SOUND_OPERATOR_EXPIRED, expired)
    }
  })
})
