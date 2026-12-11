//! railway-watchdog: brings stopped Railway services back on its own.
//! It runs on Cloudflare, outside Railway, because on 2026-10-06 Railway stopped every service
//! in the workspace at once; anything running inside Railway would have stopped too.
//! All decisions live in `core` (pure, unit-tested on the host). This file is only the
//! Cloudflare Worker glue: the Railway API, health checks, storage, and the GitHub alert issue.
//!
//! KV layout (binding WATCHDOG):
//!   state   best-effort mirror of the Durable Object's core::State
//!   paused  any non-blank value, or a failed read of this key, pauses all actions (alerts still drain)

pub mod core;

// Shared by the Worker and host tests so pagination safety is tested without a runtime.
#[cfg(any(target_arch = "wasm32", test))]
mod inventory {
    use crate::core::{self, WatchEnv};
    use serde_json::{json, Value};
    use std::collections::BTreeSet;

    pub(super) const MAX_PROJECT_PAGES: usize = 8;

    #[derive(Default)]
    pub(super) struct Pages {
        edges: Vec<Value>,
        pub cursor: Option<String>,
        seen: BTreeSet<String>,
        count: usize,
        pub truncated: bool,
    }

    impl Pages {
        // Validate the fetched connection before merging: a synthetic final page must not
        // hide malformed edges or metadata from an earlier response.
        pub fn add(&mut self, data: Value, watch: &[WatchEnv]) -> bool {
            self.count += 1;
            let valid = core::connection_valid(&data, "projects");
            let has_next = data["projects"]["pageInfo"]["hasNextPage"].as_bool();
            let cursor = data["projects"]["pageInfo"]["endCursor"]
                .as_str()
                .map(str::to_owned);
            let mut page = data;
            if valid {
                page["projects"]["pageInfo"]["hasNextPage"] = json!(false);
            }
            self.truncated |= !valid || core::collect(&page, watch).truncated;
            if let Some(edges) = page["projects"]["edges"].as_array() {
                self.edges.extend(edges.iter().cloned());
            }
            match has_next {
                Some(false) => false,
                Some(true) if !self.truncated && self.count < MAX_PROJECT_PAGES => {
                    if let Some(c) = cursor.filter(|c| !c.trim().is_empty()) {
                        if self.seen.insert(c.clone()) {
                            self.cursor = Some(c);
                            return true;
                        }
                    }
                    self.truncated = true;
                    false
                }
                _ => {
                    self.truncated = true;
                    false
                }
            }
        }

        pub fn view(&self, watch: &[WatchEnv]) -> core::View {
            core::collect(
                &json!({"projects": {
                    "pageInfo": {"hasNextPage": self.truncated}, "edges": self.edges
                }}),
                watch,
            )
        }
    }

    pub(super) fn services_query(ws: &str, after: Option<&str>) -> String {
        let after_arg = after
            .map(|c| {
                format!(
                    ", after: {}",
                    serde_json::to_string(c).expect("string encoding")
                )
            })
            .unwrap_or_default();
        format!(
            r#"{{ projects(workspaceId: "{ws}", first: 25{after_arg}) {{
                pageInfo {{ endCursor hasNextPage }}
                edges {{ node {{ name
                environments {{ pageInfo {{ hasNextPage }} edges {{ node {{ id name
                serviceInstances {{ pageInfo {{ hasNextPage }} edges {{ node {{
                    serviceId serviceName cronSchedule source {{ image }}
                    latestDeployment {{ status }} activeDeployments {{ id status }}
                }} }} }} }} }} }} }} }} }} }}"#
        )
    }
}

#[cfg(target_arch = "wasm32")]
mod worker_glue {
    use crate::core::{self, Action, BillingRead, Inputs, Lease, Msg, MsgKind, State};
    use crate::inventory::{services_query, Pages, MAX_PROJECT_PAGES};
    use futures_util::future::{select, Either};
    use serde::{Deserialize, Serialize};
    use serde_json::{json, Value};
    use std::cell::Cell;
    use std::collections::BTreeMap;
    use std::time::Duration;
    use worker::*;

    const HTTP_TIMEOUT: Duration = Duration::from_secs(10);
    const WORK_CUTOFF_MS: u64 = 40_000;
    const UA: &str = "railway-watchdog/0.1";

    fn now_s() -> i64 {
        (Date::now().as_millis() / 1000) as i64
    }

    fn var(env: &Env, name: &str) -> Option<String> {
        env.var(name)
            .ok()
            .map(|v| v.to_string())
            .filter(|s| !s.is_empty())
    }

    fn secret(env: &Env, name: &str) -> Option<String> {
        env.secret(name)
            .ok()
            .map(|v| v.to_string())
            .filter(|s| !s.is_empty())
    }

    #[event(fetch)]
    async fn fetch(_req: Request, _env: Env, _ctx: Context) -> Result<Response> {
        // No HTTP surface on purpose: watch it with `wrangler tail` and the alert issues.
        Response::error("not found", 404)
    }

    #[event(scheduled)]
    async fn scheduled(_ev: ScheduledEvent, env: Env, _ctx: ScheduleContext) {
        if let Err(e) = tick(&env).await {
            console_error!("watchdog tick failed: {e}");
        }
    }

    #[derive(Default, Deserialize, Serialize)]
    struct Saved {
        lease: Option<Lease>,
        state: State,
    }

    #[durable_object]
    pub struct WatchdogBrain {
        storage: Storage,
    }

    impl DurableObject for WatchdogBrain {
        fn new(state: worker::State, _env: Env) -> Self {
            Self {
                storage: state.storage(),
            }
        }

        async fn fetch(&self, mut req: Request) -> Result<Response> {
            let path = req.path();
            if req.method() != Method::Post
                || !matches!(path.as_str(), "/begin" | "/commit" | "/end")
            {
                return Response::error("not found", 404);
            }
            let (owner, next): (String, Option<State>) = req.json().await?;
            // Input gates serialize this read/modify/write. Keep every non-storage await outside it.
            let mut saved = self
                .storage
                .get::<Saved>("watchdog")
                .await?
                .unwrap_or_default();
            if path == "/begin" {
                if !core::lease_take(&mut saved.lease, owner, now_s()) {
                    return Response::error("lease held", 409);
                }
            } else {
                if !core::lease_held(saved.lease.as_ref(), &owner, now_s()) {
                    return Response::error("lease lost", 409);
                }
                saved.state = next.ok_or("missing state")?;
                if path == "/end" {
                    saved.lease = None;
                }
            }
            self.storage.put("watchdog", &saved).await?;
            if path == "/begin" {
                Response::from_json(&saved.state)
            } else {
                Response::empty()
            }
        }
    }

    async fn brain_request(
        stub: &Stub,
        path: &str,
        owner: &str,
        state: Option<&State>,
    ) -> Result<Response> {
        let mut init = RequestInit::new();
        init.with_method(Method::Post)
            .with_body(Some(serde_json::to_string(&(owner, state))?.into()));
        let url = format!("https://brain.internal{path}");
        stub.fetch_with_request(Request::new_with_init(&url, &init)?)
            .await
    }

    async fn tick(env: &Env) -> Result<()> {
        let cutoff = Date::now().as_millis() + WORK_CUTOFF_MS;
        let brain = env.durable_object("BRAIN")?;
        let owner = brain.unique_id()?.to_string();
        let stub = brain.id_from_name("watchdog")?.get_stub()?;
        let mut begun = brain_request(&stub, "/begin", &owner, None).await?;
        match begun.status_code() {
            200 => (),
            409 => {
                console_log!("watchdog: another tick owns the lease");
                return Ok(());
            }
            _ => return Err("watchdog lease or saved state unavailable".into()),
        }
        let old: State = begun.json().await?;
        let kv = env.kv("WATCHDOG")?;
        let paused_read = kv.get("paused").text().await;
        if paused_read.is_err() {
            console_warn!("watchdog: could not read KV key 'paused'; failing closed");
        }
        let rw = Railway::new(env);
        let paused = core::actions_paused(&paused_read);
        if paused {
            console_log!("watchdog paused (KV key 'paused' is set or unreadable): no actions");
        }
        let (st, actions) = check(env, rw.as_ref(), old.clone(), paused).await;

        if brain_request(&stub, "/commit", &owner, Some(&st))
            .await?
            .status_code()
            != 200
        {
            return Err("watchdog decision commit rejected".into());
        }
        if let Some(rw) = rw {
            for a in &actions {
                if Date::now().as_millis() >= cutoff {
                    break;
                }
                let out = act(&rw, a, cutoff).await;
                console_log!("watchdog action {a:?}: {out}");
            }
        }

        let st = deliver(env, st, cutoff).await;
        if brain_request(&stub, "/end", &owner, Some(&st))
            .await?
            .status_code()
            != 200
        {
            return Err("watchdog delivery results or lease release rejected".into());
        }
        if st != old {
            let mirrored: Result<()> = async {
                kv.put("state", serde_json::to_string(&st)?)?
                    .execute()
                    .await?;
                Ok(())
            }
            .await;
            if mirrored.is_err() {
                console_warn!("watchdog: KV state mirror write failed");
            }
        }
        Ok(())
    }

    /// Read Railway and propose a decision. Failure to read Railway or the watch settings counts toward
    /// the read-failure streak and changes nothing else. A missing token is not counted. When `paused`,
    /// only the read-only inventory is read (no health checks, billing or actions), read failures are
    /// not counted, and an open incident closes only if every watched service is up.
    async fn check(
        env: &Env,
        rw: Option<&Railway>,
        st: State,
        paused: bool,
    ) -> (State, Vec<Action>) {
        let unread = |st: State| {
            if paused {
                st
            } else {
                core::record_read_failure(now_s(), st)
            }
        };
        let Some(rw) = rw else {
            console_warn!("watchdog: RAILWAY_TOKEN is not set; watching nothing");
            return (st, vec![]);
        };
        let Some(ws) = var(env, "WORKSPACE_ID").filter(|w| core::is_id(w)) else {
            console_error!("watchdog: WORKSPACE_ID is missing or malformed");
            return (unread(st), vec![]);
        };
        let watch = match core::parse_watch(&var(env, "WATCH").unwrap_or_default()) {
            Ok(w) => w,
            Err(e) => {
                console_error!("watchdog: {e}");
                return (unread(st), vec![]);
            }
        };
        let mut pages = Pages::default();
        let mut continuation_failed = false;
        for page in 0..MAX_PROJECT_PAGES {
            let q = services_query(&ws, pages.cursor.as_deref());
            let data = match rw.query(&q).await {
                Ok(d) => d,
                Err(e) => {
                    console_warn!("watchdog: could not read Railway (page {page}): {e}");
                    if page == 0 {
                        return (unread(st), vec![]);
                    }
                    pages.truncated = true;
                    continuation_failed = true;
                    break;
                }
            };
            if !pages.add(data, &watch) {
                break;
            }
        }
        let core::View {
            services,
            missing,
            truncated,
        } = pages.view(&watch);

        if !missing.is_empty() {
            console_error!("watchdog: Railway does not list watched environment(s) {missing:?}");
        }
        if truncated {
            console_warn!("watchdog: Railway inventory is incomplete; deferring all actions");
        }

        if paused {
            return (
                core::paused_tick(now_s(), &services, !missing.is_empty() || truncated, st),
                vec![],
            );
        }

        if truncated {
            // A partial inventory cannot show what is down or that anything recovered: no health
            // checks, billing reads or actions; the incident stays as it is.
            let st = if continuation_failed { unread(st) } else { st };
            return (core::truncated_tick(now_s(), st), vec![]);
        }

        let mut health = BTreeMap::new();
        if !truncated && !services.is_empty() {
            for s in services
                .iter()
                .filter(|s| core::phase(s) == core::Phase::Up)
            {
                if let Some(url) = &s.health_url {
                    let ok = matches!(
                        http(Method::Get, url, &[("User-Agent", UA)], None).await,
                        Some((200..=299, _))
                    );
                    if !ok {
                        console_warn!("watchdog: health check failed for {} ({})", s.name, s.place);
                    }
                    health.insert(s.key.clone(), ok);
                }
            }
        }

        let billing =
            if !truncated && !services.is_empty() && core::needs_attention(&services, &health) {
                rw.billing(&ws).await
            } else {
                BillingRead::Skipped
            };
        let limits = core::parse_limits(|k| var(env, k));
        core::decide(
            &Inputs {
                now: now_s(),
                services: &services,
                health: &health,
                billing,
                truncated,
                missing_env: !missing.is_empty(),
            },
            &limits,
            st,
        )
    }

    async fn act(rw: &Railway, a: &Action, cutoff: u64) -> String {
        match a {
            Action::Restart { deployment_id, .. } => {
                let q = format!(r#"mutation {{ deploymentRestart(id: "{deployment_id}") }}"#);
                result(rw.query(&q).await)
            }
            Action::Revive {
                env_id,
                service_id,
                restore,
                ..
            } => {
                if *restore {
                    match rw.last_ran(env_id, service_id).await {
                        Some(id) => {
                            if Date::now().as_millis() >= cutoff {
                                return "deferred at tick cutoff".into();
                            }
                            let q = format!(
                                r#"mutation {{ deploymentRedeploy(id: "{id}", usePreviousImageTag: true) {{ id }} }}"#
                            );
                            match rw.query(&q).await {
                                Ok(v) => return format!("restored deployment {id}: {v}"),
                                Err(e) => console_warn!("watchdog: restoring {id} failed ({e}); building latest instead"),
                            }
                        }
                        None => console_log!(
                            "watchdog: no unambiguous earlier deployment to restore; building latest"
                        ),
                    }
                }
                if Date::now().as_millis() >= cutoff {
                    return "deferred at tick cutoff".into();
                }
                let q = format!(
                    r#"mutation {{ serviceInstanceDeployV2(serviceId: "{service_id}", environmentId: "{env_id}") }}"#
                );
                result(rw.query(&q).await)
            }
        }
    }

    fn result(r: std::result::Result<Value, String>) -> String {
        match r {
            Ok(v) => format!("ok {v}"),
            Err(e) => format!("FAILED {e}"),
        }
    }

    // ---------- Railway GraphQL ----------

    struct Railway {
        url: String,
        auth: String,
    }

    impl Railway {
        fn new(env: &Env) -> Option<Self> {
            let tok = secret(env, "RAILWAY_TOKEN")?;
            Some(Railway {
                url: var(env, "RAILWAY_API")
                    .unwrap_or_else(|| "https://backboard.railway.com/graphql/v2".into()),
                auth: format!("Bearer {tok}"),
            })
        }

        /// Returns `data`, or a short error. Never includes the token.
        async fn query(&self, q: &str) -> std::result::Result<Value, String> {
            let hdrs = [
                ("Authorization", self.auth.as_str()),
                ("Content-Type", "application/json"),
                ("User-Agent", UA),
            ];
            let body = json!({ "query": q }).to_string();
            let (code, text) = http(Method::Post, &self.url, &hdrs, Some(body))
                .await
                .ok_or("network error or timeout")?;
            let v: Value =
                serde_json::from_str(&text).map_err(|_| format!("HTTP {code}, not JSON"))?;
            if let Some(e) = v
                .get("errors")
                .and_then(Value::as_array)
                .and_then(|a| a.first())
            {
                let msg = e
                    .get("message")
                    .and_then(Value::as_str)
                    .unwrap_or("unknown error");
                return Err(format!("HTTP {code}: {msg}"));
            }
            if code != 200 {
                return Err(format!("HTTP {code}"));
            }
            Ok(v.get("data").cloned().unwrap_or(Value::Null))
        }

        async fn billing(&self, ws: &str) -> BillingRead {
            let q = format!(
                r#"{{ workspace(workspaceId: "{ws}") {{ customer {{ currentUsage usageLimit {{ hardLimit isOverLimit }} }} }} }}"#
            );
            let Ok(data) = self.query(&q).await else {
                console_warn!("watchdog: spending cap query failed; holding recovery");
                return BillingRead::Unknown;
            };
            match core::parse_billing(&data) {
                Some(billing) => BillingRead::Known(billing),
                None => {
                    console_warn!(
                        "watchdog: spending cap response was incomplete; holding recovery"
                    );
                    BillingRead::Unknown
                }
            }
        }

        async fn last_ran(&self, env_id: &str, service_id: &str) -> Option<String> {
            let limit = core::DEPLOYMENT_HISTORY_LIMIT;
            let q = format!(
                r#"{{ deployments(first: {limit}, input: {{ serviceId: "{service_id}", environmentId: "{env_id}" }}) {{ edges {{ node {{ id status createdAt }} }} }} }}"#
            );
            let d = self.query(&q).await.ok()?;
            core::last_ran(&d).map(str::to_owned)
        }
    }

    // ---------- HTTP helper with a timeout ----------

    async fn http(
        method: Method,
        url: &str,
        headers: &[(&str, &str)],
        body: Option<String>,
    ) -> Option<(u16, String)> {
        let h = Headers::new();
        for (k, v) in headers {
            h.set(k, v).ok()?;
        }
        let mut init = RequestInit::new();
        init.with_method(method).with_headers(h);
        if let Some(b) = body {
            init.with_body(Some(wasm_bindgen::JsValue::from_str(&b)));
        }
        let req = Request::new_with_init(url, &init).ok()?;
        let fut = async move {
            let mut resp = Fetch::Request(req).send().await.ok()?;
            let text = resp.text().await.unwrap_or_default();
            Some((resp.status_code(), text))
        };
        match select(Box::pin(fut), Delay::from(HTTP_TIMEOUT)).await {
            Either::Left((r, _)) => r,
            Either::Right(_) => None,
        }
    }

    // ---------- alerts: one GitHub issue per incident ----------

    #[derive(Deserialize)]
    struct Issue {
        number: u64,
        #[serde(default)]
        body: Option<String>,
        #[serde(default)]
        pull_request: Option<Value>,
    }

    struct Gh {
        base: String,
        repo: String,
        auth: String,
        cutoff: u64,
        deferred: Cell<bool>,
    }

    impl Gh {
        async fn call(
            &self,
            method: Method,
            path: &str,
            body: Option<Value>,
        ) -> Option<(u16, String)> {
            if Date::now().as_millis() >= self.cutoff {
                self.deferred.set(true);
                return None;
            }
            let url = format!("{}/repos/{}{}", self.base, self.repo, path);
            let hdrs = [
                ("Authorization", self.auth.as_str()),
                ("Accept", "application/vnd.github+json"),
                ("X-GitHub-Api-Version", "2022-11-28"),
                ("User-Agent", UA),
                ("Content-Type", "application/json"),
            ];
            http(method, &url, &hdrs, body.map(|b| b.to_string())).await
        }

        /// Open issues carrying the key line, newest first (up to 500 open issues scanned).
        async fn open_with_key(&self) -> Option<Vec<u64>> {
            let mut out = Vec::new();
            for page in 1..=5 {
                let (code, text) = self
                    .call(
                        Method::Get,
                        &format!("/issues?state=open&per_page=100&page={page}"),
                        None,
                    )
                    .await?;
                if code != 200 {
                    console_warn!("watchdog github: list HTTP {code}");
                    return None;
                }
                let issues: Vec<Issue> = serde_json::from_str(&text).ok()?;
                let n = issues.len();
                out.extend(
                    issues
                        .into_iter()
                        .filter(|i| i.pull_request.is_none())
                        .filter(|i| i.body.as_deref().map(core::body_has_key).unwrap_or(false))
                        .map(|i| i.number),
                );
                if n < 100 {
                    break;
                }
            }
            Some(out)
        }

        async fn create(&self, title: &str, text: &str) -> bool {
            let body = json!({ "title": title, "body": core::issue_body(text) });
            matches!(
                self.call(Method::Post, "/issues", Some(body)).await,
                Some((201, _))
            )
        }

        async fn comment(&self, n: u64, text: &str) -> bool {
            matches!(
                self.call(
                    Method::Post,
                    &format!("/issues/{n}/comments"),
                    Some(json!({ "body": text }))
                )
                .await,
                Some((201, _))
            )
        }

        async fn close(&self, n: u64) -> bool {
            let body = json!({ "state": "closed", "state_reason": "completed" });
            matches!(
                self.call(Method::Patch, &format!("/issues/{n}"), Some(body))
                    .await,
                Some((200, _))
            )
        }

        async fn send(&self, m: &Msg) -> bool {
            let Some(open) = self.open_with_key().await else {
                return false;
            };
            match m.kind {
                // Already open (a retry after a lost response, or an older incident): add to it.
                MsgKind::Open | MsgKind::Comment => match open.first() {
                    Some(n) => self.comment(*n, &m.text).await,
                    None => {
                        let title = if m.title.is_empty() {
                            core::open_title(now_s())
                        } else {
                            m.title.clone()
                        };
                        self.create(&title, &m.text).await
                    }
                },
                MsgKind::Close => {
                    for n in open {
                        if !(self.comment(n, &m.text).await && self.close(n).await) {
                            return false;
                        }
                    }
                    true
                }
            }
        }
    }

    /// Send queued messages in order. Without GITHUB_TOKEN they are only logged.
    async fn deliver(env: &Env, mut st: State, cutoff: u64) -> State {
        if st.outbox.is_empty() || Date::now().as_millis() >= cutoff {
            return st;
        }
        let Some(tok) = secret(env, "GITHUB_TOKEN") else {
            for m in st.outbox.drain(..) {
                console_log!(
                    "watchdog alert (GITHUB_TOKEN not set, log only) {:?}: {}",
                    m.kind,
                    m.text
                );
            }
            return st;
        };
        let gh = Gh {
            base: var(env, "GITHUB_API_BASE").unwrap_or_else(|| "https://api.github.com".into()),
            repo: var(env, "GITHUB_REPO").unwrap_or_else(|| "ecfromthedc/fleet-alerts".into()),
            auth: format!("Bearer {tok}"),
            cutoff,
            deferred: Cell::new(false),
        };
        while let Some(m) = st.outbox.first().cloned() {
            if Date::now().as_millis() >= cutoff {
                break;
            }
            console_log!("watchdog alert {:?}: {}", m.kind, m.text);
            if gh.send(&m).await {
                st.outbox.remove(0);
                continue;
            }
            if gh.deferred.get() {
                break;
            }
            // Keep order: stop here and retry this one next tick, a few times at most.
            let first = &mut st.outbox[0];
            first.tries += 1;
            console_warn!("watchdog github: send failed (try {})", first.tries);
            if first.tries >= core::MSG_MAX_TRIES {
                st.outbox.remove(0);
            }
            break;
        }
        st
    }
}

#[cfg(test)]
mod inventory_tests {
    use super::{core::*, inventory::*};
    use serde_json::{json, Value};
    use std::collections::BTreeMap;

    fn page(more: bool, cursor: Value, env: &str, image: bool) -> Value {
        json!({"projects": {"pageInfo": {"hasNextPage": more, "endCursor": cursor}, "edges": [
            {"node": {"name": "project", "environments": {
                "pageInfo": {"hasNextPage": false}, "edges": [
                    {"node": {"id": env, "name": "production", "serviceInstances": {
                        "pageInfo": {"hasNextPage": false}, "edges": [
                            {"node": {"serviceId": if image {"pg"} else {"app"},
                                "serviceName": if image {"Postgres"} else {"app"},
                                "source": {"image": if image {json!("postgres")} else {Value::Null}},
                                "activeDeployments": [], "latestDeployment": null}}
                        ]}
                    }}
                ]}
            }}
        ]}})
    }

    fn watch() -> Vec<WatchEnv> {
        parse_watch(r#"[{"env":"e1"}]"#).unwrap()
    }

    #[test]
    fn multiple_project_pages_recover_database_first_after_app_only_cutoff() {
        let watch = watch();
        let mut pages = Pages::default();
        assert!(pages.add(page(true, json!("next"), "e1", false), &watch));
        // Simulate a failed continuation, as check does, with saved recovery evidence.
        pages.truncated = true;
        let mut saved = State {
            read_fail_streak: 1,
            billing_failures: 2,
            ..State::default()
        };
        saved.tries.insert("e1/old".into(), vec![100]);
        saved.restored.insert("e1/old".into());
        saved.health_fails.insert("e1/app".into(), 2);
        saved.incident = Some(Incident {
            opened_at: 90,
            ..Incident::default()
        });
        let partial = pages.view(&watch);
        assert!(partial.truncated);
        assert_eq!(partial.services.len(), 1);
        assert_eq!(
            paused_tick(101, &partial.services, partial.truncated, saved.clone()),
            saved
        );
        let mut healthy_partial = partial.services.clone();
        healthy_partial[0].latest = Some("SUCCESS".into());
        healthy_partial[0].active = vec![("app-live".into(), "SUCCESS".into())];
        assert_eq!(
            paused_tick(101, &healthy_partial, true, saved.clone()),
            saved
        );
        let after = truncated_tick(101, record_read_failure(101, saved.clone()));
        let mut expected = saved.clone();
        expected.read_fail_streak += 1;
        expected.truncated_streak += 1;
        expected.incomplete_views += 1;
        assert_eq!(after, expected);
        // A new tick fetches both pages; app is still listed first, but only Postgres revives.
        let mut complete = Pages::default();
        assert!(complete.add(page(true, json!("next"), "e2", false), &watch));
        let mut full = page(false, Value::Null, "e1", false);
        let db_page = page(false, Value::Null, "e1", true);
        let instances = "/projects/edges/0/node/environments/edges/0/node/serviceInstances/edges";
        full.pointer_mut(instances)
            .unwrap()
            .as_array_mut()
            .unwrap()
            .push(db_page.pointer(instances).unwrap()[0].clone());
        assert!(!complete.add(full, &watch));
        let view = complete.view(&watch);
        assert!(!view.truncated);
        assert_eq!(view.services[0].name, "app");
        let (st, actions) = decide(
            &Inputs {
                now: 102,
                services: &view.services,
                health: &BTreeMap::new(),
                billing: BillingRead::Known(Billing {
                    over_limit: false,
                    usage: Some(0.0),
                    hard_limit: Some(100.0),
                }),
                truncated: false,
                missing_env: !view.missing.is_empty(),
            },
            &Limits::default(),
            after,
        );
        assert_eq!(st.read_fail_streak, 0);
        assert_eq!(st.truncated_streak, 0);
        assert!(matches!(&actions[..], [Action::Revive { name, .. }] if name == "Postgres"));
    }

    #[test]
    fn every_connection_and_identity_is_validated_before_merging() {
        let clean = page(false, Value::Null, "e1", false);
        let project = "/projects/edges/0/node";
        let envs = format!("{project}/environments");
        let env = format!("{envs}/edges/0/node");
        let services = format!("{env}/serviceInstances");
        let mut cases = Vec::new();
        for connection in ["/projects", &envs, &services] {
            for bad in [Value::Null, json!({}), json!("bad")] {
                cases.push((connection.to_string(), bad));
            }
            for bad in [
                Value::Null,
                json!({}),
                json!([{}]),
                json!([{"node": null}]),
                json!([{"node": 1}]),
            ] {
                cases.push((format!("{connection}/edges"), bad));
            }
            for bad in [Value::Null, json!({}), json!({"hasNextPage": "false"})] {
                cases.push((format!("{connection}/pageInfo"), bad));
            }
        }
        for connection in [&envs, &services] {
            cases.push((format!("{connection}/pageInfo/hasNextPage"), json!(true)));
        }
        for field in [
            format!("{project}/name"),
            format!("{env}/id"),
            format!("{env}/name"),
            format!("{services}/edges/0/node/serviceId"),
            format!("{services}/edges/0/node/serviceName"),
        ] {
            for bad in [Value::Null, json!(1), json!(""), json!("  ")] {
                cases.push((field.clone(), bad));
            }
        }
        for (path, bad) in cases {
            let mut data = clean.clone();
            *data.pointer_mut(&path).unwrap() = bad;
            assert!(collect(&data, &watch()).truncated, "collect: {path}");
            let mut pages = Pages::default();
            assert!(!pages.add(data, &watch()), "continued: {path}");
            assert!(pages.view(&watch()).truncated, "merge hid: {path}");
            let mut later = Pages::default();
            assert!(later.add(page(true, json!("next"), "e1", false), &watch()));
            let mut data = page(false, Value::Null, "e1", false);
            *data.pointer_mut(&path).unwrap() = Value::Null;
            assert!(!later.add(data, &watch()));
            let view = later.view(&watch());
            assert!(view.truncated, "later malformed page: {path}");
            assert!(!view.services.is_empty(), "lost partial evidence: {path}");
        }
        // Missing arrays/identity fields (as well as explicit nulls) fail closed.
        let mut data = clean;
        data["projects"]["edges"][0]["node"]["environments"]["edges"][0]["node"]
            .as_object_mut()
            .unwrap()
            .remove("id");
        assert!(collect(&data, &watch()).truncated);
    }

    #[test]
    fn cursor_refusal_budget_and_json_encoding() {
        for cursor in [Value::Null, json!(""), json!("  "), json!(42)] {
            let mut pages = Pages::default();
            assert!(!pages.add(page(true, cursor, "e1", false), &watch()));
            assert!(pages.view(&watch()).truncated);
        }
        let mut repeated = Pages::default();
        assert!(repeated.add(page(true, json!("same"), "e1", false), &watch()));
        assert!(!repeated.add(page(true, json!("same"), "e1", false), &watch()));
        assert!(repeated.view(&watch()).truncated);
        let mut pages = Pages::default();
        assert!(pages.add(page(true, json!("a"), "e1", false), &watch()));
        assert!(pages.add(page(true, json!("b"), "e1", false), &watch()));
        assert!(!pages.add(page(true, json!("a"), "e1", false), &watch()));
        assert!(pages.view(&watch()).truncated);
        for more in [true, false] {
            let mut pages = Pages::default();
            for n in 1..MAX_PROJECT_PAGES {
                assert!(pages.add(page(true, json!(n.to_string()), "e1", false), &watch()));
            }
            assert!(!pages.add(page(more, json!("last"), "e1", true), &watch()));
            assert_eq!(pages.view(&watch()).truncated, more);
        }
        let cursor = "quote\" slash\\ newline\n unicode ☃";
        let q = services_query("abc-123", Some(cursor));
        let literal = q
            .split("after: ")
            .nth(1)
            .unwrap()
            .split(") {")
            .next()
            .unwrap();
        assert_eq!(serde_json::from_str::<String>(literal).unwrap(), cursor);
        assert!(q.contains("first: 25"));
        assert!(!services_query("abc-123", None).contains("after:"));
    }
}
