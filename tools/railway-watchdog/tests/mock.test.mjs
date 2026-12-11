import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import net from "node:net";
import test from "node:test";

// Exercise both pagination fixtures after merging them; no Worker or credentials needed.
test("mock inventory preserves both pagination modes", { timeout: 10000 }, async (t) => {
  const listener = net.createServer();
  listener.listen(0, "127.0.0.1");
  await once(listener, "listening");
  const port = listener.address().port;
  await new Promise((resolve) => listener.close(resolve));
  const child = spawn(process.execPath, [new URL("./mock.mjs", import.meta.url).pathname, String(port)]);
  t.after(async () => {
    const exited = once(child, "exit");
    child.kill();
    await exited;
  });
  const base = `http://127.0.0.1:${port}`;
  const post = (path, payload) => fetch(base + path, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: "Bearer fake-railway-token" },
    body: JSON.stringify(payload),
  });
  const query = (cursor = null) => post("/graphql", {
    query: `{ projects(workspaceId: "abc-123", first: 25${cursor === null ? "" : `, after: ${JSON.stringify(cursor)}`}) { edges { node { name } } } }`,
  });
  for (let n = 0; ; n++) {
    try {
      await fetch(base + "/__log");
      break;
    } catch (error) {
      if (n === 100) throw error;
      await new Promise((resolve) => setTimeout(resolve, 20));
    }
  }

  await post("/__set", { paginate: true });
  let first = (await (await query()).json()).data.projects;
  assert.equal(first.edges.length, 2);
  const escaped = first.pageInfo.endCursor;
  assert.equal(escaped, 'page "two"\\cursor\n☃');
  let next = (await (await query(escaped)).json()).data.projects;
  assert.equal(next.edges.length, 1);
  assert.equal(next.pageInfo.hasNextPage, false);
  const log = await (await fetch(base + "/__log")).json();
  assert.deepEqual(log.cursors.slice(-2), [null, escaped]);

  await post("/__set", { paginate: false, paginateAt: 2 });
  first = (await (await query()).json()).data.projects;
  assert.equal(first.edges.length, 2);
  next = (await (await query(first.pageInfo.endCursor)).json()).data.projects;
  assert.equal(next.edges.length, 1);
  assert.equal(next.pageInfo.hasNextPage, false);

  await post("/__set", { blankCursor: true });
  first = (await (await query()).json()).data.projects;
  assert.deepEqual(first.pageInfo, { hasNextPage: true, endCursor: "" });
  await post("/__set", { blankCursor: false, repeatCursor: true });
  first = (await (await query()).json()).data.projects;
  next = (await (await query(first.pageInfo.endCursor)).json()).data.projects;
  assert.deepEqual(next.pageInfo, { hasNextPage: true, endCursor: first.pageInfo.endCursor });

  // Failure injection must apply to either fixture but never to the first page.
  for (const paginate of [false, true]) {
    await post("/__set", { paginate, repeatCursor: false, failContinuation: true });
    assert.equal((await query()).status, 200);
    assert.equal((await query(paginate ? escaped : first.pageInfo.endCursor)).status, 503);
  }
});
