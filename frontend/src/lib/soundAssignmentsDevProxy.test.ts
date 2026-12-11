// @vitest-environment node
import http from "node:http"
import type { AddressInfo } from "node:net"
import path from "node:path"
import { fileURLToPath } from "node:url"
import { afterAll, beforeAll, expect, it } from "vitest"
import { createServer, type ViteDevServer } from "vite"

type Hit = { url: string | undefined; host: string | undefined; origin: string | undefined }

const hits: Hit[] = []
let upstream: http.Server
let vite: ViteDevServer

function probe(port: number, requestPath: string, host: string, origin: string) {
  return new Promise<{ status: number; body: string }>((resolve, reject) => {
    const req = http.request({
      host: "127.0.0.1",
      port,
      path: requestPath,
      method: "GET",
      headers: { Host: host, Origin: origin },
    }, (res) => {
      let body = ""
      res.setEncoding("utf8")
      res.on("data", (chunk: string) => { body += chunk })
      res.on("end", () => resolve({ status: res.statusCode ?? 0, body }))
    })
    req.on("error", reject)
    req.end()
  })
}

beforeAll(async () => {
  upstream = http.createServer((req, res) => {
    const origin = req.headers.origin
    hits.push({
      url: req.url,
      host: req.headers.host,
      origin: Array.isArray(origin) ? origin[0] : origin,
    })
    res.writeHead(200, { "content-type": "application/json" })
    res.end('{"authenticated":false}')
  })
  await new Promise<void>((resolve, reject) => {
    upstream.once("error", (error: Error & { code?: string }) => {
      if (error.code === "EADDRINUSE") {
        reject(new Error("127.0.0.1:5055 is already in use; this dev-proxy test needs that port"))
        return
      }
      reject(error)
    })
    upstream.listen(5055, "127.0.0.1", () => resolve())
  })
  vite = await createServer({
    configFile: path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../vite.config.ts"),
    server: { host: "127.0.0.1", port: 51991, strictPort: true },
    logLevel: "silent",
  })
  await vite.listen()
}, 30_000)

afterAll(async () => {
  await vite?.close()
  if (upstream) await new Promise<void>((resolve) => upstream.close(() => resolve()))
})

it("proxies only Sound Assignments and keeps the browser Host and Origin", async () => {
  const address = vite.httpServer?.address()
  if (!address || typeof address === "string") throw new Error("Vite did not listen on a TCP port")
  const browserHost = `127.0.0.1:${(address as AddressInfo).port}`
  const origin = `http://${browserHost}`

  const session = await probe(address.port, "/api/sound-assignments/session", browserHost, origin)
  const query = await probe(address.port, "/api/sound-assignments?x=1", browserHost, origin)
  const campaigns = await probe(address.port, "/api/campaigns", browserHost, origin)
  const neighbor = await probe(address.port, "/api/sound-assignments-extra", browserHost, origin)

  expect(session).toMatchObject({ status: 200, body: '{"authenticated":false}' })
  expect(query).toMatchObject({ status: 200, body: '{"authenticated":false}' })
  // Unmatched API paths stay on the Vite SPA instead of reaching Flask.
  expect(campaigns.body).toContain("<title>Campaign Hub</title>")
  expect(neighbor.body).toContain("<title>Campaign Hub</title>")
  expect(hits).toEqual([
    { url: "/api/sound-assignments/session", host: browserHost, origin },
    { url: "/api/sound-assignments?x=1", host: browserHost, origin },
  ])
})
