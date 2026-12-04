import { useCallback, useEffect, useState } from "react";
import { api, num } from "./api.js";
import { STATE, hhmm, mmss, when } from "./marketing.js";

const PERIODS = [["today", "Today"], ["week", "Last 7 days"], ["month", "This month"]];
const CAMPAIGN_NAME = { approved: "Approved, not completing", application: "Push to Deal", missed: "Missed callback (sales)", repeat: "Repeat (closed loan)", callback: "Call back" };
const OUTCOMES = [["will_complete", "Will complete today"], ["call_back", "Call back later"], ["needs_help", "Needs help"], ["not_interested", "Not interested"],
  ["wrong_number", "Wrong number"], ["took_loan", "Took a loan elsewhere"], ["no_answer", "No answer"]];
const REASONS = [["esign", "E-sign not completed"], ["mandate", "Mandate not completed"], ["bank", "Bank verification not done"], ["offer", "Has not accepted the offer"],
  ["details_done", "Details filled, not moved on"], ["details", "Application details not filled"], ["selfie", "Selfie not done"], ["aadhaar", "Aadhaar not done"], ["pan", "PAN step not done"]];

function Period({ value, onChange }) {
  return (
    <select value={value} onChange={(e) => onChange(e.target.value)} aria-label="Period">
      {PERIODS.map(([k, t]) => <option key={k} value={k}>{t}</option>)}
    </select>
  );
}

function Kpi({ label, value, sub }) {
  return (
    <div className="card kpi">
      <div className="muted small">{label}</div>
      <div className="kpi-value">{value}</div>
      {sub && <div className="muted small">{sub}</div>}
    </div>
  );
}

// Customers Smartflo is ringing right now (a call that has not been answered has no agent in Smartflo, so none is named).
function RingingNow() {
  const [rows, setRows] = useState(null);
  useEffect(() => {
    let live = true;
    const load = () => api("/marketing/ringing").then((x) => live && setRows(x.ringing)).catch(() => {});
    load();
    const t = setInterval(load, 4000);
    return () => { live = false; clearInterval(t); };
  }, []);
  return (
    <div style={{ margin: "4px 0 14px" }}>
      <strong>Customers ringing now</strong>{" "}<span className="muted small">updates every 4 seconds</span>
      {rows && rows.length > 0 ? (
        <table>
          <thead><tr><th>Customer</th><th>Application</th><th>Campaign</th><th>Stopped at</th><th className="r">Ringing for</th></tr></thead>
          <tbody>{rows.map((r) => <tr key={r.application_id}><td>{r.customer_name}</td><td>{r.application_id}</td><td>{CAMPAIGN_NAME[r.campaign]}</td><td>{r.reason_label}</td><td className="r">{mmss(r.seconds)}</td></tr>)}</tbody>
        </table>
      ) : <p className="muted small">{rows ? "No customer is ringing right now." : "Loading…"}</p>}
    </div>
  );
}

// ---------------------------------------------------------------------------------------------- overview
export function MktOverview({ go }) {
  const [period, setPeriod] = useState("today");
  const [d, setD] = useState(null);
  const [error, setError] = useState("");
  const load = useCallback(() => api(`/marketing/overview?period=${period}`).then((x) => { setD(x); setError(""); }).catch((e) => setError(e.message)), [period]);
  useEffect(() => { load(); const t = setInterval(load, 15000); return () => clearInterval(t); }, [load]);
  if (error && !d) return <p className="error">{error}</p>;
  if (!d) return <p className="muted">Loading…</p>;
  const t = d.totals;
  const max = Math.max(1, ...d.trend.map((x) => x.dials));
  return (
    <div className="stack">
      <div className="row"><Period value={period} onChange={setPeriod} /><span className="muted small">{d.period} · updates every 15 seconds</span></div>
      <div className="kpis">
        <Kpi label="Dials" value={num(t.dials)} />
        <Kpi label="Connected" value={num(t.connected)} sub={`${t.connect_rate}% connect rate`} />
        <Kpi label="Talk time" value={hhmm(t.talk_seconds)} sub={`${mmss(t.avg_talk)} average`} />
        <Kpi label="Customers spoken to" value={num(t.spoken)} />
        <Kpi label="Will complete today" value={num(t.will_complete)} />
        <Kpi label="Call back later" value={num(t.call_backs)} />
        <Kpi label="Need help" value={num(t.needs_help)} />
      </div>

      <section className="card">
        <h2>Campaigns</h2>
        <div className="scroll">
          <table>
            <thead><tr><th>Campaign</th><th>Status</th><th className="r">Agents</th><th className="r">Still to ring today</th><th className="r">Abandoned in total</th><th>List last filled</th></tr></thead>
            <tbody>
              {d.campaigns.map((c) => (
                <tr key={c.key}>
                  <td>{CAMPAIGN_NAME[c.key]}{c.caller_id ? <span className="muted small"> · caller ID {c.caller_id}</span> : ""}</td>
                  <td><span className={c.running ? "chip ok" : "chip"}>{c.running ? "Running" : c.configured ? "Paused" : "Not set up"}</span></td>
                  <td className="r">{num(c.agents)}</td><td className="r">{num(c.waiting)}</td><td className="r">{num(c.in_list)}</td>
                  <td>{c.last_pushed_at ? `${when(c.last_pushed_at)} (${num(c.last_pushed_count)})` : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card">
        <div className="row"><h2 className="grow">Team right now</h2><button className="ghost" onClick={() => go("mkt_agents")}>Agent performance →</button></div>
        <RingingNow />
        <div className="scroll">
          <table>
            <thead><tr><th>Agent</th><th>Campaign</th><th>Status</th><th>Customer ringing / on the line</th><th className="r">Dials today</th></tr></thead>
            <tbody>
              {d.live.map((r) => (
                <tr key={r.id}>
                  <td>{r.name}</td>
                  <td>{CAMPAIGN_NAME[r.campaign] || <span className="muted">not assigned</span>}</td>
                  <td><span className={r.state === "available" || r.state === "on_call" || r.state === "ringing" ? "chip ok" : "chip"}>{STATE[r.state]}</span>{r.state === "available" && r.waiting_seconds >= 120 && <span className="chip due" title="Free, and Smartflo has not offered a customer for this long"> waiting {hhmm(r.waiting_seconds)}</span>}</td>
                  <td>{r.application_id ? `${r.customer_name} · ${r.application_id}` : ""}</td>
                  <td className="r">{num(r.dials_today)}</td>
                </tr>
              ))}
              {d.live.length === 0 && <tr><td colSpan="5" className="muted">No Marketing agents yet. The Admin adds them under Users and roles.</td></tr>}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card">
        <h2>Last 14 days</h2>
        <div className="scroll">
          <table>
            <thead><tr><th>Day</th><th className="r">Dials</th><th className="r">Connected</th><th className="r">Spoken to</th><th className="r">Will complete</th><th /></tr></thead>
            <tbody>
              {[...d.trend].reverse().map((x) => (
                <tr key={x.date}>
                  <td>{new Date(x.date).toLocaleDateString("en-IN", { day: "2-digit", month: "short" })}</td>
                  <td className="r">{num(x.dials)}</td><td className="r">{num(x.connected)}</td><td className="r">{num(x.spoken)}</td><td className="r">{num(x.will_complete)}</td>
                  <td className="barcell"><div className="bar-fill" style={{ width: `${(x.dials / max) * 100}%` }} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}

// ---------------------------------------------------------------------------------------------- agents
export function MktAgents() {
  const [period, setPeriod] = useState("today");
  const [d, setD] = useState(null);
  const [open, setOpen] = useState(null);
  const [detail, setDetail] = useState(null);
  const [target, setTarget] = useState(null);
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");
  const load = useCallback(() => api(`/marketing/agents?period=${period}`).then(setD).catch((e) => setError(e.message)), [period]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (!open) { setDetail(null); return; }
    api(`/marketing/agents/${open}?period=${period}`).then(setDetail).catch((e) => setError(e.message));
  }, [open, period]);
  async function saveTarget(e) {
    e.preventDefault();
    try {
      await api(`/marketing/agents/${target.id}/target`, { method: "PUT", body: { dials: Number(target.dials), talks: Number(target.talks) } });
      setTarget(null); load();
    } catch (err) { setError(err.message); }
  }
  async function assign(a, campaign) {
    setError(""); setMsg("");
    if (a.campaign && a.campaign !== campaign && !window.confirm(`Move ${a.name} to ${CAMPAIGN_NAME[campaign]}? If ${a.name} is signed in, they are signed out and must press Go available again.`)) return;
    try {
      const r = await api(`/marketing/agents/${a.id}/campaign`, { method: "PUT", body: { campaign } });
      setMsg(`${a.name} is now on ${CAMPAIGN_NAME[campaign]}.${r.signed_out ? " They were signed out of the old campaign and must go available again." : ""}`);
      load();
    } catch (err) { setError(err.message); }
  }
  if (!d) return error ? <p className="error">{error}</p> : <p className="muted">Loading…</p>;
  return (
    <div className="stack">
      <div className="row"><Period value={period} onChange={setPeriod} /><span className="muted small">{d.period}</span></div>
      {error && <p className="error" role="alert">{error}</p>}
      {msg && <p role="status">{msg}</p>}
      <section className="card scroll">
        <table>
          <thead>
            <tr><th>Agent</th><th>Campaign</th><th>Status</th><th className="r">Dials</th><th className="r">Connected</th><th className="r">Rate</th><th className="r">Talk</th><th className="r">Avg talk</th>
              <th className="r">Spoken to</th><th className="r">Will complete</th><th className="r">Call back</th><th className="r">Available</th><th className="r">Break</th><th /></tr>
          </thead>
          <tbody>
            {d.agents.map((a) => (
              <tr key={a.id} className="click" onClick={() => setOpen(open === a.id ? null : a.id)}>
                <td>{a.name}</td>
                <td onClick={(e) => e.stopPropagation()}>
                  <select value={a.campaign} onChange={(e) => assign(a, e.target.value)} aria-label={`Campaign for ${a.name}`}>
                    {!a.campaign && <option value="">Not assigned</option>}
                    {d.campaigns.map((c) => <option key={c.key} value={c.key}>{CAMPAIGN_NAME[c.key]}</option>)}
                  </select>
                </td>
                <td>{STATE[a.state]}</td>
                <td className="r">{num(a.dials)} <span className="muted small">/ {a.target_dials}</span></td>
                <td className="r">{num(a.connected)}</td><td className="r">{a.connect_rate}%</td>
                <td className="r">{hhmm(a.talk_seconds)}</td><td className="r">{mmss(a.avg_talk)}</td>
                <td className="r">{num(a.spoken)} <span className="muted small">/ {a.target_talks}</span></td><td className="r">{num(a.will_complete)}</td><td className="r">{num(a.call_backs)}</td>
                <td className="r">{hhmm(a.available_seconds)}</td><td className="r">{hhmm(a.break_seconds)}</td>
                <td><button className="ghost" onClick={(e) => { e.stopPropagation(); setTarget({ id: a.id, name: a.name, dials: a.target_dials, talks: a.target_talks }); }}>Targets</button></td>
              </tr>
            ))}
            {d.agents.length === 0 && <tr><td colSpan="14" className="muted">No Marketing agents yet.</td></tr>}
          </tbody>
        </table>
      </section>
      <p className="muted small">An agent works on one campaign at a time. Pick the campaign in the table; an agent with no campaign cannot go available.</p>
      {target && (
        <form className="card" onSubmit={saveTarget}>
          <h2>Daily targets for {target.name}</h2>
          <div className="filters">
            <label>Dials a day<input type="number" min="0" value={target.dials} onChange={(e) => setTarget({ ...target, dials: e.target.value })} /></label>
            <label>Customers spoken to a day<input type="number" min="0" value={target.talks} onChange={(e) => setTarget({ ...target, talks: e.target.value })} /></label>
          </div>
          <div className="row"><button>Save targets</button><button type="button" className="ghost" onClick={() => setTarget(null)}>Cancel</button></div>
          <p className="muted small">Target changes are recorded in the audit log.</p>
        </form>
      )}
      {detail && (
        <section className="card scroll">
          <h2>{detail.agent.name}: calls</h2>
          <CallsTable rows={detail.calls} />
        </section>
      )}
    </div>
  );
}

function CallsTable({ rows }) {
  return (
    <table>
      <thead><tr><th>When</th><th>Agent</th><th>Customer</th><th>Stopped at</th><th>Outcome</th><th className="r">Talk</th><th>Note</th></tr></thead>
      <tbody>
        {rows.map((c) => (
          <tr key={c.id}>
            <td>{when(c.at)}</td><td>{c.agent}</td><td>{c.customer_name} · {c.application_id}</td><td>{c.reason_label}</td>
            <td>{c.outcome_label}{c.callback_at ? <span className="muted small"> · {when(c.callback_at)}</span> : ""}</td><td className="r">{mmss(c.talk_seconds)}</td><td>{c.note}</td>
          </tr>
        ))}
        {rows.length === 0 && <tr><td colSpan="7" className="muted">No calls in this period.</td></tr>}
      </tbody>
    </table>
  );
}

// ---------------------------------------------------------------------------------------------- calling MIS
export function MktCalls() {
  const [f, setF] = useState({ period: "today", agent: "", outcome: "", campaign: "", page: 1 });
  const [d, setD] = useState(null);
  const [agents, setAgents] = useState([]);
  const [error, setError] = useState("");
  useEffect(() => { api("/marketing/agents?period=today").then((x) => setAgents(x.agents)).catch(() => {}); }, []);
  useEffect(() => {
    const q = new URLSearchParams({ period: f.period, page: String(f.page) });
    f.agent && q.set("agent", f.agent);
    f.outcome && q.set("outcome", f.outcome);
    f.campaign && q.set("campaign", f.campaign);
    api(`/marketing/calls?${q}`).then(setD).catch((e) => setError(e.message));
  }, [f]);
  const set = (k, v) => setF({ ...f, [k]: v, page: 1 });
  return (
    <div className="stack">
      <div className="filters">
        <Period value={f.period} onChange={(v) => set("period", v)} />
        <select value={f.campaign} onChange={(e) => set("campaign", e.target.value)} aria-label="Campaign"><option value="">All campaigns</option>{Object.entries(CAMPAIGN_NAME).map(([k, t]) => <option key={k} value={k}>{t}</option>)}</select>
        <select value={f.agent} onChange={(e) => set("agent", e.target.value)} aria-label="Agent"><option value="">All agents</option>{agents.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}</select>
        <select value={f.outcome} onChange={(e) => set("outcome", e.target.value)} aria-label="Outcome">
          <option value="">Any outcome</option>
          {OUTCOMES.map(([k, t]) => <option key={k} value={k}>{t}</option>)}
        </select>
      </div>
      {error && <p className="error">{error}</p>}
      {d && <p className="muted small">{num(d.count)} calls</p>}
      <section className="card scroll">{d ? <CallsTable rows={d.results} /> : <p className="muted">Loading…</p>}</section>
      {d && (d.next || d.previous) && (
        <div className="row">
          <button className="ghost" disabled={!d.previous} onClick={() => setF({ ...f, page: f.page - 1 })}>← Previous</button>
          <button className="ghost" disabled={!d.next} onClick={() => setF({ ...f, page: f.page + 1 })}>Next →</button>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------------------------- abandoned applications
export function MktLeads() {
  const [f, setF] = useState({ q: "", campaign: "", reason: "", called: "", page: 1 });
  const [d, setD] = useState(null);
  const [open, setOpen] = useState(null);
  const [error, setError] = useState("");
  const query = () => {
    const q = new URLSearchParams();
    Object.entries(f).forEach(([k, v]) => v && k !== "page" && q.set(k, v));
    return q;
  };
  useEffect(() => {
    const q = query(); q.set("page", String(f.page));
    api(`/marketing/leads?${q}`).then((x) => { setD(x); setError(""); }).catch((e) => setError(e.message));
  }, [f]); // eslint-disable-line react-hooks/exhaustive-deps
  const set = (k, v) => setF({ ...f, [k]: v, page: 1 });
  return (
    <div className="stack">
      <div className="filters">
        <input placeholder="Customer name or application id" value={f.q} onChange={(e) => set("q", e.target.value)} aria-label="Search" />
        <select value={f.campaign} onChange={(e) => set("campaign", e.target.value)} aria-label="Campaign"><option value="">All campaigns</option>{Object.entries(CAMPAIGN_NAME).map(([k, t]) => <option key={k} value={k}>{t}</option>)}</select>
        <select value={f.reason} onChange={(e) => set("reason", e.target.value)} aria-label="Stopped at"><option value="">Any step</option>{REASONS.map(([k, t]) => <option key={k} value={k}>{t}</option>)}</select>
        <select value={f.called} onChange={(e) => set("called", e.target.value)} aria-label="Marketing calls"><option value="">All</option><option value="today">Called today</option><option value="never">Never called by Marketing</option></select>
        <a className="ghost" href={`/api/marketing/leads/export.csv?${query()}`}>Download CSV (numbers masked)</a>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      <p className="muted small">{d ? `${num(d.count)} abandoned applications` : ""} · furthest in the journey first · copied from the LOS; applications untouched for more than a week, rejected, disbursed or already holding an active loan are left out</p>
      <section className="card scroll">
        <table>
          <thead><tr><th>Customer</th><th>Application</th><th>Mobile</th><th>Campaign</th><th>Stopped at</th><th>Last active</th><th>Last Marketing outcome</th><th className="r">Calls</th></tr></thead>
          <tbody>
            {!d && !error && <tr><td colSpan="8" className="muted">Loading…</td></tr>}
            {d?.results.map((c) => (
              <tr key={c.id} className="click" onClick={() => setOpen(c.id)}>
                <td>{c.name}</td><td>{c.application_id}</td><td>{c.mobile}</td><td>{CAMPAIGN_NAME[c.campaign]}</td><td>{c.reason_label}</td><td>{when(c.last_activity)}</td>
                <td>{c.last_outcome_label}{c.last_called ? <span className="muted small"> · {when(c.last_called)}</span> : ""}</td><td className="r">{c.calls_total}</td>
              </tr>
            ))}
            {d && d.results.length === 0 && <tr><td colSpan="8" className="muted">No applications match.</td></tr>}
          </tbody>
        </table>
      </section>
      {d && (d.next || d.previous) && (
        <div className="row">
          <button className="ghost" disabled={!d.previous} onClick={() => setF({ ...f, page: f.page - 1 })}>← Previous</button>
          <button className="ghost" disabled={!d.next} onClick={() => setF({ ...f, page: f.page + 1 })}>Next →</button>
        </div>
      )}
      {open && <LeadDrawer id={open} onClose={() => setOpen(null)} />}
    </div>
  );
}

function LeadDrawer({ id, onClose }) {
  const [d, setD] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => { api(`/marketing/leads/${id}`).then(setD).catch((e) => setError(e.message)); }, [id]);
  const l = d?.lead;
  return (
    <aside className="card drawer" aria-label="Application">
      <div className="row"><h2 className="grow">{l ? l.name : "Application"}</h2><button className="ghost" onClick={onClose}>Close</button></div>
      {error && <p className="error">{error}</p>}
      {!d && !error && <p className="muted">Loading…</p>}
      {l && (
        <>
          <p className="small">{l.application_id} · {CAMPAIGN_NAME[l.campaign]} · {l.mobile}</p>
          <p>{l.reason_label}. Last active in the LOS {when(l.last_activity)}.{l.in_pool ? "" : " No longer in the calling list."}</p>
          <section><h2>Marketing calls</h2>
            {d.calls.length === 0 && <p className="muted small">No Marketing calls yet.</p>}
            {d.calls.map((x) => <p key={x.id} className="small">{when(x.at)} · {x.agent} · {x.outcome_label}{x.callback_at ? ` (${when(x.callback_at)})` : ""}{x.note ? ` · ${x.note}` : ""}</p>)}
          </section>
        </>
      )}
    </aside>
  );
}

// ---------------------------------------------------------------------------------------------- campaigns
export function MktCampaign({ user }) {
  const [list, setList] = useState(null);
  const [route, setRoute] = useState(null);
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");
  const load = useCallback(() => api("/marketing/campaigns").then(setList).catch((e) => setError(e.message)), []);
  useEffect(() => { load(); }, [load]);
  async function showRoute() {
    try { setRoute(await api("/marketing/campaigns/routing")); } catch (err) { setError(err.message); }
  }
  if (!list) return error ? <p className="error">{error}</p> : <p className="muted">Loading…</p>;
  return (
    <div className="stack">
      {error && <p className="error" role="alert">{error}</p>}
      {msg && <p role="status">{msg}</p>}
      <p className="muted small">
        Each campaign has its own Smartflo list on the 1400 number. Smartflo gives the next customer of a campaign's list to whichever of its agents is free.
        Calling hours {list.window}; at most {list.max_attempts_per_day} attempts a day to a customer.
      </p>
      {!list.enabled && <p className="warn">The dialler is switched off on this server.</p>}
      {list.campaigns.map((c) => <CampaignCard key={c.key} c={c} user={user} onChange={load} setMsg={setMsg} setError={setError} />)}

      <section className="card">
        <div className="row"><h2 className="grow">See how calls are routed</h2><button className="ghost" onClick={showRoute}>Show next five</button></div>
        {!route && <p className="muted small">Shows the next customers of each campaign and which free agents would get them. Nothing is dialled.</p>}
        {route?.campaigns.map((r) => (
          <div key={r.key}>
            <h2>{CAMPAIGN_NAME[r.key]}</h2>
            <p className="small">Free now: {r.free_agents.join(", ") || "nobody"}</p>
            <table>
              <thead><tr><th>Customer</th><th>Application</th><th>Stopped at</th><th>Goes to</th></tr></thead>
              <tbody>
                {r.next.map((n) => <tr key={n.application_id}><td>{n.customer_name}</td><td>{n.application_id}</td><td>{n.reason_label}</td><td>{n.goes_to || <span className="chip">waits: nobody free</span>}</td></tr>)}
                {r.next.length === 0 && <tr><td colSpan="4" className="muted">Nobody left to ring today.</td></tr>}
              </tbody>
            </table>
          </div>
        ))}
      </section>
    </div>
  );
}

function CampaignCard({ c, user, onChange, setMsg, setError }) {
  const [caller, setCaller] = useState(c.caller_id);
  async function put(body, ok) {
    setError(""); setMsg("");
    try { await api(`/marketing/campaigns/${c.key}`, { method: "PUT", body }); setMsg(ok); onChange(); }
    catch (err) { setError(err.message); }
  }
  async function refresh() {
    setError(""); setMsg("");
    try { const r = await api(`/marketing/campaigns/${c.key}/refresh`, { method: "POST" }); setMsg(`${CAMPAIGN_NAME[c.key]}: ${num(r.sent)} of ${num(r.total)} customers were put in the Smartflo list.${r.error ? " " + r.error : ""}`); onChange(); }
    catch (err) { setError(err.message); }
  }
  async function createInSmartflo() {
    setError(""); setMsg("");
    try { const r = await api(`/dialer/smartflo/campaign/${c.dialler_key}`, { method: "POST" }); setMsg(r.steps.join(" ")); onChange(); }
    catch (err) { setError(err.message); }
  }
  return (
    <section className="card">
      <div className="row"><h2 className="grow">{c.label}</h2><span className={c.running ? "chip ok" : "chip"}>{c.running ? "Running" : "Paused"}</span></div>
      {!c.configured && (
        <p className="warn">Not connected to Smartflo yet.{user.role === "admin" ? <> <button className="ghost" onClick={createInSmartflo}>Create it in Smartflo now</button></> : " Ask the Admin to create it."}</p>
      )}
      <div className="row">
        <button onClick={() => put({ active: !c.running }, c.running ? "Campaign paused. Agents stay signed in; no new calls go out." : "Campaign started.")}>{c.running ? "Pause campaign" : "Start campaign"}</button>
        <button className="ghost" onClick={refresh}>Put new customers in the list</button>
      </div>
      <p className="muted small">{num(c.agents)} agents · {num(c.waiting)} customers still to ring today of {num(c.in_list)} abandoned{c.last_pushed_at ? ` · list last filled ${when(c.last_pushed_at)} (${num(c.last_pushed_count)})` : ""}</p>
      <div className="row">
        <label>Caller ID (the 1400 number customers see; used when the campaign is created in Smartflo)
          <input value={caller} inputMode="numeric" onChange={(e) => setCaller(e.target.value.replace(/\D/g, ""))} aria-label={`Caller ID for ${c.label}`} />
        </label>
        <button onClick={() => put({ caller_id: caller }, "Caller ID saved.")}>Save</button>
      </div>
    </section>
  );
}
