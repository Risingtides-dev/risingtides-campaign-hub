//! Pure, platform-free logic: reading Railway's answer, deciding which services to bring
//! back, rate limits, and the plain-English alert text. No I/O here, so it all runs under
//! plain `cargo test` on the host. The Worker glue in `lib.rs` asks Railway, calls
//! `decide`, performs the actions it returns, and delivers the queued messages.

use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::cmp::Reverse;
use std::collections::{BTreeMap, BTreeSet};

pub const DEFAULT_COOLDOWN_S: i64 = 600;
pub const DEFAULT_MAX_TRIES: usize = 3;
pub const DEFAULT_WINDOW_S: i64 = 7200;
pub const DEFAULT_HEALTH_FAILS: u32 = 3;
pub const DEFAULT_MAX_ACTIONS_PER_HOUR: usize = 40;
/// Stop retrying one alert message after this many failed sends.
pub const MSG_MAX_TRIES: u8 = 3;
/// At most this many actions per run: each costs up to 3 Railway calls, and a Worker run on
/// Cloudflare's free plan may make only 50 outbound requests. The rest wait a minute.
pub const MAX_ACTIONS_PER_TICK: usize = 10;
/// Never let undelivered messages pile up without bound.
pub const MAX_OUTBOX: usize = 20;
/// Page a person once Railway (or the watch configuration) has been unreadable this many
/// ticks in a row.
pub const READ_FAILURE_ALERT_AT: u32 = 5;
/// Legacy threshold name; inventory alerts now share `TRUNCATION_ALERT_THRESHOLD`.
pub const TRUNCATED_ALERT_AT: u32 = 3;
/// Alert once after this many recovery ticks with unknown billing.
const BILLING_FAILURE_ALERT_AT: u32 = 3;
/// Alert once after this many consecutive empty, missing-environment or truncated views.
pub const TRUNCATION_ALERT_THRESHOLD: u32 = 3;
/// Every alert issue carries this exact line, so later updates find the same issue.
pub const ISSUE_KEY_LINE: &str = "key: RAILWAY-WATCHDOG";

// ---------- config ----------

/// One Railway environment to look after (from the WATCH var, a JSON list).
#[derive(Clone, Debug, PartialEq, Eq, Deserialize)]
pub struct WatchEnv {
    /// Railway environment id.
    pub env: String,
    /// Service name -> health URL. A running service whose URL keeps failing gets restarted.
    #[serde(default)]
    pub health: BTreeMap<String, String>,
    /// Service names the watchdog must never touch.
    #[serde(default)]
    pub skip: Vec<String>,
}

pub fn is_id(s: &str) -> bool {
    !s.is_empty() && s.len() <= 64 && s.chars().all(|c| c.is_ascii_hexdigit() || c == '-')
}

pub fn parse_watch(s: &str) -> Result<Vec<WatchEnv>, String> {
    let v: Vec<WatchEnv> =
        serde_json::from_str(s).map_err(|e| format!("WATCH is not valid JSON: {e}"))?;
    if v.is_empty() {
        return Err("WATCH lists no environments".into());
    }
    for w in &v {
        if !is_id(&w.env) {
            return Err(format!("WATCH has a bad environment id: {:?}", w.env));
        }
        if let Some(u) = w
            .health
            .values()
            .find(|u| !u.starts_with("https://") && !u.starts_with("http://"))
        {
            return Err(format!("WATCH has a health URL that is not http(s): {u:?}"));
        }
    }
    Ok(v)
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Limits {
    /// Wait at least this long between two actions on the same service.
    pub cooldown_s: i64,
    /// At most this many actions per service inside `window_s`; then a person is paged.
    pub max_tries: usize,
    pub window_s: i64,
    /// Restart a running service after this many failed health checks in a row.
    pub health_fails: u32,
    /// Hard ceiling on actions across everything, so a bug can never run up a bill.
    pub max_actions_per_hour: usize,
}

impl Default for Limits {
    fn default() -> Self {
        Limits {
            cooldown_s: DEFAULT_COOLDOWN_S,
            max_tries: DEFAULT_MAX_TRIES,
            window_s: DEFAULT_WINDOW_S,
            health_fails: DEFAULT_HEALTH_FAILS,
            max_actions_per_hour: DEFAULT_MAX_ACTIONS_PER_HOUR,
        }
    }
}

/// Read the optional limit vars, clamped to sane ranges; anything missing or garbled keeps the default.
pub fn parse_limits(get: impl Fn(&str) -> Option<String>) -> Limits {
    let d = Limits::default();
    let num = |k: &str, lo: i64, hi: i64, dflt: i64| -> i64 {
        get(k)
            .and_then(|v| v.trim().parse::<i64>().ok())
            .map(|n| n.clamp(lo, hi))
            .unwrap_or(dflt)
    };
    Limits {
        cooldown_s: num("COOLDOWN_S", 60, 86_400, d.cooldown_s),
        max_tries: num("MAX_TRIES", 1, 20, d.max_tries as i64) as usize,
        window_s: num("WINDOW_S", 600, 7 * 86_400, d.window_s),
        health_fails: num("HEALTH_FAILS", 1, 60, d.health_fails as i64) as u32,
        max_actions_per_hour: num(
            "MAX_ACTIONS_PER_HOUR",
            1,
            500,
            d.max_actions_per_hour as i64,
        ) as usize,
    }
}

// ---------- what Railway reports ----------

/// One service in one watched environment, as Railway reports it this tick.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Svc {
    /// "<environment id>/<service id>": stable even if a service is renamed.
    pub key: String,
    pub env_id: String,
    pub service_id: String,
    pub name: String,
    /// "<project> / <environment>", for messages.
    pub place: String,
    /// Deployed from a Docker image (databases). Code services in the same environment
    /// wait for these to be up before they are brought back.
    pub image: bool,
    pub cron: bool,
    /// Status of the newest deployment (Railway omits it once every deployment is removed).
    pub latest: Option<String>,
    /// (deployment id, status) of the deployments Railway counts as active.
    pub active: Vec<(String, String)>,
    pub health_url: Option<String>,
}

fn s(v: &Value, k: &str) -> Option<String> {
    v.get(k).and_then(Value::as_str).map(str::to_string)
}

fn edges<'a>(v: &'a Value, k: &str) -> impl Iterator<Item = &'a Value> {
    v.get(k)
        .and_then(|x| x.get("edges"))
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(|e| e.get("node"))
}

/// A connection must contain an edge array of object nodes and readable pagination metadata.
pub fn connection_valid(node: &Value, list_key: &str) -> bool {
    let c = &node[list_key];
    c["pageInfo"]["hasNextPage"].is_boolean()
        && c["edges"]
            .as_array()
            .is_some_and(|edges| edges.iter().all(|edge| edge["node"].is_object()))
}

/// Complete only when a structurally valid connection explicitly reports no next page.
pub fn page_complete(node: &Value, list_key: &str) -> bool {
    connection_valid(node, list_key)
        && node[list_key]["pageInfo"]["hasNextPage"].as_bool() == Some(false)
}

fn identity(v: &Value, key: &str) -> Option<String> {
    s(v, key).filter(|s| !s.trim().is_empty())
}

/// What one read of the Railway inventory shows.
#[derive(Debug, Clone, PartialEq)]
pub struct View {
    /// The watched services, in WATCH order.
    pub services: Vec<Svc>,
    /// Watched environment ids Railway did not list (a typo or a deleted environment).
    pub missing: Vec<String>,
    /// A page was cut short or not reported (the projects, a project's environments, or a watched
    /// environment's service instances), so `services` and `missing` may be incomplete.
    pub truncated: bool,
}

/// Turn the `projects(workspaceId)` answer into the watched services. Also returns the
/// watched environment ids Railway did not list (a typo or a deleted environment) and
/// whether a nested page was truncated.
pub fn collect(data: &Value, watch: &[WatchEnv]) -> View {
    let mut found = BTreeSet::new();
    let mut truncated = !page_complete(data, "projects");
    let mut by_env: BTreeMap<String, Vec<Svc>> = BTreeMap::new();
    for p in edges(data, "projects") {
        let project = identity(p, "name").unwrap_or_else(|| {
            truncated = true;
            String::new()
        });
        if !page_complete(p, "environments") {
            truncated = true;
        }
        for e in edges(p, "environments") {
            let (Some(env_id), Some(env_name)) = (identity(e, "id"), identity(e, "name")) else {
                truncated = true;
                continue;
            };
            let Some(w) = watch.iter().find(|w| w.env == env_id) else {
                continue;
            };
            found.insert(env_id.clone());
            if !page_complete(e, "serviceInstances") {
                truncated = true;
            }
            let place = format!("{project} / {env_name}");
            for si in edges(e, "serviceInstances") {
                let (Some(service_id), Some(name)) =
                    (identity(si, "serviceId"), identity(si, "serviceName"))
                else {
                    truncated = true;
                    continue;
                };
                if w.skip.iter().any(|n| n == &name) {
                    continue;
                }
                let active = si
                    .get("activeDeployments")
                    .and_then(Value::as_array)
                    .into_iter()
                    .flatten()
                    .filter_map(|d| Some((s(d, "id")?, s(d, "status")?)))
                    .collect();
                by_env.entry(env_id.clone()).or_default().push(Svc {
                    key: format!("{env_id}/{service_id}"),
                    env_id: env_id.clone(),
                    service_id,
                    place: place.clone(),
                    image: si
                        .get("source")
                        .and_then(|x| x.get("image"))
                        .and_then(Value::as_str)
                        .is_some(),
                    cron: si.get("cronSchedule").and_then(Value::as_str).is_some(),
                    latest: si.get("latestDeployment").and_then(|d| s(d, "status")),
                    active,
                    health_url: w.health.get(&name).cloned(),
                    name,
                });
            }
        }
    }
    // Keep the WATCH order, so messages read in the order the operator listed things.
    let mut services = Vec::new();
    for w in watch {
        services.extend(by_env.remove(&w.env).unwrap_or_default());
    }
    let missing = watch
        .iter()
        .map(|w| w.env.clone())
        .filter(|e| !found.contains(e))
        .collect();
    View {
        services,
        missing,
        truncated,
    }
}

pub const DEPLOYMENT_HISTORY_LIMIT: usize = 20;

/// Pick the newest deployment that ran, when the history supports that choice.
pub fn last_ran(data: &Value) -> Option<&str> {
    let history = data["deployments"]["edges"].as_array()?;
    let full_page = history.len() >= DEPLOYMENT_HISTORY_LIMIT;
    let mut previous = None;
    let mut candidates = Vec::new();
    for edge in history {
        let node = &edge["node"];
        let ran = matches!(
            node["status"].as_str()?,
            "REMOVED" | "CRASHED" | "SUCCESS" | "SLEEPING"
        );
        if !ran && !full_page {
            continue;
        }
        let created_at = DateTime::parse_from_rfc3339(node["createdAt"].as_str()?)
            .ok()?
            .with_timezone(&Utc);

        // A capped page may omit newer rows unless the history comes back newest first.
        if full_page && previous.is_some_and(|time| time < created_at) {
            return None;
        }
        previous = Some(created_at);
        if ran {
            candidates.push((created_at, node["id"].as_str()?));
        }
    }

    candidates.sort_unstable_by_key(|&(created_at, _)| Reverse(created_at));
    let &(created_at, id) = candidates.first()?;
    if id.trim().is_empty()
        || candidates
            .get(1)
            .is_some_and(|&(time, _)| time == created_at)
    {
        return None;
    }
    Some(id)
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Phase {
    Up,
    /// A deploy is in flight: leave it alone.
    Starting,
    Down,
}

const UP: [&str; 2] = ["SUCCESS", "SLEEPING"];
const STARTING: [&str; 7] = [
    "QUEUED",
    "WAITING",
    "INITIALIZING",
    "BUILDING",
    "DEPLOYING",
    "NEEDS_APPROVAL",
    "REMOVING",
];

pub fn phase(s: &Svc) -> Phase {
    if s.active.iter().any(|(_, st)| UP.contains(&st.as_str())) {
        return Phase::Up;
    }
    match s.latest.as_deref() {
        Some(st) if UP.contains(&st) => Phase::Up,
        Some(st) if STARTING.contains(&st) => Phase::Starting,
        // A cron job exits between runs and a failed run shows as CRASHED, which is not
        // "stopped". Only a cron with nothing deployed (or a failed build) is down.
        Some(st) if s.cron => {
            if matches!(st, "REMOVED" | "FAILED") {
                Phase::Down
            } else {
                Phase::Up
            }
        }
        _ => Phase::Down,
    }
}

fn running_deployment(s: &Svc) -> Option<String> {
    s.active
        .iter()
        .find(|(_, st)| UP.contains(&st.as_str()))
        .map(|(id, _)| id.clone())
}

// ---------- spending cap ----------

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Billing {
    pub over_limit: bool,
    pub usage: Option<f64>,
    pub hard_limit: Option<f64>,
}

/// What the watchdog learned when it checked the spending cap.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum BillingRead {
    /// No billing query was needed this tick.
    Skipped,
    /// Railway explicitly reported the cap status.
    Known(Billing),
    /// The query failed or the answer was incomplete.
    Unknown,
}

#[cfg(test)]
const CLEAR_BILLING: BillingRead = BillingRead::Known(Billing {
    over_limit: false,
    usage: Some(12.5),
    hard_limit: Some(100.0),
});

/// Read `workspace { customer { currentUsage usageLimit { hardLimit isOverLimit } } }`.
/// An absent or incomplete answer is unknown, not evidence of an uncapped workspace.
pub fn parse_billing(data: &Value) -> Option<Billing> {
    let c = data.get("workspace")?.get("customer")?;
    let lim = c.get("usageLimit")?;
    let over_limit = match lim {
        Value::Null => false,
        _ => lim.get("isOverLimit")?.as_bool()?,
    };
    Some(Billing {
        over_limit,
        usage: c.get("currentUsage").and_then(Value::as_f64),
        hard_limit: lim.get("hardLimit").and_then(Value::as_f64),
    })
}

// ---------- persisted state and tick ownership ----------

pub const LEASE_SECONDS: i64 = 90;

#[derive(Debug, Serialize, Deserialize)]
pub struct Lease {
    owner: String,
    expires_at: i64,
}

pub fn lease_take(lease: &mut Option<Lease>, owner: String, now: i64) -> bool {
    if lease.as_ref().is_some_and(|lease| now < lease.expires_at) {
        return false;
    }
    *lease = Some(Lease {
        owner,
        expires_at: now + LEASE_SECONDS,
    });
    true
}

pub fn lease_held(lease: Option<&Lease>, owner: &str, now: i64) -> bool {
    lease.is_some_and(|lease| lease.owner == owner && now < lease.expires_at)
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct State {
    /// Service key -> when the watchdog reserved each attempt, inside the rolling window.
    #[serde(default)]
    pub tries: BTreeMap<String, Vec<i64>>,
    /// Service key -> failed health checks in a row.
    #[serde(default)]
    pub health_fails: BTreeMap<String, u32>,
    /// Services whose last-running deployment was already restored inside the window; the
    /// next try builds fresh instead of restoring the same thing again.
    #[serde(default)]
    pub restored: BTreeSet<String>,
    #[serde(default)]
    pub incident: Option<Incident>,
    /// Alert messages not yet delivered, oldest first.
    #[serde(default)]
    pub outbox: Vec<Msg>,
    /// Ticks in a row that Railway's inventory (or the watch configuration) could not be read.
    #[serde(default, alias = "read_failures")]
    pub read_fail_streak: u32,
    /// Recovery ticks in a row on which Railway's spending cap could not be read.
    #[serde(default, alias = "billing_unknown_streak")]
    pub billing_failures: u32,
    /// Consecutive unpaused empty, missing-environment or truncated inventory ticks.
    #[serde(default)]
    pub incomplete_views: u32,
    /// True after we alerted about consecutive incomplete views, so we don't repeat.
    #[serde(default)]
    pub truncation_noted: bool,
    /// Ticks in a row that Railway's inventory was only partly read (a page was cut short).
    #[serde(default)]
    pub truncated_streak: u32,
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct Incident {
    pub opened_at: i64,
    /// Services that used up their tries in this incident (paged once each).
    #[serde(default)]
    pub gave_up: BTreeSet<String>,
    #[serde(default)]
    pub cap_noted: bool,
    #[serde(default)]
    pub budget_noted: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum MsgKind {
    /// Open the alert issue (or add to the one already open).
    Open,
    /// Add an update to the open alert issue.
    Comment,
    /// Say it is over and close the alert issue.
    Close,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Msg {
    pub kind: MsgKind,
    pub title: String,
    pub text: String,
    #[serde(default)]
    pub tries: u8,
}

impl State {
    fn push(&mut self, kind: MsgKind, title: String, text: String) {
        self.outbox.push(Msg {
            kind,
            title,
            text,
            tries: 0,
        });
        if self.outbox.len() > MAX_OUTBOX {
            let extra = self.outbox.len() - MAX_OUTBOX;
            self.outbox.drain(0..extra);
        }
    }

    /// Open the incident if needed (queuing an Open), else queue a Comment.
    fn report(&mut self, now: i64, text: String) {
        self.report_with_title(now, open_title(now), text);
    }

    fn report_with_title(&mut self, now: i64, title: String, text: String) {
        if self.incident.is_none() {
            self.incident = Some(Incident {
                opened_at: now,
                ..Default::default()
            });
            self.push(MsgKind::Open, title, text);
        } else {
            self.push(MsgKind::Comment, String::new(), text);
        }
    }
}

/// Should this tick skip every Railway check and action? Reading the `paused` KV key is
/// fail-closed: an error, or any value that is not blank, pauses. Only an absent key or a
/// blank (whitespace-only) value lets the normal checks run.
pub fn actions_paused<E>(read: &Result<Option<String>, E>) -> bool {
    match read {
        Ok(None) => false,
        Ok(Some(v)) => !v.trim().is_empty(),
        Err(_) => true,
    }
}

/// A paused tick that read Railway's inventory. It never acts, and keeps tries, health
/// counters, restore bookkeeping and the read-failure streak as they were. An open incident is
/// closed (through the usual Close message) only when the inventory lists at least one watched
/// service, every watched environment was found, and every service is up. Missing environments
/// are insufficient evidence.
pub fn paused_tick(now: i64, services: &[Svc], missing_env: bool, mut st: State) -> State {
    let all_up =
        !missing_env && !services.is_empty() && services.iter().all(|s| phase(s) == Phase::Up);
    if all_up {
        if let Some(inc) = st.incident.take() {
            st.push(
                MsgKind::Close,
                String::new(),
                resolved_text(inc.opened_at, now),
            );
        }
    }
    st
}

/// Railway's inventory (or the watch configuration) could not be read this tick. Keep the
/// incident, tries and health counters exactly as they were: an unreadable Railway proves
/// nothing about recovery. Page once when the streak reaches `READ_FAILURE_ALERT_AT`.
pub fn record_read_failure(now: i64, mut st: State) -> State {
    st.read_fail_streak = st.read_fail_streak.saturating_add(1);
    if st.read_fail_streak == READ_FAILURE_ALERT_AT {
        st.report(now, read_failure_text(st.read_fail_streak));
    }
    st
}

/// Count one incomplete inventory tick through the shared alert gate. Missing environments
/// still permit recovery in visible environments; empty/truncated views permit no recovery.
fn incomplete_tick(now: i64, st: &mut State) {
    st.incomplete_views = st.incomplete_views.saturating_add(1);
    if st.incomplete_views >= TRUNCATION_ALERT_THRESHOLD && !st.truncation_noted {
        st.report_with_title(
            now,
            "Railway watchdog: incomplete service inventory".into(),
            format!(
                "The watchdog has seen {} consecutive incomplete service inventories from Railway \
                 (empty, missing watched environments, or truncated). Fleet recovery cannot be \
                 confirmed. Empty or truncated views permit no recovery actions; fully listed \
                 environments can still recover when others are missing. Check the watched \
                 environment IDs and Railway's inventory listing.",
                st.incomplete_views
            ),
        );
        st.truncation_noted = true;
    }
}

/// A partial inventory proves neither an outage nor recovery. Preserve recovery state and
/// read failures, and count this tick in the shared incomplete-inventory alert streak.
pub fn truncated_tick(now: i64, mut st: State) -> State {
    st.truncated_streak = st.truncated_streak.saturating_add(1);
    incomplete_tick(now, &mut st);
    st
}

// ---------- the decision ----------

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Action {
    /// Bring a stopped service back. `restore`: redeploy the deployment that last ran, from
    /// its already-built image (exactly what was serving). Otherwise build its latest source.
    Revive {
        key: String,
        env_id: String,
        service_id: String,
        name: String,
        restore: bool,
    },
    /// Restart a running service whose health check keeps failing.
    Restart {
        key: String,
        deployment_id: String,
        name: String,
    },
}

pub struct Inputs<'a> {
    pub now: i64,
    pub services: &'a [Svc],
    /// Service key -> did its health URL answer 2xx this tick. Only services that are up
    /// and have a URL are checked.
    pub health: &'a BTreeMap<String, bool>,
    /// Skipped for a healthy tick; unknown if the spending cap cannot be verified.
    pub billing: BillingRead,
    /// A watched environment is absent. Prevents closure, not visible-service recovery.
    pub missing_env: bool,
    /// Pagination cut off: return zero actions and preserve all recovery state.
    pub truncated: bool,
}

/// Is anything wrong enough that the glue should spend an API call on the spending cap?
pub fn needs_attention(services: &[Svc], health: &BTreeMap<String, bool>) -> bool {
    services.iter().any(|s| phase(s) == Phase::Down) || health.values().any(|ok| !ok)
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Why {
    Down,
    Unhealthy(u32),
}

pub fn decide(inp: &Inputs, lim: &Limits, mut st: State) -> (State, Vec<Action>) {
    if inp.truncated {
        return (truncated_tick(inp.now, st), vec![]);
    }
    // Only a nontruncated successful read resets the read-failure streak.
    st.read_fail_streak = 0;
    if inp.services.is_empty() || inp.missing_env {
        incomplete_tick(inp.now, &mut st);
    } else {
        st.incomplete_views = 0;
        st.truncation_noted = false;
        st.truncated_streak = 0;
    }
    if inp.services.is_empty() {
        return (st, vec![]);
    }

    let now = inp.now;
    for v in st.tries.values_mut() {
        v.retain(|t| now - *t < lim.window_s);
    }
    st.tries.retain(|_, v| !v.is_empty());
    let tried = st.tries.clone();
    st.restored.retain(|k| tried.contains_key(k));

    let phases: BTreeMap<&str, Phase> = inp
        .services
        .iter()
        .map(|s| (s.key.as_str(), phase(s)))
        .collect();
    for s in inp.services {
        if phases[s.key.as_str()] != Phase::Up {
            st.health_fails.remove(&s.key);
            continue;
        }
        match inp.health.get(&s.key) {
            Some(true) => {
                st.health_fails.remove(&s.key);
            }
            Some(false) => *st.health_fails.entry(s.key.clone()).or_insert(0) += 1,
            None => {}
        }
    }
    st.health_fails
        .retain(|k, _| inp.services.iter().any(|s| &s.key == k));
    let fails = |st: &State, k: &str| st.health_fails.get(k).copied().unwrap_or(0);

    let all_ok = inp
        .services
        .iter()
        .all(|s| phases[s.key.as_str()] == Phase::Up && fails(&st, &s.key) == 0);
    if all_ok && !inp.missing_env {
        st.billing_failures = 0;
        if let Some(inc) = st.incident.take() {
            st.push(
                MsgKind::Close,
                String::new(),
                resolved_text(inc.opened_at, now),
            );
        }
        return (st, vec![]);
    }

    let sick: Vec<(&Svc, Why)> = inp
        .services
        .iter()
        .filter_map(|s| match phases[s.key.as_str()] {
            Phase::Down => Some((s, Why::Down)),
            Phase::Up if fails(&st, &s.key) >= lim.health_fails => {
                Some((s, Why::Unhealthy(fails(&st, &s.key))))
            }
            _ => None,
        })
        .collect();
    if sick.is_empty() {
        // Only deploys in flight or a short health blip: wait.
        st.billing_failures = 0;
        return (st, vec![]);
    }

    let BillingRead::Known(billing) = inp.billing else {
        st.billing_failures = st.billing_failures.saturating_add(1);
        if st.billing_failures == BILLING_FAILURE_ALERT_AT {
            st.report(
                now,
                format!(
                    "The watchdog could not verify the Railway spending cap for \
                     {BILLING_FAILURE_ALERT_AT} consecutive recovery checks. Automatic recovery \
                     is paused until Railway confirms the workspace can spend. The watchdog is not \
                     restarting services while billing is unknown. Check the Railway \
                     token's access to workspace billing and the Railway API status."
                ),
            );
        }
        return (st, vec![]);
    };
    st.billing_failures = 0;

    // Never fight a spending cap: redeploying would only be stopped again or run up the bill.
    if billing.over_limit {
        let noted = st.incident.as_ref().map(|i| i.cap_noted).unwrap_or(false);
        if !noted {
            st.report(now, cap_text(billing, sick.len()));
            if let Some(i) = st.incident.as_mut() {
                i.cap_noted = true;
            }
        }
        return (st, vec![]);
    }

    let gave_up: BTreeSet<String> = st
        .incident
        .as_ref()
        .map(|i| i.gave_up.clone())
        .unwrap_or_default();
    let used_this_hour: usize = st
        .tries
        .values()
        .flatten()
        .filter(|t| now - **t < 3600)
        .count();
    let mut budget = lim.max_actions_per_hour.saturating_sub(used_this_hour);
    let mut notes = Vec::new();
    let mut newly_gave_up = Vec::new();
    let mut budget_hit = false;
    let mut actions = Vec::new();

    for (s, why) in sick {
        // Code services come back only after the databases in their environment are up
        // (unless a database has been given up on, so one broken image cannot block the rest).
        let db_pending = inp.services.iter().any(|d| {
            d.image
                && d.env_id == s.env_id
                && d.key != s.key
                && phases[d.key.as_str()] != Phase::Up
                && !gave_up.contains(&d.key)
        });
        if !s.image && db_pending {
            continue;
        }
        let tries = st.tries.get(&s.key).map(Vec::len).unwrap_or(0);
        if tries >= lim.max_tries {
            if !gave_up.contains(&s.key) {
                newly_gave_up.push(s.key.clone());
                notes.push(gave_up_text(s, lim));
            }
            continue;
        }
        if let Some(last) = st.tries.get(&s.key).and_then(|v| v.last()) {
            if now - last < lim.cooldown_s {
                continue;
            }
        }
        if actions.len() >= MAX_ACTIONS_PER_TICK {
            break;
        }
        if budget == 0 {
            budget_hit = true;
            break;
        }
        budget -= 1;
        let action = match (why, running_deployment(s)) {
            (Why::Unhealthy(_), Some(deployment_id)) => {
                st.health_fails.remove(&s.key);
                Action::Restart {
                    key: s.key.clone(),
                    deployment_id,
                    name: s.name.clone(),
                }
            }
            _ => Action::Revive {
                key: s.key.clone(),
                env_id: s.env_id.clone(),
                service_id: s.service_id.clone(),
                name: s.name.clone(),
                restore: !st.restored.contains(&s.key),
            },
        };
        let restore = matches!(action, Action::Revive { restore: true, .. });
        if restore {
            st.restored.insert(s.key.clone());
        }
        st.tries.entry(s.key.clone()).or_default().push(now);
        notes.push(action_text(s, why, restore, tries + 1, lim));
        actions.push(action);
    }

    let budget_noted = st
        .incident
        .as_ref()
        .map(|i| i.budget_noted)
        .unwrap_or(false);
    if budget_hit && !budget_noted {
        notes.push(format!(
            "The watchdog has hit its safety limit of {} restarts in an hour, so it is pausing. \
             It will carry on as older restarts age out. If this keeps happening, something bigger is wrong.",
            lim.max_actions_per_hour
        ));
    }
    if !notes.is_empty() {
        st.report(now, notes.join("\n\n"));
    }
    if let Some(i) = st.incident.as_mut() {
        i.budget_noted |= budget_hit;
        i.gave_up.extend(newly_gave_up);
    }
    (st, actions)
}

// ---------- plain-English text ----------

pub fn open_title(now: i64) -> String {
    format!(
        "Railway services stopped - watchdog is bringing them back ({})",
        fmt_et(now)
    )
}

pub fn issue_body(text: &str) -> String {
    format!("{ISSUE_KEY_LINE}\n\n{text}")
}

/// True if any line of `body` is exactly the key line.
pub fn body_has_key(body: &str) -> bool {
    body.lines()
        .any(|l| l.trim_end_matches('\r') == ISSUE_KEY_LINE)
}

fn action_text(s: &Svc, why: Why, restore: bool, attempt: usize, lim: &Limits) -> String {
    let what = match why {
        Why::Down => {
            if restore {
                "was not running. Reserved an attempt to restore its last running version."
                    .to_string()
            } else {
                "was still not running. Reserved an attempt to build its latest code.".to_string()
            }
        }
        Why::Unhealthy(n) => {
            format!("was running, but its health check failed {n} times in a row. Reserved a restart attempt.")
        }
    };
    format!(
        "**{}** ({}) {what} (Try {attempt} of {} in {} hours.)",
        s.name,
        s.place,
        lim.max_tries,
        lim.window_s / 3600
    )
}

fn gave_up_text(s: &Svc, lim: &Limits) -> String {
    format!(
        "**{}** ({}) is still down after {} tries. The watchdog is stopping for now so it does not \
         loop. A person needs to look at it in the Railway dashboard. The watchdog will try again \
         in about {} hours.",
        s.name,
        s.place,
        lim.max_tries,
        lim.window_s / 3600
    )
}

fn read_failure_text(n: u32) -> String {
    format!(
        "The watchdog could not read Railway (or its own watch settings) {n} times in a row, so it \
         cannot tell whether anything is down and is **not** restarting anything. Check the \
         Railway token and API status, then the Worker log (`wrangler tail railway-watchdog`). \
         Checks resume on their own once Railway can be read."
    )
}

fn money(v: Option<f64>) -> String {
    v.map(|x| format!("${x:.2}"))
        .unwrap_or_else(|| "unknown".into())
}

fn cap_text(b: Billing, down: usize) -> String {
    format!(
        "Railway says this workspace is **over its spending cap** (used {} of a {} hard limit). \
         When that happens Railway shuts services down, and restarting them would only be stopped \
         again. {down} service(s) are down. The watchdog is **not** restarting anything. A Railway \
         workspace admin needs to raise the limit (Workspace settings, Usage). Once Railway says \
         the workspace is under its cap again, the watchdog brings everything back on its own.",
        money(b.usage),
        money(b.hard_limit)
    )
}

fn resolved_text(opened_at: i64, now: i64) -> String {
    let mins = ((now - opened_at).max(0) + 59) / 60;
    format!(
        "Everything is running again. The trouble started {} and was fixed by {} (about {mins} minutes).",
        fmt_et(opened_at),
        fmt_et(now)
    )
}

// ---------- US Eastern time without a tz database ----------

/// Days since 1970-01-01 -> (year, month 1-12, day 1-31). Howard Hinnant's algorithm.
pub fn civil_from_days(z: i64) -> (i64, u32, u32) {
    let z = z + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    (if m <= 2 { y + 1 } else { y }, m, d)
}

pub fn days_from_civil(y: i64, m: u32, d: u32) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = y.div_euclid(400);
    let yoe = y.rem_euclid(400);
    let m = m as i64;
    let doy = (153 * (if m > 2 { m - 3 } else { m + 9 }) + 2) / 5 + d as i64 - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146_097 + doe - 719_468
}

/// 0 = Sunday.
fn weekday(days: i64) -> u32 {
    (days + 4).rem_euclid(7) as u32
}

/// Day-of-month of the n-th Sunday (n >= 1) of y/m.
fn nth_sunday(y: i64, m: u32, n: u32) -> u32 {
    let first = days_from_civil(y, m, 1);
    let wd = weekday(first);
    1 + (7 - wd) % 7 + 7 * (n - 1)
}

/// US Eastern DST (since 2007): 2nd Sunday of March 07:00 UTC .. 1st Sunday of Nov 06:00 UTC.
pub fn is_edt(epoch: i64) -> bool {
    let (y, _, _) = civil_from_days(epoch.div_euclid(86_400));
    let start = days_from_civil(y, 3, nth_sunday(y, 3, 2)) * 86_400 + 7 * 3600;
    let end = days_from_civil(y, 11, nth_sunday(y, 11, 1)) * 86_400 + 6 * 3600;
    epoch >= start && epoch < end
}

/// e.g. "Tue Oct 6, 7:43 AM EDT".
pub fn fmt_et(epoch: i64) -> String {
    let edt = is_edt(epoch);
    let local = epoch + if edt { -4 * 3600 } else { -5 * 3600 };
    let days = local.div_euclid(86_400);
    let secs = local.rem_euclid(86_400);
    let (_, m, d) = civil_from_days(days);
    const WD: [&str; 7] = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
    const MO: [&str; 12] = [
        "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
    ];
    let (h24, min) = (secs / 3600, (secs % 3600) / 60);
    let (h12, ampm) = match h24 {
        0 => (12, "AM"),
        1..=11 => (h24, "AM"),
        12 => (12, "PM"),
        _ => (h24 - 12, "PM"),
    };
    format!(
        "{} {} {}, {}:{:02} {} {}",
        WD[weekday(days) as usize],
        MO[(m - 1) as usize],
        d,
        h12,
        min,
        ampm,
        if edt { "EDT" } else { "EST" }
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    const T0: i64 = 1_791_287_000; // Tue Oct 6 2026, ~7:43 AM EDT

    fn svc(name: &str, image: bool, latest: Option<&str>, active: &[(&str, &str)]) -> Svc {
        Svc {
            key: format!("env1/{name}"),
            env_id: "env1".into(),
            service_id: format!("id-{name}"),
            name: name.into(),
            place: "campaign-hub / production".into(),
            image,
            cron: false,
            latest: latest.map(str::to_string),
            active: active
                .iter()
                .map(|(a, b)| (a.to_string(), b.to_string()))
                .collect(),
            health_url: None,
        }
    }
    fn up(name: &str, image: bool) -> Svc {
        svc(name, image, Some("SUCCESS"), &[("dep-1", "SUCCESS")])
    }
    fn down(name: &str, image: bool) -> Svc {
        svc(name, image, None, &[])
    }
    fn run_t(
        now: i64,
        svcs: &[Svc],
        health: &[(&str, bool)],
        billing: BillingRead,
        truncated: bool,
        st: State,
    ) -> (State, Vec<Action>) {
        let h: BTreeMap<String, bool> = health
            .iter()
            .map(|(k, v)| (format!("env1/{k}"), *v))
            .collect();
        decide(
            &Inputs {
                now,
                services: svcs,
                health: &h,
                billing,
                truncated,
                missing_env: false,
            },
            &Limits::default(),
            st,
        )
    }
    fn run(
        now: i64,
        svcs: &[Svc],
        health: &[(&str, bool)],
        billing: BillingRead,
        st: State,
    ) -> (State, Vec<Action>) {
        run_t(now, svcs, health, billing, false, st)
    }
    fn names(a: &[Action]) -> Vec<String> {
        a.iter()
            .map(|a| match a {
                Action::Revive { name, restore, .. } => format!(
                    "revive:{name}:{}",
                    if *restore { "restore" } else { "fresh" }
                ),
                Action::Restart { name, .. } => format!("restart:{name}"),
            })
            .collect()
    }

    #[test]
    fn overlapping_ticks_share_the_saved_attempt_even_after_expiry() {
        let mut lease = None;
        assert!(lease_take(&mut lease, "first".into(), T0));
        assert!(!lease_take(&mut lease, "second".into(), T0 + 1));
        let services = [down("app", false)];
        let (saved, actions) = run(T0, &services, &[], CLEAR_BILLING, State::default());
        assert!(lease_held(lease.as_ref(), "first", T0));
        assert_eq!(names(&actions), ["revive:app:restore"]);
        let saved = serde_json::to_string(&saved).unwrap();

        // The first tick saved the decision but never released its lease.
        let later = T0 + LEASE_SECONDS;
        assert!(lease_take(&mut lease, "second".into(), later));
        let state = serde_json::from_str(&saved).unwrap();
        let (next, actions) = run(later, &services, &[], CLEAR_BILLING, state);
        assert!(actions.is_empty());
        assert_eq!(next.tries["env1/app"], [T0]);
    }

    #[test]
    fn expired_or_replaced_owner_cannot_commit_or_end() {
        let mut lease = None;
        assert!(lease_take(&mut lease, "first".into(), T0));
        let expiry = T0 + LEASE_SECONDS;
        assert!(lease_held(lease.as_ref(), "first", expiry - 1));
        assert!(!lease_held(lease.as_ref(), "first", expiry));
        assert!(lease_take(&mut lease, "second".into(), expiry));
        assert!(!lease_held(lease.as_ref(), "first", expiry));
        assert!(lease_held(lease.as_ref(), "second", expiry));
    }

    #[test]
    fn all_running_is_quiet_and_writes_nothing() {
        let (st, a) = run(
            T0,
            &[up("Postgres", true), up("app", false)],
            &[("app", true)],
            BillingRead::Skipped,
            State::default(),
        );
        assert!(a.is_empty());
        assert_eq!(st, State::default());
    }

    #[test]
    fn phases() {
        assert_eq!(phase(&up("x", false)), Phase::Up);
        assert_eq!(phase(&down("x", false)), Phase::Down);
        // A newer deploy failed but the older one still serves: up, leave it alone.
        assert_eq!(
            phase(&svc("x", false, Some("FAILED"), &[("d", "SUCCESS")])),
            Phase::Up
        );
        // A newer deploy failed and nothing serves: down.
        assert_eq!(phase(&svc("x", false, Some("FAILED"), &[])), Phase::Down);
        assert_eq!(
            phase(&svc("x", false, Some("CRASHED"), &[("d", "CRASHED")])),
            Phase::Down
        );
        assert_eq!(
            phase(&svc("x", false, Some("BUILDING"), &[("d", "BUILDING")])),
            Phase::Starting
        );
        assert_eq!(
            phase(&svc("x", false, Some("REMOVING"), &[])),
            Phase::Starting
        );
        let mut cron = svc("backup", false, Some("CRASHED"), &[]);
        cron.cron = true;
        assert_eq!(
            phase(&cron),
            Phase::Up,
            "a failed cron run is not a stopped service"
        );
        cron.latest = None;
        assert_eq!(phase(&cron), Phase::Down);
        cron.latest = Some("REMOVED".into());
        assert_eq!(phase(&cron), Phase::Down);
    }

    #[test]
    fn workspace_stop_brings_databases_back_first_then_code() {
        // This morning's outage: every deployment removed.
        let s0 = [
            down("Postgres", true),
            down("app", false),
            down("Backup CRON", false),
        ];
        let (st, a) = run(T0, &s0, &[], CLEAR_BILLING, State::default());
        assert_eq!(
            names(&a),
            ["revive:Postgres:restore"],
            "code waits for the database"
        );
        assert_eq!(st.outbox.len(), 1);
        assert_eq!(st.outbox[0].kind, MsgKind::Open);
        assert!(st.outbox[0]
            .text
            .contains("**Postgres** (campaign-hub / production) was not running"));

        // Next minute: database still starting -> nothing.
        let s1 = [
            svc("Postgres", true, Some("DEPLOYING"), &[("p", "DEPLOYING")]),
            down("app", false),
            down("Backup CRON", false),
        ];
        let (st, a) = run(T0 + 60, &s1, &[], CLEAR_BILLING, st);
        assert!(a.is_empty());

        // Database up -> both code services come back in one tick, one comment.
        let s2 = [
            up("Postgres", true),
            down("app", false),
            down("Backup CRON", false),
        ];
        let (st, a) = run(T0 + 120, &s2, &[], CLEAR_BILLING, st);
        assert_eq!(
            names(&a),
            ["revive:app:restore", "revive:Backup CRON:restore"]
        );
        assert_eq!(st.outbox.len(), 2);
        assert_eq!(st.outbox[1].kind, MsgKind::Comment);

        // All up -> incident closes with the duration.
        let s3 = [
            up("Postgres", true),
            up("app", false),
            up("Backup CRON", false),
        ];
        let (st, a) = run(T0 + 300, &s3, &[], BillingRead::Skipped, st);
        assert!(a.is_empty());
        assert!(st.incident.is_none());
        let last = st.outbox.last().unwrap();
        assert_eq!(last.kind, MsgKind::Close);
        assert!(last.text.contains("about 5 minutes"), "{}", last.text);
    }

    #[test]
    fn retries_are_spaced_then_fresh_build_then_pages_a_person() {
        let lim = Limits::default();
        let s = [down("app", false)];
        let (st, a) = run(T0, &s, &[], CLEAR_BILLING, State::default());
        assert_eq!(names(&a), ["revive:app:restore"]);
        // Inside the cooldown: nothing.
        let (st, a) = run(T0 + lim.cooldown_s - 1, &s, &[], CLEAR_BILLING, st);
        assert!(a.is_empty());
        // Second try is a fresh build of the latest code.
        let (st, a) = run(T0 + lim.cooldown_s, &s, &[], CLEAR_BILLING, st);
        assert_eq!(names(&a), ["revive:app:fresh"]);
        let (st, a) = run(T0 + 2 * lim.cooldown_s, &s, &[], CLEAR_BILLING, st);
        assert_eq!(names(&a), ["revive:app:fresh"]);
        // Out of tries: no action, one page.
        let (st, a) = run(T0 + 3 * lim.cooldown_s, &s, &[], CLEAR_BILLING, st);
        assert!(a.is_empty());
        assert!(st
            .outbox
            .last()
            .unwrap()
            .text
            .contains("A person needs to look"));
        let n = st.outbox.len();
        let (st, a) = run(T0 + 4 * lim.cooldown_s, &s, &[], CLEAR_BILLING, st);
        assert!(a.is_empty());
        assert_eq!(st.outbox.len(), n, "paged once, not every minute");
        // The window rolls: as the oldest try ages out, one more try is allowed.
        let (st, a) = run(T0 + lim.window_s, &s, &[], CLEAR_BILLING, st);
        assert_eq!(names(&a), ["revive:app:fresh"]);
        // Once every try has aged out, it starts over with a restore.
        let (_, a) = run(
            T0 + 2 * lim.cooldown_s + 2 * lim.window_s,
            &s,
            &[],
            CLEAR_BILLING,
            st,
        );
        assert_eq!(names(&a), ["revive:app:restore"]);
    }

    #[test]
    fn spending_cap_means_no_restarts_and_one_page_with_numbers() {
        let b = Billing {
            over_limit: true,
            usage: Some(100.42),
            hard_limit: Some(100.0),
        };
        let s = [down("Postgres", true), down("app", false)];
        let (st, _) = run(T0 - 60, &s, &[], BillingRead::Unknown, State::default());
        assert_eq!(st.billing_failures, 1);
        let (st, a) = run(T0, &s, &[], BillingRead::Known(b), st);
        assert!(a.is_empty());
        assert_eq!(st.billing_failures, 0);
        assert_eq!(st.outbox.len(), 1);
        assert!(
            st.outbox[0]
                .text
                .contains("used $100.42 of a $100.00 hard limit"),
            "{}",
            st.outbox[0].text
        );
        assert!(st.tries.is_empty(), "no tries spent while capped");
        let (st, a) = run(T0 + 60, &s, &[], BillingRead::Known(b), st);
        assert!(a.is_empty());
        assert_eq!(st.outbox.len(), 1, "cap is paged once");
        // Cap raised: it brings things back without waiting.
        let ok = Billing {
            over_limit: false,
            ..b
        };
        let (_, a) = run(T0 + 120, &s, &[], BillingRead::Known(ok), st);
        assert_eq!(names(&a), ["revive:Postgres:restore"]);
    }

    #[test]
    fn unknown_billing_blocks_revive_and_restart_and_alerts_once_per_streak() {
        let services = [down("app", false), up("lab", false)];
        let health = [("lab", false)];
        let mut st = State::default();
        st.health_fails
            .insert("env1/lab".into(), DEFAULT_HEALTH_FAILS - 1);
        for tick in 1..=5 {
            let (next, actions) = run(
                T0 + i64::from(tick),
                &services,
                &health,
                BillingRead::Unknown,
                st,
            );
            st = next;
            assert!(actions.is_empty());
            assert!(st.tries.is_empty());
            assert!(st.restored.is_empty());
            assert_eq!(st.billing_failures, tick);
            assert_eq!(st.outbox.len(), usize::from(tick >= 3));
        }
        assert_eq!(st.outbox[0].kind, MsgKind::Open);
        assert!(st.outbox[0]
            .text
            .contains("could not verify the Railway spending cap"));
        assert!(st.outbox[0].text.contains("not restarting"));

        let no_limit = parse_billing(&json!({"workspace": {"customer": {"usageLimit": null}}}));
        let (mut st, actions) = run(
            T0 + 60,
            &services,
            &health,
            BillingRead::Known(no_limit.unwrap()),
            st,
        );
        assert_eq!(names(&actions), ["revive:app:restore", "restart:lab"]);
        assert_eq!(st.tries["env1/app"], [T0 + 60]);
        assert_eq!(st.tries["env1/lab"], [T0 + 60]);
        assert_eq!(st.billing_failures, 0);

        let notes = st.outbox.len();
        for tick in 1..=4 {
            st = run(
                T0 + 60 + i64::from(tick),
                &services,
                &health,
                BillingRead::Unknown,
                st,
            )
            .0;
            assert_eq!(st.outbox.len(), notes + usize::from(tick >= 3));
        }
        assert_eq!(st.outbox.last().unwrap().kind, MsgKind::Comment);
    }

    #[test]
    fn skipped_billing_cannot_authorize_recovery() {
        let (st, actions) = run(
            T0,
            &[down("app", false)],
            &[],
            BillingRead::Skipped,
            State::default(),
        );
        assert!(actions.is_empty());
        assert!(st.tries.is_empty());
        assert_eq!(st.billing_failures, 1);
    }

    #[test]
    fn billing_streak_resets_after_healthy_tick_and_alerts_again() {
        let services = [down("app", false)];
        let mut st = State::default();
        for i in 0..2 {
            st = run(T0 + i, &services, &[], BillingRead::Unknown, st).0;
        }
        let (mut st, actions) = run(T0 + 60, &[up("app", false)], &[], BillingRead::Skipped, st);
        assert!(actions.is_empty());
        assert_eq!(st.billing_failures, 0);
        for i in 1..=3 {
            st = run(T0 + 60 + i, &services, &[], BillingRead::Unknown, st).0;
            assert_eq!(st.outbox.len(), usize::from(i == 3));
        }
        assert_eq!(st.billing_failures, 3);
    }

    #[test]
    fn ticks_without_recovery_need_reset_billing_streak_quietly() {
        let (st, _) = run(
            T0,
            &[down("app", false)],
            &[],
            BillingRead::Unknown,
            State::default(),
        );
        let up_services = [up("app", false)];
        let (st, actions) = run(
            T0 + 60,
            &up_services,
            &[("app", false)],
            BillingRead::Unknown,
            st,
        );
        assert!(actions.is_empty());
        assert_eq!(st.billing_failures, 0);
        assert!(st.outbox.is_empty());

        let (st, _) = run(
            T0 + 120,
            &[down("app", false)],
            &[],
            BillingRead::Unknown,
            st,
        );
        let (st, actions) = run(
            T0 + 180,
            &up_services,
            &[("app", true)],
            BillingRead::Skipped,
            st,
        );
        assert!(actions.is_empty());
        assert_eq!(st, State::default());
    }

    #[test]
    fn failing_health_check_restarts_after_a_streak() {
        let s = [up("Postgres", true), up("app", false)];
        let mut st = State::default();
        for i in 0..(DEFAULT_HEALTH_FAILS as i64 - 1) {
            let (n, a) = run(T0 + 60 * i, &s, &[("app", false)], CLEAR_BILLING, st);
            assert!(a.is_empty(), "no restart on a short blip");
            st = n;
        }
        assert!(st.outbox.is_empty(), "a short blip pages nobody");
        let (st, a) = run(T0 + 600, &s, &[("app", false)], CLEAR_BILLING, st);
        assert_eq!(names(&a), ["restart:app"]);
        assert!(st.outbox[0]
            .text
            .contains("health check failed 3 times in a row"));
        // Recovers: incident closes.
        let (st, _) = run(T0 + 660, &s, &[("app", true)], BillingRead::Skipped, st);
        assert!(st.incident.is_none());
        assert_eq!(st.outbox.last().unwrap().kind, MsgKind::Close);
    }

    #[test]
    fn a_stop_after_a_health_restart_still_restores_first() {
        let lim = Limits::default();
        let mut st = State::default();
        let s = [up("app", false)];
        for i in 0..DEFAULT_HEALTH_FAILS as i64 {
            st = run(T0 + 60 * i, &s, &[("app", false)], CLEAR_BILLING, st).0;
        }
        assert_eq!(
            st.tries.get("env1/app").map(Vec::len),
            Some(1),
            "the restart counted as a try"
        );
        let (_, a) = run(
            T0 + lim.cooldown_s + 200,
            &[down("app", false)],
            &[],
            CLEAR_BILLING,
            st,
        );
        assert_eq!(names(&a), ["revive:app:restore"]);
    }

    #[test]
    fn a_blip_that_recovers_resets_the_streak() {
        let s = [up("app", false)];
        let (st, _) = run(
            T0,
            &s,
            &[("app", false)],
            BillingRead::Unknown,
            State::default(),
        );
        let (st, _) = run(T0 + 60, &s, &[("app", false)], BillingRead::Unknown, st);
        let (st, _) = run(T0 + 120, &s, &[("app", true)], BillingRead::Skipped, st);
        assert_eq!(st, State::default());
    }

    #[test]
    fn a_broken_database_given_up_on_does_not_block_code_services_forever() {
        let lim = Limits::default();
        let s = [down("Postgres", true), down("app", false)];
        let mut st = State::default();
        let mut t = T0;
        for _ in 0..lim.max_tries {
            let (n, a) = run(t, &s, &[], CLEAR_BILLING, st);
            assert_eq!(a.len(), 1);
            st = n;
            t += lim.cooldown_s;
        }
        let (st, a) = run(t, &s, &[], CLEAR_BILLING, st);
        assert!(a.is_empty(), "this tick records the give-up");
        let (_, a) = run(t + 60, &s, &[], CLEAR_BILLING, st);
        assert_eq!(names(&a), ["revive:app:restore"]);
    }

    #[test]
    fn hourly_safety_limit_caps_total_actions() {
        let lim = Limits {
            max_actions_per_hour: 2,
            ..Limits::default()
        };
        let s = [down("a", true), down("b", true), down("c", true)];
        let h = BTreeMap::new();
        let (st, a) = decide(
            &Inputs {
                now: T0,
                services: &s,
                health: &h,
                billing: CLEAR_BILLING,
                truncated: false,
                missing_env: false,
            },
            &lim,
            State::default(),
        );
        assert_eq!(a.len(), 2);
        assert!(st
            .outbox
            .iter()
            .any(|m| m.text.contains("safety limit of 2 restarts")));
        let n = st.outbox.len();
        let (st, a) = decide(
            &Inputs {
                now: T0 + 60,
                services: &s,
                health: &h,
                billing: CLEAR_BILLING,
                truncated: false,
                missing_env: false,
            },
            &lim,
            st,
        );
        assert!(a.is_empty());
        assert_eq!(st.outbox.len(), n, "the limit is paged once");
    }

    #[test]
    fn one_run_never_does_more_than_ten_actions() {
        let many: Vec<Svc> = (0..15).map(|i| down(&format!("db{i}"), true)).collect();
        let (st, a) = run(T0, &many, &[], CLEAR_BILLING, State::default());
        assert_eq!(a.len(), MAX_ACTIONS_PER_TICK);
        let (_, a) = run(T0 + 60, &many, &[], CLEAR_BILLING, st);
        assert_eq!(a.len(), 5, "the rest go a minute later");
    }

    #[test]
    fn outbox_is_bounded() {
        let mut st = State::default();
        for i in 0..(MAX_OUTBOX + 5) {
            st.push(MsgKind::Comment, String::new(), format!("m{i}"));
        }
        assert_eq!(st.outbox.len(), MAX_OUTBOX);
        assert_eq!(st.outbox[0].text, "m5");
    }

    #[test]
    fn collect_reads_railway_and_keeps_watch_order() {
        let data = json!({"projects": {"pageInfo": {"hasNextPage": false}, "edges": [
            {"node": {"name": "content-lab", "environments": {"pageInfo": {"hasNextPage": false}, "edges": [
                {"node": {"id": "e2", "name": "production", "serviceInstances": {"pageInfo": {"hasNextPage": false}, "edges": [
                    {"node": {"serviceId": "s3", "serviceName": "lab", "cronSchedule": null, "source": {"image": null},
                              "latestDeployment": {"status": "SUCCESS"}, "activeDeployments": [{"id": "d3", "status": "SUCCESS"}]}}
                ]}}}
            ]}}},
            {"node": {"name": "campaign-hub", "environments": {"pageInfo": {"hasNextPage": false}, "edges": [
                {"node": {"id": "e1", "name": "production", "serviceInstances": {"pageInfo": {"hasNextPage": false}, "edges": [
                    {"node": {"serviceId": "s1", "serviceName": "Postgres", "cronSchedule": null,
                              "source": {"image": "ghcr.io/railwayapp-templates/postgres-ssl:17"},
                              "latestDeployment": null, "activeDeployments": []}},
                    {"node": {"serviceId": "s2", "serviceName": "Backup CRON", "cronSchedule": "0 0 * * *", "source": {"image": null},
                              "latestDeployment": {"status": "SUCCESS"}, "activeDeployments": []}},
                    {"node": {"serviceId": "s9", "serviceName": "scratch", "cronSchedule": null, "source": {"image": null},
                              "latestDeployment": null, "activeDeployments": []}}
                ]}}},
                {"node": {"id": "e9", "name": "testing", "serviceInstances": {"pageInfo": {"hasNextPage": false}, "edges": []}}}
            ]}}}
        ]}});
        let watch = parse_watch(
            r#"[{"env":"e1","health":{"Postgres":"https://x/health"},"skip":["scratch"]},{"env":"e2"},{"env":"e404"}]"#,
        )
        .unwrap();
        let view = collect(&data, &watch);
        assert!(!view.truncated);
        let got: Vec<(&str, bool, bool, Phase)> = view
            .services
            .iter()
            .map(|s| (s.name.as_str(), s.image, s.cron, phase(s)))
            .collect();
        assert_eq!(
            got,
            [
                ("Postgres", true, false, Phase::Down),
                ("Backup CRON", false, true, Phase::Up),
                ("lab", false, false, Phase::Up)
            ]
        );
        assert_eq!(view.services[0].key, "e1/s1");
        assert_eq!(view.services[0].place, "campaign-hub / production");
        assert_eq!(
            view.services[0].health_url.as_deref(),
            Some("https://x/health")
        );
        assert_eq!(view.missing, ["e404"]);
        assert!(!view.truncated, "no pageInfo in fixture → not truncated");
    }

    fn inventory_decision(now: i64, services: &[Svc], missing: bool, st: State) -> State {
        decide(
            &Inputs {
                now,
                services,
                health: &BTreeMap::new(),
                billing: CLEAR_BILLING,
                truncated: false,
                missing_env: missing,
            },
            &Limits::default(),
            st,
        )
        .0
    }

    #[test]
    fn mixed_inventory_streak_alerts_once_and_retains_incident_identity() {
        // Rotate every incomplete kind through the threshold, with and without an incident.
        for rotation in 0..3 {
            for already_open in [false, true] {
                let mut st = State::default();
                if already_open {
                    st.report(T0 - 60, "existing outage".into());
                    st.outbox.clear();
                }
                let original = st.incident.clone();
                for tick in 0..9 {
                    st = match (tick + rotation) % 3 {
                        0 => inventory_decision(T0 + tick, &[], false, st),
                        1 => inventory_decision(T0 + tick, &[up("app", false)], true, st),
                        _ => truncated_tick(T0 + tick, st),
                    };
                    assert_eq!(st.incomplete_views, (tick + 1) as u32);
                    assert_eq!(st.outbox.len(), usize::from(tick >= 2));
                    if let Some(ref original) = original {
                        assert_eq!(st.incident.as_ref(), Some(original));
                    }
                    // The gate and counters survive each saved-state boundary.
                    st = serde_json::from_str(&serde_json::to_string(&st).unwrap()).unwrap();
                }
                let alert = &st.outbox[0];
                assert_eq!(
                    alert.kind,
                    if already_open {
                        MsgKind::Comment
                    } else {
                        MsgKind::Open
                    }
                );
                if !already_open {
                    assert!(alert.title.contains("inventory"));
                    assert!(!alert.title.contains("down"));
                }
                let incident = st.incident.clone();
                // A complete but down view resets the inventory gate, not the incident.
                st = inventory_decision(T0 + 10, &[down("app", false)], false, st);
                assert_eq!(st.incomplete_views, 0);
                assert_eq!(st.truncated_streak, 0);
                assert!(!st.truncation_noted);
                assert_eq!(st.incident, incident);
                st = inventory_decision(T0 + 11, &[up("app", false)], false, st);
                assert!(st.incident.is_none());
                assert_eq!(st.outbox.last().unwrap().kind, MsgKind::Close);
            }
        }
    }

    #[test]
    fn missing_environment_allows_billing_gated_database_first_recovery() {
        let services = [down("app", false), down("Postgres", true)];
        let input = Inputs {
            now: T0,
            services: &services,
            health: &BTreeMap::new(),
            billing: BillingRead::Unknown,
            truncated: false,
            missing_env: true,
        };
        let (st, actions) = decide(&input, &Limits::default(), State::default());
        assert!(actions.is_empty());
        assert!(st.tries.is_empty());
        let (st, actions) = decide(
            &Inputs {
                billing: CLEAR_BILLING,
                ..input
            },
            &Limits::default(),
            st,
        );
        assert_eq!(names(&actions), ["revive:Postgres:restore"]);
        assert_eq!(st.incomplete_views, 2);
        let incident = st.incident.clone();
        let mut st = st;
        st.read_fail_streak = 4;
        let st = inventory_decision(T0 + 60, &[up("app", false)], true, st);
        assert_eq!(st.read_fail_streak, 0);
        assert_eq!(st.incident, incident);
        assert_eq!(st.outbox.last().unwrap().kind, MsgKind::Comment);
    }

    #[test]
    fn empty_and_direct_truncated_decisions_preserve_recovery_state() {
        let mut saved = State {
            read_fail_streak: 4,
            billing_failures: 2,
            ..State::default()
        };
        saved.report(T0 - 60, "existing outage".into());
        saved.tries.insert("env1/app".into(), vec![T0 - 99999]);
        saved.restored.insert("env1/app".into());
        saved.health_fails.insert("env1/app".into(), 2);
        for truncated in [false, true] {
            let services = if truncated {
                vec![up("app", false)]
            } else {
                vec![]
            };
            let (after, actions) = run_t(
                T0,
                &services,
                &[("app", true)],
                CLEAR_BILLING,
                truncated,
                saved.clone(),
            );
            let mut expected = saved.clone();
            expected.incomplete_views = 1;
            if truncated {
                expected.truncated_streak = 1;
            } else {
                expected.read_fail_streak = 0;
            }
            assert!(actions.is_empty());
            assert_eq!(after, expected);
        }
        // Paused incomplete views preserve every counter, including an already-alerted streak.
        saved.incomplete_views = 7;
        saved.truncated_streak = 3;
        saved.truncation_noted = true;
        assert_eq!(paused_tick(T0, &[], false, saved.clone()), saved);
        assert_eq!(
            paused_tick(T0, &[up("app", false)], true, saved.clone()),
            saved
        );
    }

    #[test]
    fn complete_unhealthy_view_resets_inventory_gate_without_closing() {
        let mut st = truncated_tick(T0, State::default());
        st = truncated_tick(T0 + 1, st);
        st = truncated_tick(T0 + 2, st);
        let incident = st.incident.clone();
        let (st, actions) = run(
            T0 + 3,
            &[up("app", false)],
            &[("app", false)],
            BillingRead::Skipped,
            st,
        );
        assert!(actions.is_empty());
        assert_eq!(st.incomplete_views, 0);
        assert_eq!(st.truncated_streak, 0);
        assert!(!st.truncation_noted);
        assert_eq!(st.incident, incident);
        assert_eq!(st.outbox.len(), 1);
    }

    #[test]
    fn inventory_saved_state_defaults_and_compatibility() {
        let legacy: State = serde_json::from_value(json!({
            "read_failures": 4, "billing_unknown_streak": 2, "truncated_streak": 2
        }))
        .unwrap();
        assert_eq!(legacy.read_fail_streak, 4);
        assert_eq!(legacy.billing_failures, 2);
        assert_eq!(legacy.truncated_streak, 2);
        assert_eq!(legacy.incomplete_views, 0);
        assert!(!legacy.truncation_noted);
        let st = truncated_tick(T0, legacy);
        assert_eq!(st.truncated_streak, 3);
        assert_eq!(st.incomplete_views, 1);
        assert!(
            st.outbox.is_empty(),
            "legacy counter cannot bypass the shared gate"
        );
        assert_eq!(
            serde_json::from_value::<State>(serde_json::to_value(&st).unwrap()).unwrap(),
            st
        );
    }

    #[test]
    fn truncated_view_takes_no_action_and_leaves_tries_empty() {
        // A truncated view with a visible down app (database omitted):
        // no actions, tries and health_fails stay empty.
        let svcs = [down("app", false)];
        let (st, a) = run_t(T0, &svcs, &[], CLEAR_BILLING, true, State::default());
        assert!(a.is_empty());
        assert!(st.tries.is_empty());
        assert!(st.health_fails.is_empty());
        assert_eq!(st.incomplete_views, 1);
    }

    #[test]
    fn truncated_and_empty_views_leave_open_incident_open() {
        // Open an incident first via a normal run.
        let (open_st, _) = run(
            T0,
            &[down("app", false)],
            &[],
            CLEAR_BILLING,
            State::default(),
        );
        assert!(open_st.incident.is_some());
        let incident_outbox_len = open_st.outbox.len();

        // A truncated view must not close the incident.
        let (after_trunc, a) = run_t(
            T0 + 60,
            &[down("app", false)],
            &[],
            CLEAR_BILLING,
            true,
            open_st.clone(),
        );
        assert!(a.is_empty());
        assert!(
            after_trunc.incident.is_some(),
            "truncated view must not close incident"
        );
        assert_eq!(after_trunc.outbox.len(), incident_outbox_len);

        // An empty view must not close the incident either.
        let (after_empty, a) = run_t(T0 + 60, &[], &[], CLEAR_BILLING, false, open_st.clone());
        assert!(a.is_empty());
        assert!(
            after_empty.incident.is_some(),
            "empty view must not close incident"
        );
        assert_eq!(after_empty.outbox.len(), incident_outbox_len);
    }

    #[test]
    fn three_incomplete_views_post_one_alert_fourth_posts_none() {
        let svcs = [down("app", false)];
        let mut st = State::default();
        // First two: no alert yet.
        for tick in 1..=2_i64 {
            let (n, a) = run_t(T0 + tick, &svcs, &[], CLEAR_BILLING, true, st);
            st = n;
            assert!(a.is_empty());
            assert!(st.outbox.is_empty(), "no alert before threshold");
        }
        // Third: alert fires.
        let (n, a) = run_t(T0 + 3, &svcs, &[], CLEAR_BILLING, true, st);
        st = n;
        assert!(a.is_empty());
        assert_eq!(st.outbox.len(), 1);
        assert!(st.outbox[0].text.contains("3 consecutive incomplete"));
        assert!(st.truncation_noted);
        // Fourth: no second alert.
        let n_outbox = st.outbox.len();
        let (n, a) = run_t(T0 + 4, &svcs, &[], CLEAR_BILLING, true, st);
        st = n;
        assert!(a.is_empty());
        assert_eq!(
            st.outbox.len(),
            n_outbox,
            "fourth view posts no second alert"
        );
    }

    #[test]
    fn complete_view_resets_incomplete_counter_and_flag() {
        let svcs = [down("app", false)];
        let mut st = State::default();
        for tick in 1..=3_i64 {
            st = run_t(T0 + tick, &svcs, &[], CLEAR_BILLING, true, st).0;
        }
        assert_eq!(st.incomplete_views, 3);
        assert!(st.truncation_noted);
        // A complete non-empty view resets both.
        let (st, _) = run_t(T0 + 4, &svcs, &[], CLEAR_BILLING, false, st);
        assert_eq!(st.incomplete_views, 0);
        assert!(!st.truncation_noted);
    }

    #[test]
    fn complete_view_restores_database_first() {
        let s = [down("Postgres", true), down("app", false)];
        let (_, a) = run_t(T0, &s, &[], CLEAR_BILLING, false, State::default());
        assert_eq!(names(&a), ["revive:Postgres:restore"]);
    }

    fn one_service_env(env_page_info: Value, si_page_info: Value) -> Value {
        json!({"projects": {"pageInfo": {"hasNextPage": false}, "edges": [
            {"node": {"name": "campaign-hub", "environments": {"pageInfo": env_page_info, "edges": [
                {"node": {"id": "e1", "name": "production", "serviceInstances": {"pageInfo": si_page_info, "edges": [
                    {"node": {"serviceId": "s1", "serviceName": "web", "cronSchedule": null, "source": {"image": null},
                              "latestDeployment": {"status": "SUCCESS"}, "activeDeployments": [{"id": "d1", "status": "SUCCESS"}]}}
                ]}}}
            ]}}}
        ]}})
    }

    #[test]
    fn collect_detects_serviceinstances_next_page() {
        let watch = parse_watch(r#"[{"env":"e1"}]"#).unwrap();
        let data = one_service_env(json!({"hasNextPage": false}), json!({"hasNextPage": true}));
        let view = collect(&data, &watch);
        assert!(view.truncated);
        assert_eq!(view.services.len(), 1);
        assert!(view.missing.is_empty());
        let clean = one_service_env(json!({"hasNextPage": false}), json!({"hasNextPage": false}));
        assert!(!collect(&clean, &watch).truncated);
    }

    #[test]
    fn collect_detects_environments_next_page() {
        let watch = parse_watch(r#"[{"env":"e1"},{"env":"e2"}]"#).unwrap();
        let data = one_service_env(json!({"hasNextPage": true}), json!({"hasNextPage": false}));
        let view = collect(&data, &watch);
        assert!(view.truncated);
        assert_eq!(view.services.len(), 1);
        assert_eq!(view.missing, ["e2"]);
    }

    #[test]
    fn collect_treats_absent_or_next_projects_page_as_truncated() {
        let watch = parse_watch(r#"[{"env":"e1"}]"#).unwrap();
        let mut data =
            one_service_env(json!({"hasNextPage": false}), json!({"hasNextPage": false}));
        assert!(!collect(&data, &watch).truncated);
        data["projects"]["pageInfo"] = json!({"hasNextPage": true});
        assert!(collect(&data, &watch).truncated);
        data["projects"].as_object_mut().unwrap().remove("pageInfo");
        assert!(collect(&data, &watch).truncated);
        // Absent pageInfo on the other levels fails closed too.
        let mut data =
            one_service_env(json!({"hasNextPage": false}), json!({"hasNextPage": false}));
        data["projects"]["edges"][0]["node"]["environments"]
            .as_object_mut()
            .unwrap()
            .remove("pageInfo");
        assert!(collect(&data, &watch).truncated);
        let mut data =
            one_service_env(json!({"hasNextPage": false}), json!({"hasNextPage": false}));
        data["projects"]["edges"][0]["node"]["environments"]["edges"][0]["node"]
            ["serviceInstances"]
            .as_object_mut()
            .unwrap()
            .remove("pageInfo");
        assert!(collect(&data, &watch).truncated);
    }

    fn two_project_pages_data() -> Value {
        json!({"projects": {"pageInfo": {"hasNextPage": false}, "edges": [
            {"node": {"name": "project-a", "environments": {"pageInfo": {"hasNextPage": false}, "edges": [
                {"node": {"id": "ea", "name": "production", "serviceInstances": {"pageInfo": {"hasNextPage": false}, "edges": [
                    {"node": {"serviceId": "sa1", "serviceName": "db", "cronSchedule": null, "source": {"image": "pg:17"},
                              "latestDeployment": {"status": "SUCCESS"}, "activeDeployments": [{"id": "da1", "status": "SUCCESS"}]}}
                ]}}}
            ]}}},
            {"node": {"name": "project-b", "environments": {"pageInfo": {"hasNextPage": false}, "edges": [
                {"node": {"id": "eb", "name": "production", "serviceInstances": {"pageInfo": {"hasNextPage": false}, "edges": [
                    {"node": {"serviceId": "sb1", "serviceName": "app", "cronSchedule": null, "source": {"image": null},
                              "latestDeployment": {"status": "SUCCESS"}, "activeDeployments": [{"id": "db1", "status": "SUCCESS"}]}}
                ]}}}
            ]}}}
        ]}})
    }

    #[test]
    fn collect_merges_two_project_pages_without_truncation() {
        let watch = parse_watch(r#"[{"env":"ea"},{"env":"eb"}]"#).unwrap();
        let data = two_project_pages_data();
        let view = collect(&data, &watch);
        assert!(
            !view.truncated,
            "complete two-project merge must not be truncated"
        );
        assert_eq!(view.services.len(), 2);
        assert_eq!(view.services[0].name, "db");
        assert_eq!(view.services[1].name, "app");
        assert!(view.missing.is_empty());
    }

    #[test]
    fn collect_missing_service_id_marks_truncated() {
        let watch = parse_watch(r#"[{"env":"ea"}]"#).unwrap();
        let mut data = two_project_pages_data();
        data["projects"]["edges"][0]["node"]["environments"]["edges"][0]["node"]
            ["serviceInstances"]["edges"][0]["node"]
            .as_object_mut()
            .unwrap()
            .remove("serviceId");
        let view = collect(&data, &watch);
        assert!(view.truncated, "missing serviceId must mark view truncated");
        assert!(
            view.services.is_empty(),
            "malformed node must not be collected"
        );
    }

    #[test]
    fn collect_missing_service_name_marks_truncated() {
        let watch = parse_watch(r#"[{"env":"ea"}]"#).unwrap();
        let mut data = two_project_pages_data();
        data["projects"]["edges"][0]["node"]["environments"]["edges"][0]["node"]
            ["serviceInstances"]["edges"][0]["node"]
            .as_object_mut()
            .unwrap()
            .remove("serviceName");
        let view = collect(&data, &watch);
        assert!(
            view.truncated,
            "missing serviceName must mark view truncated"
        );
        assert!(
            view.services.is_empty(),
            "malformed node must not be collected"
        );
    }

    #[test]
    fn app_only_cutoff_preserves_saved_recovery_state() {
        // Open an incident on app + db, save the state, then simulate a truncated tick
        // where only app was visible (db cut off by pagination).
        let (st_with_incident, _) = run(
            T0,
            &[down("Postgres", true), down("app", false)],
            &[],
            CLEAR_BILLING,
            State::default(),
        );
        assert!(st_with_incident.incident.is_some());
        let tries_before = st_with_incident.tries.clone();
        let outbox_len = st_with_incident.outbox.len();

        // A truncated view with only app visible must leave all state intact.
        let st_after = truncated_tick(T0 + 60, st_with_incident);
        assert!(st_after.incident.is_some(), "incident must remain open");
        assert_eq!(st_after.tries, tries_before, "tries must be unchanged");
        assert_eq!(
            st_after.outbox.len(),
            outbox_len,
            "no extra messages on the first truncated tick"
        );
        assert_eq!(st_after.truncated_streak, 1);
    }

    #[test]
    fn complete_view_after_truncated_restores_db_first_even_when_app_listed_first() {
        // A truncated tick leaves no tries.  The subsequent complete view must still use
        // database-first ordering (by image flag) even when app appears before Postgres.
        let st_truncated = truncated_tick(T0, State::default());
        assert_eq!(st_truncated.truncated_streak, 1);

        // Complete view: app listed first, Postgres listed second.
        let svcs_app_first = [down("app", false), down("Postgres", true)];
        let (_, actions) = run(T0 + 60, &svcs_app_first, &[], CLEAR_BILLING, st_truncated);
        assert_eq!(
            names(&actions),
            ["revive:Postgres:restore"],
            "Postgres must be revived before app even when app is listed first"
        );
    }

    #[test]
    fn truncated_ticks_alert_once_at_three_and_keep_state() {
        let svcs = [up("db", true), down("app", false)];
        let (mut st, _) = run(T0, &svcs, &[], CLEAR_BILLING, State::default());
        st.health_fails.insert("env1/db".into(), 2);
        st.billing_failures = 2;
        st.read_fail_streak = 1;
        let mut expected = st.clone();
        for i in 1..=2 {
            st = truncated_tick(T0 + i, st);
            expected.truncated_streak = i as u32;
            expected.incomplete_views = i as u32;
            assert_eq!(st, expected);
        }
        st = truncated_tick(T0 + 3, st);
        let alert = st.outbox.last().unwrap();
        assert_eq!(alert.kind, MsgKind::Comment);
        assert!(alert.text.contains("incomplete service inventories"));
        expected.outbox.push(alert.clone());
        expected.truncated_streak = 3;
        expected.incomplete_views = 3;
        expected.truncation_noted = true;
        assert_eq!(st, expected);
        for i in 4..=6 {
            st = truncated_tick(T0 + i, st);
            expected.truncated_streak = i as u32;
            expected.incomplete_views = i as u32;
            assert_eq!(st, expected);
        }
        // A complete view resets the streak and resumes normal decisions.
        let (st, _) = run(T0 + 100, &svcs, &[], CLEAR_BILLING, st);
        assert_eq!(st.truncated_streak, 0);
    }

    #[test]
    fn truncated_streak_opens_an_incident_when_none_is_open() {
        let mut st = State::default();
        for i in 0..3 {
            st = truncated_tick(T0 + i, st);
        }
        assert_eq!(st.outbox[0].kind, MsgKind::Open);
        assert!(st.incident.is_some());
        assert!(st.tries.is_empty());
    }

    fn deployment_history(rows: &[(&str, &str, &str)]) -> Value {
        let edges: Vec<_> = rows
            .iter()
            .map(|&(id, status, created_at)| json!({"node": {"id": id, "status": status, "createdAt": created_at}}))
            .collect();
        json!({"deployments": {"edges": edges}})
    }

    #[test]
    fn last_ran_selects_the_newest_in_either_order() {
        let mut rows = [
            ("older", "CRASHED", "2026-10-06T10:00:00Z"),
            ("sleeping", "SLEEPING", "2026-10-06T11:00:00Z"),
            ("removed", "REMOVED", "2026-10-06T12:00:00Z"),
            ("latest", "SUCCESS", "2026-10-06T13:00:00Z"),
        ];
        assert_eq!(last_ran(&deployment_history(&rows)), Some("latest"));
        rows.reverse();
        assert_eq!(last_ran(&deployment_history(&rows)), Some("latest"));
    }

    #[test]
    fn last_ran_compares_fractional_seconds_and_utc_offsets() {
        let history = deployment_history(&[
            ("whole", "SUCCESS", "2026-10-06T12:00:00Z"),
            ("newest", "SLEEPING", "2026-10-06T08:00:00.2-04:00"),
            ("fraction", "REMOVED", "2026-10-06T13:00:00.19+01:00"),
        ]);
        assert_eq!(last_ran(&history), Some("newest"));
    }

    #[test]
    fn last_ran_skips_failed_builds() {
        let failed = [("failed", "FAILED", "2026-10-06T13:00:00Z")];
        assert_eq!(
            last_ran(&deployment_history(&[
                failed[0],
                ("restorable", "REMOVED", "2026-10-06T12:00:00Z"),
            ])),
            Some("restorable")
        );
        assert_eq!(last_ran(&deployment_history(&failed)), None);
        assert_eq!(last_ran(&deployment_history(&[])), None);
    }

    #[test]
    fn last_ran_requires_newest_first_order_on_a_full_page() {
        let mut rows = [("failed", "FAILED", "2026-10-06T11:00:00Z"); DEPLOYMENT_HISTORY_LIMIT];
        rows[0] = ("latest", "REMOVED", "2026-10-06T12:00:00Z");
        rows[1] = ("older", "CRASHED", "2026-10-06T11:30:00Z");
        assert_eq!(last_ran(&deployment_history(&rows)), Some("latest"));
        rows.reverse();
        assert_eq!(last_ran(&deployment_history(&rows)), None);
        rows.reverse();

        // Even an inversion among failed builds undermines the capped page's ordering.
        rows[DEPLOYMENT_HISTORY_LIMIT - 1] = ("late-failure", "FAILED", "2026-10-06T11:15:00Z");
        assert_eq!(last_ran(&deployment_history(&rows)), None);
        assert_eq!(last_ran(&deployment_history(&rows[1..])), Some("older"));
    }

    #[test]
    fn last_ran_rejects_uncertain_candidates() {
        let mut history = deployment_history(&[
            ("latest", "REMOVED", "2026-10-06T12:00:00Z"),
            ("other", "SUCCESS", "2026-10-06T08:00:00-04:00"),
        ]);
        assert_eq!(last_ran(&history), None);
        let other = &mut history["deployments"]["edges"][1]["node"];
        other["createdAt"] = json!("invalid");
        assert_eq!(last_ran(&history), None);
        history["deployments"]["edges"][1]["node"]
            .as_object_mut()
            .unwrap()
            .remove("createdAt");
        assert_eq!(last_ran(&history), None);
    }

    #[test]
    fn last_ran_compares_fractional_and_whole_timestamps() {
        // Exercise the PR's fractional timestamp cases through the shared RFC3339 parser.
        let rows = [
            ("whole", "REMOVED", "2026-10-06T07:43:27Z"),
            ("tenths", "REMOVED", "2026-10-06T07:43:27.1Z"),
            ("hundredths", "REMOVED", "2026-10-06T07:43:27.12Z"),
            ("milliseconds", "REMOVED", "2026-10-06T07:43:27.123+00:00"),
        ];
        assert_eq!(last_ran(&deployment_history(&rows)), Some("milliseconds"));
        assert_eq!(
            last_ran(&deployment_history(&rows[..3])),
            Some("hundredths")
        );
        assert_eq!(last_ran(&deployment_history(&rows[..2])), Some("tenths"));
    }

    #[test]
    fn config_parsing() {
        assert!(parse_watch("[]").is_err());
        assert!(parse_watch("nope").is_err());
        assert!(parse_watch(r#"[{"env":"not an id!"}]"#).is_err());
        assert!(parse_watch(r#"[{"env":"abc-123","health":{"x":"ftp://y"}}]"#).is_err());
        assert!(parse_watch(r#"[{"env":"abc-123"}]"#).is_ok());
        let l = parse_limits(|k| match k {
            "COOLDOWN_S" => Some("5".into()),
            "MAX_TRIES" => Some("junk".into()),
            "HEALTH_FAILS" => Some(" 4 ".into()),
            _ => None,
        });
        assert_eq!(l.cooldown_s, 60, "clamped up to the minimum");
        assert_eq!(l.max_tries, DEFAULT_MAX_TRIES);
        assert_eq!(l.health_fails, 4);
    }

    #[test]
    fn billing_parse() {
        let b = parse_billing(&json!({"workspace": {"customer": {"currentUsage": 12.5,
            "usageLimit": {"softLimit": 100, "hardLimit": 100, "isOverLimit": true}}}}))
        .unwrap();
        assert_eq!(
            b,
            Billing {
                over_limit: true,
                usage: Some(12.5),
                hard_limit: Some(100.0)
            }
        );
        let no_limit = parse_billing(
            &json!({"workspace": {"customer": {"currentUsage": 0, "usageLimit": null}}}),
        )
        .unwrap();
        assert_eq!(
            no_limit,
            Billing {
                over_limit: false,
                usage: Some(0.0),
                hard_limit: None,
            }
        );
        assert_eq!(
            parse_billing(&json!({"workspace": {"customer": {"currentUsage": 12.5,
                "usageLimit": {"hardLimit": 100, "isOverLimit": false}}}})),
            Some(Billing {
                over_limit: false,
                usage: Some(12.5),
                hard_limit: Some(100.0),
            })
        );
    }

    #[test]
    fn billing_parse_rejects_incomplete_and_malformed_answers() {
        for data in [json!({}), json!({"workspace": {"customer": null}})] {
            assert_eq!(parse_billing(&data), None, "{data}");
        }
        for customer in [
            json!({"currentUsage": 12.5}),
            json!({"usageLimit": 100}),
            json!({"usageLimit": {"hardLimit": 100}}),
            json!({"usageLimit": {"isOverLimit": null}}),
            json!({"usageLimit": {"isOverLimit": "false"}}),
        ] {
            let data = json!({"workspace": {"customer": customer}});
            assert_eq!(parse_billing(&data), None, "{data}");
        }
    }

    #[test]
    fn read_failures_default_on_legacy_state() {
        // State serialized before the streak existed must deserialize with read_failures=0.
        let legacy = r#"{"tries":{},"health_fails":{},"restored":[],"incident":null,"outbox":[]}"#;
        let st: State = serde_json::from_str(legacy).unwrap();
        assert_eq!(st.read_fail_streak, 0);
        let with_streak = State {
            read_fail_streak: 3,
            ..State::default()
        };
        let round: State =
            serde_json::from_str(&serde_json::to_string(&with_streak).unwrap()).unwrap();
        assert_eq!(round.read_fail_streak, 3);
    }

    #[test]
    fn read_failure_reuses_open_incident() {
        let mut st = State::default();
        st.report(T0, "service is down".into());
        let n_outbox = st.outbox.len();
        assert_eq!(st.outbox[0].kind, MsgKind::Open);
        for i in 0..5_i64 {
            st = record_read_failure(T0 + 10 + i, st);
        }
        assert!(st.incident.is_some(), "existing incident is preserved");
        assert_eq!(st.read_fail_streak, 5);
        assert_eq!(st.outbox.len(), n_outbox + 1);
        assert_eq!(st.outbox.last().unwrap().kind, MsgKind::Comment);
    }

    #[test]
    fn read_failures_preserve_existing_counters() {
        let mut st = State::default();
        st.tries.insert("env/svc".into(), vec![T0 - 60]);
        st.health_fails.insert("env/svc".into(), 2);
        st.restored.insert("env/svc".into());
        for i in 0..6_i64 {
            st = record_read_failure(T0 + i, st);
        }
        assert_eq!(st.tries.get("env/svc").map(Vec::len), Some(1));
        assert_eq!(st.health_fails.get("env/svc").copied(), Some(2));
        assert!(st.restored.contains("env/svc"));
    }

    #[test]
    fn issue_key_and_time() {
        assert!(body_has_key(&issue_body("hello")));
        assert!(!body_has_key("key: RAILWAY-WATCHDOG-OTHER"));
        assert_eq!(fmt_et(1_791_287_027), "Tue Oct 6, 7:43 AM EDT");
        assert_eq!(fmt_et(1_796_000_000), "Sun Nov 29, 7:53 PM EST");
    }

    #[test]
    fn pause_read_fails_closed() {
        let some = |v: &str| Ok::<_, String>(Some(v.to_string()));
        assert!(actions_paused(&Err::<Option<String>, _>(
            "kv down".to_string()
        )));
        assert!(actions_paused(&some("1")));
        assert!(actions_paused(&some(" off ")));
        assert!(!actions_paused(&Ok::<Option<String>, String>(None)));
        assert!(!actions_paused(&some("")));
        assert!(!actions_paused(&some(" \n\t ")));
    }

    #[test]
    fn pause_then_resume_keeps_attempts_and_recovers() {
        // A paused tick never calls decide, so the saved state is untouched; after the pause
        // clears, the service still has its tries and is acted on only within its budget.
        let svcs = [up("db", true), down("app", false)];
        let (saved, a) = run(T0, &svcs, &[], CLEAR_BILLING, State::default());
        assert_eq!(names(&a), ["revive:app:restore"]);
        let paused = actions_paused(&Err::<Option<String>, _>("kv down"));
        assert!(paused);
        let (after, a) = run(T0 + 700, &svcs, &[], CLEAR_BILLING, saved.clone());
        assert_eq!(names(&a), ["revive:app:fresh"]);
        assert_eq!(after.tries["env1/app"].len(), 2);
        assert_eq!(saved.tries["env1/app"].len(), 1);
    }

    #[test]
    fn paused_tick_never_acts_and_keeps_bookkeeping() {
        let svcs = [up("db", true), down("app", false)];
        let (mut saved, _) = run(T0, &svcs, &[], CLEAR_BILLING, State::default());
        saved.health_fails.insert("env1/db".into(), 2);
        saved.read_fail_streak = 3;
        saved.billing_failures = 2;
        let after = paused_tick(T0 + 700, &svcs, false, saved.clone());
        assert_eq!(after, saved);
        // The same stopped services, once resumed, are still within their saved budget.
        let (resumed, a) = run(T0 + 700, &svcs, &[], CLEAR_BILLING, after);
        assert_eq!(names(&a), ["revive:app:fresh"]);
        assert_eq!(resumed.tries["env1/app"].len(), 2);
    }

    #[test]
    fn paused_tick_closes_an_incident_only_when_everything_is_up() {
        let (open, _) = run(
            T0,
            &[up("db", true), down("app", false)],
            &[],
            CLEAR_BILLING,
            State::default(),
        );
        assert!(open.incident.is_some());
        let all_up = [up("db", true), up("app", false)];
        let kept = paused_tick(
            T0 + 60,
            &[up("db", true), down("app", false)],
            false,
            open.clone(),
        );
        assert_eq!(kept, open);
        let missing = paused_tick(T0 + 60, &all_up, true, open.clone());
        assert_eq!(missing, open);
        let empty = paused_tick(T0 + 60, &[], false, open.clone());
        assert_eq!(empty, open);
        let closed = paused_tick(T0 + 60, &all_up, false, open.clone());
        assert!(closed.incident.is_none());
        assert_eq!(closed.outbox.last().unwrap().kind, MsgKind::Close);
        assert_eq!(closed.outbox.len(), open.outbox.len() + 1);
        assert_eq!(closed.tries, open.tries);
        // No incident: nothing to close.
        let none = paused_tick(T0 + 60, &all_up, false, State::default());
        assert_eq!(none, State::default());
    }

    #[test]
    fn read_failures_alert_once_at_five_and_keep_state() {
        let svcs = [up("db", true), down("app", false)];
        let (mut st, _) = run(T0, &svcs, &[], CLEAR_BILLING, State::default());
        st.health_fails.insert("env1/db".into(), 2);
        st.billing_failures = 2;
        let incident = st.incident.as_mut().unwrap();
        incident.gave_up.insert("env1/other".into());
        incident.cap_noted = true;
        incident.budget_noted = true;
        st.outbox[0].tries = 1;
        let mut expected = st.clone();
        for i in 1..=4 {
            st = record_read_failure(T0 + i, st);
            expected.read_fail_streak = i as u32;
            assert_eq!(st, expected);
        }
        st = record_read_failure(T0 + 5, st);
        let alert = st.outbox.last().unwrap();
        assert_eq!(alert.kind, MsgKind::Comment);
        assert!(alert.text.contains("could not read Railway"));
        expected.outbox.push(alert.clone());
        expected.read_fail_streak = 5;
        assert_eq!(st, expected);
        for i in 6..=9 {
            st = record_read_failure(T0 + i, st);
            expected.read_fail_streak = i as u32;
            assert_eq!(st, expected);
        }
    }

    #[test]
    fn read_failure_streak_opens_an_incident_and_a_good_read_resets_and_closes_it() {
        let mut st = State::default();
        for i in 0..5 {
            st = record_read_failure(T0 + i, st);
        }
        assert_eq!(st.outbox[0].kind, MsgKind::Open);
        assert!(st.incident.is_some());
        let (st, a) = run(
            T0 + 60,
            &[up("db", true), up("app", false)],
            &[],
            BillingRead::Skipped,
            st,
        );
        assert!(a.is_empty());
        assert_eq!(st.read_fail_streak, 0);
        assert!(st.incident.is_none());
        assert_eq!(st.outbox.last().unwrap().kind, MsgKind::Close);
        // A new streak counts from zero and alerts again at five.
        let mut st = st;
        for i in 0..5 {
            st = record_read_failure(T0 + 100 + i, st);
        }
        assert_eq!(
            st.outbox.iter().filter(|m| m.kind == MsgKind::Open).count(),
            2
        );
    }

    #[test]
    fn billing_streak_accepts_alternate_saved_field_name() {
        let st: State = serde_json::from_value(json!({"billing_unknown_streak": 2})).unwrap();
        assert_eq!(st.billing_failures, 2);
        assert_eq!(serde_json::to_value(st).unwrap()["billing_failures"], 2);
    }

    #[test]
    fn old_saved_state_without_failure_streaks_still_loads() {
        let st: State = serde_json::from_str(r#"{"tries":{},"outbox":[]}"#).unwrap();
        assert_eq!(st.read_fail_streak, 0);
        assert_eq!(st.billing_failures, 0);
    }

    #[test]
    fn saved_read_failure_streak_round_trips() {
        let legacy: State = serde_json::from_value(json!({ "read_failures": 4 })).unwrap();
        assert_eq!(legacy.read_fail_streak, 4);
        let st = record_read_failure(T0, legacy);
        assert_eq!(st.outbox[0].kind, MsgKind::Open);
        let saved = serde_json::to_value(&st).unwrap();
        assert_eq!(saved["read_fail_streak"], 5);
        assert_eq!(serde_json::from_value::<State>(saved).unwrap(), st);
    }

    #[test]
    fn truncated_view_takes_no_action_and_preserves_state() {
        // cut-off page: app is visible and down, database is on a page we never fetched.
        let s = [down("app", false)];
        let (st, a) = run_t(T0, &s, &[], CLEAR_BILLING, true, State::default());
        assert!(a.is_empty(), "no actions on a truncated view");
        assert!(st.tries.is_empty(), "tries must not be incremented");
        assert!(st.health_fails.is_empty());
        assert_eq!(st.incomplete_views, 1);
    }

    #[test]
    fn truncated_view_keeps_incident_open() {
        // Open an incident with a full view, then verify a truncated view does not close it.
        let (st, _) = run(
            T0,
            &[down("app", false)],
            &[],
            CLEAR_BILLING,
            State::default(),
        );
        assert!(st.incident.is_some(), "incident opened on full view");
        // Truncated view: app appears healthy, but we can't trust the picture.
        let (st, a) = run_t(T0 + 120, &[up("app", false)], &[], CLEAR_BILLING, true, st);
        assert!(a.is_empty());
        assert!(
            st.incident.is_some(),
            "incident must stay open on truncated view"
        );
    }

    #[test]
    fn empty_view_keeps_incident_open() {
        let (st, _) = run(
            T0,
            &[down("app", false)],
            &[],
            CLEAR_BILLING,
            State::default(),
        );
        assert!(st.incident.is_some());
        // Empty view (no services): must not declare everything healthy.
        let (st, a) = run_t(T0 + 120, &[], &[], CLEAR_BILLING, false, st);
        assert!(a.is_empty());
        assert!(
            st.incident.is_some(),
            "incident must stay open on empty view"
        );
        assert_eq!(st.incomplete_views, 1);
    }

    #[test]
    fn three_incomplete_views_alert_once() {
        let mut st = State::default();
        // First two: no alert yet.
        for i in 0..2_i64 {
            (st, _) = run_t(T0 + 60 * i, &[], &[], CLEAR_BILLING, false, st);
        }
        assert!(st.outbox.is_empty(), "no alert before the threshold");
        // Third: alert fires.
        (st, _) = run_t(T0 + 120, &[], &[], CLEAR_BILLING, false, st);
        assert_eq!(st.incomplete_views, 3);
        assert!(st.truncation_noted);
        let alert = st.outbox.last().unwrap();
        assert!(alert.text.contains("3 consecutive incomplete"));
        // Subsequent incomplete views: no additional alert.
        let n = st.outbox.len();
        (st, _) = run_t(T0 + 180, &[], &[], CLEAR_BILLING, true, st);
        assert_eq!(st.outbox.len(), n, "alert fires only once per streak");
        // A good view resets the counter.
        (st, _) = run(T0 + 240, &[up("app", false)], &[], BillingRead::Skipped, st);
        assert_eq!(st.incomplete_views, 0);
        assert!(!st.truncation_noted);
    }

    fn run_me(
        now: i64,
        svcs: &[Svc],
        health: &[(&str, bool)],
        billing: BillingRead,
        st: State,
    ) -> (State, Vec<Action>) {
        let h: BTreeMap<String, bool> = health
            .iter()
            .map(|(k, v)| (format!("env1/{k}"), *v))
            .collect();
        decide(
            &Inputs {
                now,
                services: svcs,
                health: &h,
                billing,
                truncated: false,
                missing_env: true,
            },
            &Limits::default(),
            st,
        )
    }

    #[test]
    fn mixed_incomplete_sequence_fires_one_alert() {
        let svcs = [down("app", false)];
        let mut st = State::default();
        // empty view
        (st, _) = run_t(T0, &[], &[], CLEAR_BILLING, false, st);
        // truncated view
        (st, _) = run_t(T0 + 60, &svcs, &[], CLEAR_BILLING, true, st);
        assert_eq!(st.incomplete_views, 2, "both count toward the same streak");
        assert!(st.outbox.is_empty(), "no alert before the threshold");
        // missing-env view: third incomplete — alert fires
        (st, _) = run_me(T0 + 120, &svcs, &[], CLEAR_BILLING, st);
        assert_eq!(st.incomplete_views, 3);
        assert!(st.truncation_noted);
        assert!(
            st.outbox.iter().any(|m| m
                .text
                .contains("3 consecutive incomplete service inventories")),
            "alert describes the unified streak"
        );
        // Fourth incomplete: no second alert.
        let n = st.outbox.len();
        (st, _) = run_t(T0 + 180, &svcs, &[], CLEAR_BILLING, true, st);
        assert_eq!(st.outbox.len(), n, "no second alert");
    }

    #[test]
    fn missing_env_keeps_incident_open() {
        let svcs = [up("app", false)];
        // Open an incident via a down-service run, then flip to up with missing_env.
        let (st, _) = run(
            T0,
            &[down("app", false)],
            &[],
            CLEAR_BILLING,
            State::default(),
        );
        assert!(st.incident.is_some(), "incident opened");
        let inc_outbox_len = st.outbox.len();
        // Now all visible services are up but an environment is missing.
        let (st, a) = run_me(T0 + 60, &svcs, &[], BillingRead::Skipped, st);
        assert!(a.is_empty());
        assert!(
            st.incident.is_some(),
            "incident must stay open when missing_env"
        );
        assert_eq!(st.outbox.len(), inc_outbox_len, "no new message");
    }

    #[test]
    fn missing_env_allows_recovery_for_visible_services() {
        let svcs = [down("app", false)];
        let (_, a) = run_me(T0, &svcs, &[], CLEAR_BILLING, State::default());
        assert_eq!(names(&a), ["revive:app:restore"], "recovery still fires");
    }

    #[test]
    fn truncated_decide_does_not_reset_read_fail_streak() {
        let st = State {
            read_fail_streak: 4,
            ..State::default()
        };
        let svcs = [up("app", false)];
        let (st, _) = run_t(T0, &svcs, &[], CLEAR_BILLING, true, st);
        assert_eq!(
            st.read_fail_streak, 4,
            "truncated view must not reset streak"
        );
    }

    #[test]
    fn missing_env_resets_read_fail_streak() {
        let st = State {
            read_fail_streak: 4,
            ..State::default()
        };
        let svcs = [up("app", false)];
        let (st, _) = run_me(T0, &svcs, &[], BillingRead::Skipped, st);
        assert_eq!(st.read_fail_streak, 0, "non-truncated view resets streak");
    }

    #[test]
    fn missing_env_database_first_ordering() {
        let svcs = [down("Postgres", true), down("app", false)];
        let (_, a) = run_me(T0, &svcs, &[], CLEAR_BILLING, State::default());
        assert_eq!(names(&a), ["revive:Postgres:restore"], "db before app");
    }
}

/// Dry run against a real Railway answer, read-only. Save the Worker's `projects` query result
/// to a file, then: SNAPSHOT=/path/to.json WATCH="$(...)" cargo test dry_run -- --ignored --nocapture
#[cfg(test)]
mod dry_run {
    use super::*;

    #[test]
    #[ignore]
    fn dry_run() {
        let snap: Value = serde_json::from_str(
            &std::fs::read_to_string(std::env::var("SNAPSHOT").unwrap()).unwrap(),
        )
        .unwrap();
        let data = snap.get("data").unwrap_or(&snap);
        let watch = parse_watch(&std::env::var("WATCH").unwrap()).unwrap();
        let view = collect(data, &watch);
        for s in &view.services {
            println!(
                "{:?}\t{}\t{}{}",
                phase(s),
                s.place,
                s.name,
                if s.image { " (database)" } else { "" }
            );
        }
        println!("missing environments: {:?}", view.missing);
        println!("truncated: {}", view.truncated);
        let h = BTreeMap::new();
        let (_, actions) = decide(
            &Inputs {
                now: 0,
                services: &view.services,
                health: &h,
                billing: CLEAR_BILLING,
                truncated: view.truncated,
                missing_env: !view.missing.is_empty(),
            },
            &Limits::default(),
            State::default(),
        );
        println!("would do: {actions:?}");
    }
}
