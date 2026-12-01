import { useCallback, useEffect, useState } from "react";
import { api, inr, num } from "./api.js";
import { STATE, hhmm, mmss, when } from "./marketing.js";

const PERIODS = [["today", "Today"], ["week", "Last 7 days"], ["month", "This month"]];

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
        <Kpi label="Promises to pay" value={num(t.promises)} sub={inr(t.promise_amount)} />
        <Kpi label="Payment links sent" value={num(t.links)} sub={`${t.link_to_paid}% paid`} />
        <Kpi label="Recovered" value={inr(t.recovered)} sub="paid within 3 days of a call or link" />
      </div>

      <section className="card">
        <div className="row"><h2 className="grow">Team right now</h2><button className="ghost" onClick={() => go("mkt_agents")}>Agent performance →</button></div>
        <p className="muted small">
          Campaign {d.campaign.running ? "running" : "paused"} · {num(d.campaign.waiting)} customers still to ring today
          {d.campaign.caller_id ? ` · caller ID ${d.campaign.caller_id}` : ""}
        </p>
        <div className="scroll">
          <table>
            <thead><tr><th>Agent</th><th>Status</th><th>Customer on the line</th><th className="r">Dials today</th></tr></thead>
            <tbody>
              {d.live.map((r) => (
                <tr key={r.id}>
                  <td>{r.name}</td>
                  <td><span className={r.state === "available" || r.state === "on_call" ? "chip ok" : "chip"}>{STATE[r.state]}</span></td>
                  <td>{r.account_id ? `${r.account_id} · ${r.borrower_name}` : ""}</td>
                  <td className="r">{num(r.dials_today)}</td>
                </tr>
              ))}
              {d.live.length === 0 && <tr><td colSpan="4" className="muted">No Marketing agents yet. The Admin adds them under Users and roles.</td></tr>}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card">
        <h2>Last 14 days</h2>
        <div className="scroll">
          <table>
            <thead><tr><th>Day</th><th className="r">Dials</th><th className="r">Connected</th><th className="r">Promises</th><th className="r">Links</th><th className="r">Recovered</th><th /></tr></thead>
            <tbody>
              {[...d.trend].reverse().map((x) => (
                <tr key={x.date}>
                  <td>{new Date(x.date).toLocaleDateString("en-IN", { day: "2-digit", month: "short" })}</td>
                  <td className="r">{num(x.dials)}</td><td className="r">{num(x.connected)}</td><td className="r">{num(x.promises)}</td><td className="r">{num(x.links)}</td><td className="r">{inr(x.recovered)}</td>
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
      await api(`/marketing/agents/${target.id}/target`, { method: "PUT", body: { dials: Number(target.dials), recovered: target.recovered } });
      setTarget(null); load();
    } catch (err) { setError(err.message); }
  }
  if (!d) return error ? <p className="error">{error}</p> : <p className="muted">Loading…</p>;
  return (
    <div className="stack">
      <div className="row"><Period value={period} onChange={setPeriod} /><span className="muted small">{d.period}</span></div>
      {error && <p className="error" role="alert">{error}</p>}
      <section className="card scroll">
        <table>
          <thead>
            <tr><th>Agent</th><th>Status</th><th className="r">Dials</th><th className="r">Connected</th><th className="r">Rate</th><th className="r">Talk</th><th className="r">Avg talk</th>
              <th className="r">Promises</th><th className="r">Links</th><th className="r">Recovered</th><th className="r">Available</th><th className="r">Break</th><th /></tr>
          </thead>
          <tbody>
            {d.agents.map((a) => (
              <tr key={a.id} className="click" onClick={() => setOpen(open === a.id ? null : a.id)}>
                <td>{a.name}</td><td>{STATE[a.state]}</td>
                <td className="r">{num(a.dials)} <span className="muted small">/ {a.target_dials}</span></td>
                <td className="r">{num(a.connected)}</td><td className="r">{a.connect_rate}%</td>
                <td className="r">{hhmm(a.talk_seconds)}</td><td className="r">{mmss(a.avg_talk)}</td>
                <td className="r">{num(a.promises)}</td><td className="r">{num(a.links)}</td>
                <td className="r">{inr(a.recovered)} <span className="muted small">/ {inr(a.target_recovered)}</span></td>
                <td className="r">{hhmm(a.available_seconds)}</td><td className="r">{hhmm(a.break_seconds)}</td>
                <td><button className="ghost" onClick={(e) => { e.stopPropagation(); setTarget({ id: a.id, name: a.name, dials: a.target_dials, recovered: a.target_recovered }); }}>Targets</button></td>
              </tr>
            ))}
            {d.agents.length === 0 && <tr><td colSpan="13" className="muted">No Marketing agents yet.</td></tr>}
          </tbody>
        </table>
      </section>
      {target && (
        <form className="card" onSubmit={saveTarget}>
          <h2>Daily targets for {target.name}</h2>
          <div className="filters">
            <label>Dials a day<input type="number" min="0" value={target.dials} onChange={(e) => setTarget({ ...target, dials: e.target.value })} /></label>
            <label>Recovered a day (₹)<input type="number" min="0" value={target.recovered} onChange={(e) => setTarget({ ...target, recovered: e.target.value })} /></label>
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
      <thead><tr><th>When</th><th>Agent</th><th>Account</th><th>Outcome</th><th>Promise</th><th className="r">Talk</th><th>Note</th></tr></thead>
      <tbody>
        {rows.map((c) => (
          <tr key={c.id}>
            <td>{when(c.at)}</td><td>{c.agent}</td><td>{c.account_id} · {c.borrower_name}</td><td>{c.outcome_label}</td>
            <td>{c.promise_date ? `${c.promise_date} · ${inr(c.promise_amount)}` : ""}</td><td className="r">{mmss(c.talk_seconds)}</td><td>{c.note}</td>
          </tr>
        ))}
        {rows.length === 0 && <tr><td colSpan="7" className="muted">No calls in this period.</td></tr>}
      </tbody>
    </table>
  );
}

// ---------------------------------------------------------------------------------------------- calling MIS
export function MktCalls() {
  const [f, setF] = useState({ period: "today", agent: "", outcome: "", page: 1 });
  const [d, setD] = useState(null);
  const [agents, setAgents] = useState([]);
  const [error, setError] = useState("");
  useEffect(() => { api("/marketing/agents?period=today").then((x) => setAgents(x.agents)).catch(() => {}); }, []);
  useEffect(() => {
    const q = new URLSearchParams({ period: f.period, page: String(f.page) });
    f.agent && q.set("agent", f.agent);
    f.outcome && q.set("outcome", f.outcome);
    api(`/marketing/calls?${q}`).then(setD).catch((e) => setError(e.message));
  }, [f]);
  const set = (k, v) => setF({ ...f, [k]: v, page: 1 });
  return (
    <div className="stack">
      <div className="filters">
        <Period value={f.period} onChange={(v) => set("period", v)} />
        <select value={f.agent} onChange={(e) => set("agent", e.target.value)} aria-label="Agent"><option value="">All agents</option>{agents.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}</select>
        <select value={f.outcome} onChange={(e) => set("outcome", e.target.value)} aria-label="Outcome">
          <option value="">Any outcome</option>
          {[["promise", "Promise to pay"], ["paid_today", "Paid / paying now"], ["link_requested", "Asked for the link"], ["call_back", "Call back later"], ["refuses", "Refuses to pay"], ["dispute", "Dispute"], ["wrong_number", "Wrong number"], ["not_interested", "Not interested"], ["no_answer", "No answer"]].map(([k, t]) => <option key={k} value={k}>{t}</option>)}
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

// ---------------------------------------------------------------------------------------------- overdue customers
export function MktCustomers() {
  const [f, setF] = useState({ q: "", dpd_min: "", dpd_max: "", min_overdue: "", called: "", page: 1 });
  const [d, setD] = useState(null);
  const [picked, setPicked] = useState({});
  const [open, setOpen] = useState(null);
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");
  const query = (extra = {}) => {
    const q = new URLSearchParams();
    Object.entries({ ...f, ...extra }).forEach(([k, v]) => v && k !== "page" && q.set(k, v));
    return q;
  };
  useEffect(() => {
    const q = query(); q.set("page", String(f.page));
    api(`/marketing/customers?${q}`).then((x) => { setD(x); setError(""); }).catch((e) => setError(e.message));
  }, [f]); // eslint-disable-line react-hooks/exhaustive-deps
  const set = (k, v) => setF({ ...f, [k]: v, page: 1 });
  const ids = Object.keys(picked).filter((k) => picked[k]).map(Number);

  async function bulk(channel) {
    setError(""); setMsg("");
    if (!window.confirm(`Send the ${channel === "sms" ? "SMS" : "WhatsApp"} payment link to ${ids.length} customer(s)?`)) return;
    try {
      const r = await api("/marketing/messages/bulk", { method: "POST", body: { channel, loan_ids: ids } });
      setMsg(`${r.sent} sent${r.refused_count ? `, ${r.refused_count} not sent` : ""}${r.failed ? `, ${r.failed} failed at the provider` : ""}.${r.refused[0] ? ` For example: ${r.refused[0].account_id}: ${r.refused[0].reason}` : ""}`);
      setPicked({});
    } catch (err) { setError(err.message); }
  }
  return (
    <div className="stack">
      <div className="filters">
        <input placeholder="Account or customer name" value={f.q} onChange={(e) => set("q", e.target.value)} aria-label="Search" />
        <input type="number" placeholder="DPD from" value={f.dpd_min} onChange={(e) => set("dpd_min", e.target.value)} aria-label="DPD from" style={{ maxWidth: 110 }} />
        <input type="number" placeholder="DPD to" value={f.dpd_max} onChange={(e) => set("dpd_max", e.target.value)} aria-label="DPD to" style={{ maxWidth: 110 }} />
        <input type="number" placeholder="Overdue ≥ ₹" value={f.min_overdue} onChange={(e) => set("min_overdue", e.target.value)} aria-label="Minimum overdue" style={{ maxWidth: 140 }} />
        <select value={f.called} onChange={(e) => set("called", e.target.value)} aria-label="Marketing calls"><option value="">All customers</option><option value="today">Called today</option><option value="never">Never called by Marketing</option></select>
        <a className="ghost" href={`/api/marketing/customers/export.csv?${query()}`}>Download CSV (numbers masked)</a>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {msg && <p role="status">{msg}</p>}
      <div className="row">
        <span className="muted small">{d ? `${num(d.count)} overdue customers` : ""}{ids.length ? ` · ${ids.length} selected` : ""}</span>
        <span className="grow" />
        <button disabled={!ids.length || ids.length > 200} onClick={() => bulk("sms")}>Send SMS link</button>
        <button disabled={!ids.length || ids.length > 200} onClick={() => bulk("whatsapp")}>Send WhatsApp link</button>
      </div>
      <section className="card scroll">
        <table>
          <thead><tr><th /><th>Account</th><th>Customer</th><th>Mobile</th><th className="r">DPD</th><th className="r">Overdue</th><th>Last Marketing outcome</th><th className="r">Calls</th></tr></thead>
          <tbody>
            {!d && !error && <tr><td colSpan="8" className="muted">Loading…</td></tr>}
            {d?.results.map((c) => (
              <tr key={c.id} className="click" onClick={() => setOpen(c.id)}>
                <td onClick={(e) => e.stopPropagation()}><input type="checkbox" checked={!!picked[c.id]} onChange={(e) => setPicked({ ...picked, [c.id]: e.target.checked })} aria-label={`Select ${c.account_id}`} /></td>
                <td>{c.account_id}</td><td>{c.borrower_name}</td><td>{c.mobile}</td><td className="r">{c.dpd}</td><td className="r">{inr(c.overdue_amount)}</td>
                <td>{c.last_outcome_label}{c.last_called ? <span className="muted small"> · {when(c.last_called)}</span> : ""}</td><td className="r">{c.calls_total}</td>
              </tr>
            ))}
            {d && d.results.length === 0 && <tr><td colSpan="8" className="muted">No customers match.</td></tr>}
          </tbody>
        </table>
      </section>
      {d && (d.next || d.previous) && (
        <div className="row">
          <button className="ghost" disabled={!d.previous} onClick={() => setF({ ...f, page: f.page - 1 })}>← Previous</button>
          <button className="ghost" disabled={!d.next} onClick={() => setF({ ...f, page: f.page + 1 })}>Next →</button>
        </div>
      )}
      {open && <CustomerDrawer id={open} onClose={() => setOpen(null)} />}
    </div>
  );
}

function CustomerDrawer({ id, onClose }) {
  const [d, setD] = useState(null);
  const [number, setNumber] = useState("");
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const load = useCallback(() => api(`/marketing/customers/${id}`).then(setD).catch((e) => setError(e.message)), [id]);
  useEffect(() => { load(); }, [load]);
  async function reveal() {
    try { const r = await api(`/loans/${id}/mobile`, { method: "POST", body: { which: "borrower" } }); setNumber(r.mobile); }
    catch (err) { setError(err.message); }
  }
  async function send(channel) {
    setError(""); setNote("");
    try {
      const r = await api("/marketing/messages/bulk", { method: "POST", body: { channel, loan_ids: [id] } });
      setNote(r.sent ? "Sent." : r.refused[0]?.reason || "Not sent.");
      load();
    } catch (err) { setError(err.message); }
  }
  const c = d?.customer;
  return (
    <aside className="card drawer" aria-label="Customer">
      <div className="row"><h2 className="grow">{c ? c.borrower_name : "Customer"}</h2><button className="ghost" onClick={onClose}>Close</button></div>
      {error && <p className="error">{error}</p>}
      {!d && !error && <p className="muted">Loading…</p>}
      {c && (
        <>
          <p className="small">{c.account_id} · {c.product_code} · {c.dpd} days past due</p>
          <p>Overdue <strong>{inr(c.overdue_amount)}</strong> · outstanding {inr(c.outstanding)} · closure {inr(c.closure_amount)}</p>
          <div className="row">
            <span>{number || c.mobile}</span>
            {!number && <button className="ghost" onClick={reveal}>Show number (logged)</button>}
          </div>
          <div className="row"><button onClick={() => send("sms")}>Send SMS link</button><button onClick={() => send("whatsapp")}>Send WhatsApp link</button></div>
          {note && <p role="status" className="small">{note}</p>}
          <section><h2>Marketing calls</h2>
            {d.calls.length === 0 && <p className="muted small">No Marketing calls yet.</p>}
            {d.calls.map((x) => <p key={x.id} className="small">{when(x.at)} · {x.agent} · {x.outcome_label}{x.promise_date ? ` · promised ${inr(x.promise_amount)} by ${x.promise_date}` : ""}</p>)}
          </section>
          <section><h2>Messages</h2>
            {d.messages.length === 0 && <p className="muted small">None yet.</p>}
            {d.messages.map((x, i) => <p key={i} className="small">{when(x.at)} · {x.channel === "sms" ? "SMS" : "WhatsApp"} · {x.by} ({x.team}) · {x.state}</p>)}
          </section>
          <section><h2>Payment links</h2>
            {d.payment_links.length === 0 && <p className="muted small">None yet.</p>}
            {d.payment_links.map((x) => <p key={x.id} className="small">{when(x.created_at)} · {inr(x.amount)} · {x.state}{x.paid_at ? ` ${when(x.paid_at)}` : ""}</p>)}
          </section>
        </>
      )}
    </aside>
  );
}

// ---------------------------------------------------------------------------------------------- campaign
export function MktCampaign({ user }) {
  const [c, setC] = useState(null);
  const [rules, setRules] = useState(null);
  const [caller, setCaller] = useState("");
  const [route, setRoute] = useState(null);
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");
  const load = useCallback(() => api("/marketing/campaign").then((x) => { setC(x); setRules(x.rules); setCaller(x.caller_id); }).catch((e) => setError(e.message)), []);
  useEffect(() => { load(); }, [load]);
  async function put(body, ok) {
    setError(""); setMsg("");
    try { const x = await api("/marketing/campaign", { method: "PUT", body }); setC(x); setRules(x.rules); setCaller(x.caller_id); setMsg(ok); }
    catch (err) { setError(err.message); }
  }
  async function refresh() {
    setError(""); setMsg("");
    try { const r = await api("/marketing/campaign/refresh", { method: "POST" }); setMsg(`${num(r.sent)} of ${num(r.total)} new customers were put in the Smartflo list.${r.error ? " " + r.error : ""}`); setC(r.campaign); }
    catch (err) { setError(err.message); }
  }
  async function createInSmartflo() {
    setError(""); setMsg("");
    try { const r = await api("/dialer/smartflo/campaign/marketing", { method: "POST" }); setMsg(r.steps.join(" ")); load(); }
    catch (err) { setError(err.message); }
  }
  async function showRoute() {
    try { setRoute(await api("/marketing/campaign/routing")); } catch (err) { setError(err.message); }
  }
  if (!c) return error ? <p className="error">{error}</p> : <p className="muted">Loading…</p>;
  return (
    <div className="stack">
      {error && <p className="error" role="alert">{error}</p>}
      {msg && <p role="status">{msg}</p>}
      <section className="card">
        <div className="row"><h2 className="grow">{c.label}</h2><span className={c.running ? "chip ok" : "chip"}>{c.running ? "Running" : "Paused"}</span></div>
        <p className="muted small">One campaign, one shared list. Smartflo gives the next customer to whichever agent is free. Calling hours {c.window}; at most {c.max_attempts_per_day} attempts a day to a customer across Collections and Marketing together.</p>
        {!c.enabled && <p className="warn">The dialler is switched off on this server.</p>}
        {!c.configured && (
          <p className="warn">Not connected to Smartflo yet.{user.role === "admin" ? <> <button className="ghost" onClick={createInSmartflo}>Create it in Smartflo now</button></> : " Ask the Admin to create it."}</p>
        )}
        <div className="row">
          <button onClick={() => put({ active: !c.running }, c.running ? "Campaign paused. Agents stay signed in; no new calls go out." : "Campaign started.")}>{c.running ? "Pause campaign" : "Start campaign"}</button>
          <button className="ghost" onClick={refresh}>Put new customers in the list</button>
        </div>
        <p className="muted small">{num(c.waiting)} customers still to ring today{c.last_pushed_at ? ` · list last filled ${when(c.last_pushed_at)} (${num(c.last_pushed_count)})` : ""}</p>
      </section>

      <section className="card">
        <h2>Who is in the list</h2>
        <div className="filters">
          <label>Days past due from<input type="number" min="0" value={rules.dpd_min} onChange={(e) => setRules({ ...rules, dpd_min: e.target.value })} /></label>
          <label>to (empty = no limit)<input type="number" min="0" value={rules.dpd_max ?? ""} onChange={(e) => setRules({ ...rules, dpd_max: e.target.value })} /></label>
          <label>Overdue at least (₹)<input type="number" min="0" value={rules.min_overdue} onChange={(e) => setRules({ ...rules, min_overdue: e.target.value })} /></label>
          <label>Product code (optional)<input value={rules.product_code} onChange={(e) => setRules({ ...rules, product_code: e.target.value })} /></label>
        </div>
        <label className="row"><input type="checkbox" checked={!!rules.hold_promises} onChange={(e) => setRules({ ...rules, hold_promises: e.target.checked })} />Leave out customers with a Collections promise still to come</label>
        <label className="row"><input type="checkbox" checked={!!rules.hold_callbacks} onChange={(e) => setRules({ ...rules, hold_callbacks: e.target.checked })} />Leave out customers with a Collections call-back still to come</label>
        <div className="row"><button onClick={() => put({ rules }, "Rules saved.")}>Save rules</button></div>
      </section>

      <section className="card">
        <h2>Caller ID</h2>
        <p className="muted small">The number customers see (the 1400 series). Used when the campaign is created in Smartflo; changing it later is done in Smartflo as well.</p>
        <div className="row"><input value={caller} inputMode="numeric" onChange={(e) => setCaller(e.target.value.replace(/\D/g, ""))} aria-label="Caller ID" /><button onClick={() => put({ caller_id: caller }, "Caller ID saved.")}>Save</button></div>
      </section>

      <section className="card">
        <div className="row"><h2 className="grow">See how calls are routed</h2><button className="ghost" onClick={showRoute}>Show next five</button></div>
        {!route && <p className="muted small">Shows the next customers in the list and which free agents would get them. Nothing is dialled.</p>}
        {route && (
          <>
            <p className="small">Free now: {route.free_agents.join(", ") || "nobody"}</p>
            <table>
              <thead><tr><th>Account</th><th>Customer</th><th className="r">DPD</th><th>Goes to</th></tr></thead>
              <tbody>{route.next.map((r) => <tr key={r.account_id}><td>{r.account_id}</td><td>{r.borrower_name}</td><td className="r">{r.dpd}</td><td>{r.goes_to || <span className="chip">waits: nobody free</span>}</td></tr>)}</tbody>
            </table>
          </>
        )}
      </section>
    </div>
  );
}
