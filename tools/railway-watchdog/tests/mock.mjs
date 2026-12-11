// Local stand-in for the Railway GraphQL API, a health URL, and the GitHub issues API.
// Test-only: driven by tests/smoke.sh. Usage: node tests/mock.mjs <port>
//   POST /__set     merge JSON into the fake world (services, billing, billingFail, failIds, health, failRailway)
//                   Omit billing.over to simulate an incomplete spending-cap response.
//   GET  /__log     {calls: [...railway mutations...], issues: [...], comments: [...], authFails}
import http from "node:http";

const port = Number(process.argv[2] || 18797);
const world = {
  billing: { over: false, usage: 12.5, hard: 100 },
  billingFail: false,
  failIds: [],
  health: {},
  failRailway: false, // true: the Railway inventory (projects) query returns HTTP 503
  inventoryDelayMs: 0,
  paginate: false,
  failContinuation: false,
  paginateAt: 0, // >0: split the project listing after this many projects
  blankCursor: false, // true: return a blank continuation cursor
  repeatCursor: false, // true: repeat the continuation cursor
  truncatedEnvs: [], // env ids whose serviceInstances connection reports hasNextPage: true
  // env id -> project/env names and services
  envs: {
    e1: { project: "campaign-hub", name: "production" },
    e2: { project: "content-lab", name: "production" },
    e3: { project: "extra-project", name: "production" },
  },
  // deployments: [id, status, createdAt] triples, served oldest-first to exercise timestamp-based
  // selection (the watchdog must sort by createdAt rather than trust Railway's response order).
  services: {
    pg: { env: "e1", name: "Postgres", image: true, cron: false, latest: "SUCCESS", active: [["pg-live", "SUCCESS"]], deployments: [["pg-old", "REMOVED", "2026-10-06T12:00:00Z"]] },
    app: { env: "e1", name: "app", image: false, cron: false, latest: "SUCCESS", active: [["app-live", "SUCCESS"]], deployments: [
      ["f3", "FAILED", "2026-10-06T13:00:00Z"],
      ["f2", "FAILED", "2026-10-06T12:30:00Z"],
      ["app-old", "REMOVED", "2026-10-06T12:00:00.2Z"],
      ["app-older", "CRASHED", "2026-10-06T12:00:00Z"],
    ] },
    bk: { env: "e1", name: "Backup CRON", image: false, cron: true, latest: "SUCCESS", active: [], deployments: [["bk-old", "REMOVED", "2026-10-06T12:00:00Z"]] },
    wk: { env: "e2", name: "wk", image: false, cron: false, latest: "SUCCESS", active: [["wk-live", "SUCCESS"]], deployments: [["wk-old", "REMOVED", "2026-10-06T12:00:00Z"]] },
    race: { env: "e2", name: "race", image: false, cron: false, latest: "SUCCESS", active: [["race-live", "SUCCESS"]], deployments: [["race-old", "REMOVED", "2026-10-06T12:00:00Z"]] },
    lab: { env: "e2", name: "lab", image: false, cron: false, latest: "SUCCESS", active: [["lab-live", "SUCCESS"]], deployments: [["lab-old", "REMOVED", "2026-10-06T12:00:00Z"]] },
    // app3 listed before pg3 to exercise database-first ordering (the watchdog must use image flag, not list order)
    app3: { env: "e3", name: "app3", image: false, cron: false, latest: "SUCCESS", active: [["app3-live", "SUCCESS"]], deployments: [["app3-old", "REMOVED", "2026-10-06T12:00:00Z"]] },
    pg3: { env: "e3", name: "Postgres3", image: true, cron: false, latest: "SUCCESS", active: [["pg3-live", "SUCCESS"]], deployments: [["pg3-old", "REMOVED", "2026-10-06T12:00:00Z"]] },
  },
};
const log = { calls: [], issues: [], comments: [], authFails: 0, inventoryReads: 0, healthReads: 0, historyReads: 0, cursors: [] };
let nextIssue = 1;

const body = (req) =>
  new Promise((res) => {
    let b = "";
    req.on("data", (c) => (b += c));
    req.on("end", () => res(b));
  });
const send = (res, code, obj) => {
  res.writeHead(code, { "Content-Type": "application/json" });
  res.end(typeof obj === "string" ? obj : JSON.stringify(obj));
};

const PAGE_1_CURSOR = "mock-page-2-cursor";

function buildProjectEdges() {
  const byProject = {};
  for (const [envId, e] of Object.entries(world.envs)) {
    const allSis = Object.entries(world.services)
      .filter(([, s]) => s.env === envId)
      .map(([id, s]) => ({
        node: {
          serviceId: id,
          serviceName: s.name,
          cronSchedule: s.cron ? "0 0 * * *" : null,
          source: { image: s.image ? "ghcr.io/railwayapp-templates/postgres-ssl:17" : null },
          latestDeployment: s.latest ? { status: s.latest } : null,
          activeDeployments: s.active.map(([id, status]) => ({ id, status })),
        },
      }));
    const truncated = world.truncatedEnvs.includes(envId);
    const siEdges = truncated ? allSis.slice(0, 1) : allSis;
    (byProject[e.project] ||= []).push({
      node: {
        id: envId,
        name: e.name,
        serviceInstances: { pageInfo: { hasNextPage: truncated }, edges: siEdges },
      },
    });
  }
  return Object.entries(byProject).map(([name, envs]) => ({
    node: { name, environments: { pageInfo: { hasNextPage: false }, edges: envs } },
  }));
}

function projects(afterCursor) {
  const all = buildProjectEdges();
  const n = world.paginateAt;
  if (n <= 0 || n >= all.length) {
    // Single page — no pagination needed.
    return { projects: { pageInfo: { hasNextPage: false, endCursor: null }, edges: all } };
  }
  const isContinuation = !!afterCursor;
  if (!isContinuation) {
    // First page: serve n projects.
    const endCursor = world.blankCursor ? "" : PAGE_1_CURSOR;
    return { projects: { pageInfo: { hasNextPage: true, endCursor }, edges: all.slice(0, n) } };
  }
  // Continuation page: serve the rest, with a possible repeated cursor.
  const endCursor = world.repeatCursor ? afterCursor : null;
  return {
    projects: {
      pageInfo: { hasNextPage: world.repeatCursor, endCursor },
      edges: all.slice(n),
    },
  };
}

function graphql(q) {
  const arg = (name) => (q.match(new RegExp(`${name}: "([^"]+)"`)) || [])[1];
  if (q.includes("deploymentRedeploy")) {
    const id = arg("id");
    log.calls.push({ op: "redeploy", id, previousImage: q.includes("usePreviousImageTag: true") });
    if (world.failIds.includes(id)) return { errors: [{ message: "Deployment image no longer exists" }] };
    return { data: { deploymentRedeploy: { id: `new-${id}` } } };
  }
  if (q.includes("serviceInstanceDeployV2")) {
    log.calls.push({ op: "deploy", service: arg("serviceId"), env: arg("environmentId") });
    return { data: { serviceInstanceDeployV2: "new-build" } };
  }
  if (q.includes("deploymentRestart")) {
    log.calls.push({ op: "restart", id: arg("id") });
    return { data: { deploymentRestart: true } };
  }
  if (q.includes("deployments(")) {
    log.historyReads++;
    const s = world.services[arg("serviceId")];
    const edges = (s?.deployments || []).slice().reverse().map(([id, status, createdAt]) => ({
      node: { id, status, ...(q.includes("createdAt") ? { createdAt } : {}) },
    }));
    return { data: { deployments: { edges } } };
  }
  if (q.includes("workspace(")) {
    log.billingReads = (log.billingReads || 0) + 1;
    if (world.billingFail) return { errors: [{ message: "mock: billing read failure" }] };
    const b = world.billing;
    return { data: { workspace: { customer: { currentUsage: b.usage, usageLimit: { softLimit: b.hard, hardLimit: b.hard, isOverLimit: b.over } } } } };
  }
  if (q.includes("projects(")) {
    const match = q.match(/after: ("(?:[^"\\]|\\.)*")/);
    const cursor = match ? JSON.parse(match[1]) : null;
    log.cursors.push(cursor);
    const data = projects(cursor);
    if (world.paginate) {
      const next = 'page "two"\\cursor\n☃';
      if (cursor !== null) {
        if (cursor !== next) return { errors: [{ message: "mock: cursor mismatch" }] };
        if (world.failContinuation) return { errors: [{ message: "mock: continuation unavailable" }] };
        data.projects.edges = data.projects.edges.slice(2);
      } else {
        data.projects.edges = data.projects.edges.slice(0, 2);
        data.projects.pageInfo = { hasNextPage: true, endCursor: next };
      }
    }
    return { data };
  }
  return { errors: [{ message: "mock: unknown query" }] };
}

http
  .createServer(async (req, res) => {
    const url = new URL(req.url, `http://127.0.0.1:${port}`);
    const raw = await body(req);
    const json = raw ? JSON.parse(raw) : null;
    const p = url.pathname;

    if (p === "/__set") {
      for (const [k, v] of Object.entries(json)) {
        if (k === "services") for (const [id, s] of Object.entries(v)) Object.assign(world.services[id], s);
        else world[k] = v;
      }
      return send(res, 200, { ok: true });
    }
    if (p === "/__log") return send(res, 200, log);
    if (p.startsWith("/health/")) {
      log.healthReads++;
      const code = world.health[p.slice(8)] ?? 200;
      return send(res, code, { ok: code === 200 });
    }
    if (p === "/graphql") {
      if (req.headers.authorization !== "Bearer fake-railway-token") {
        log.authFails++;
        return send(res, 401, { errors: [{ message: "Not Authorized" }] });
      }
      if (json.query.includes("projects(")) {
        log.inventoryReads++;
        if (world.failRailway) return send(res, 503, { message: "mock: inventory unavailable" });
        if (/after:/.test(json.query) && world.failContinuation)
          return send(res, 503, { message: "mock: continuation unavailable" });
        if (world.inventoryDelayMs > 0) {
          await new Promise((resolve) => setTimeout(resolve, world.inventoryDelayMs));
        }
      }
      return send(res, 200, graphql(json.query));
    }
    // GitHub issues API
    const gh = p.match(/^\/repos\/[^/]+\/[^/]+\/issues(?:\/(\d+)(\/comments)?)?$/);
    if (gh) {
      if (req.headers.authorization !== "Bearer fake-github-token") return send(res, 401, {});
      const [, num, comments] = gh;
      if (!num && req.method === "GET") return send(res, 200, log.issues.filter((i) => i.state === "open").slice().reverse());
      if (!num && req.method === "POST") {
        const i = { number: nextIssue++, title: json.title, body: json.body, state: "open" };
        log.issues.push(i);
        return send(res, 201, i);
      }
      const issue = log.issues.find((i) => i.number === Number(num));
      if (!issue) return send(res, 404, {});
      if (comments && req.method === "POST") {
        log.comments.push({ issue: issue.number, body: json.body });
        return send(res, 201, {});
      }
      if (req.method === "PATCH") {
        Object.assign(issue, json);
        return send(res, 200, issue);
      }
    }
    send(res, 404, { message: "mock: not found" });
  })
  .listen(port, "127.0.0.1");
