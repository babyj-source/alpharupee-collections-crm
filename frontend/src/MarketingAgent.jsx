import { useCallback, useEffect, useState } from "react";
import { api, num } from "./api.js";
import { mmss, roiText, rupees, when } from "./marketing.js";

// The Marketing agent's calling screen: go available on the campaign the Marketing Head chose, take whichever customer Smartflo connects, save the outcome.
export default function MarketingAgent() {
  const [status, setStatus] = useState(null);
  const [s, setS] = useState(null);
  const [password, setPassword] = useState("");
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(() => api("/marketing/me/session").then((x) => { setS(x); setError(""); }).catch((e) => setError(e.message)), []);
  useEffect(() => { api("/marketing/me/status").then(setStatus).catch((e) => setError(e.message)); refresh(); }, [refresh]);
  useEffect(() => {
    if (!s?.active) return undefined;
    const t = setInterval(refresh, 4000);
    return () => clearInterval(t);
  }, [s?.active, refresh]);

  async function act(path, body, ok) {
    setBusy(true); setError(""); setNotice("");
    try { const r = await api(`/marketing/me/${path}`, { method: "POST", body }); if (ok) setNotice(typeof ok === "function" ? ok(r) : ok); await refresh(); return r; }
    catch (err) { setError(err.message); } finally { setBusy(false); }
  }
  async function start(e) {
    e.preventDefault();
    const r = await act("start", { smartflo_password: password }, (x) => (x.push?.error ? `You are available. The list could not be filled: ${x.push.error}` : "You are available. Smartflo will ring your phone with the first customer."));
    if (r) setPassword("");
  }

  if (!status) return error ? <p className="error">{error}</p> : <p className="muted">Loading…</p>;

  if (!s?.active) {
    return (
      <div className="stack">
        {error && <p className="error" role="alert">{error}</p>}
        {notice && <p role="status">{notice}</p>}
        <form className="card" onSubmit={start}>
          <h2>Go available</h2>
          {status.campaign
            ? <p className="muted small">Your campaign: {status.campaign.label} · {status.campaign.running ? "running" : "paused by your Marketing Head"} · calling hours {status.window}</p>
            : <p className="warn">Your Marketing Head has not put you on a campaign yet. Ask them.</p>}
          {!status.enabled && <p className="warn">The dialler is switched off on this server.</p>}
          {!status.agent_ready && <p className="warn">Your Smartflo login id is not set up yet. Ask the Admin.</p>}
          {s?.expired && <p className="warn">Your Smartflo session ran out. Go available again.</p>}
          <label>Your Smartflo password<input type="password" autoComplete="off" required value={password} onChange={(e) => setPassword(e.target.value)} /></label>
          <p className="muted small">After you press the button Smartflo calls your phone. Answer it; customers are connected to you one after another.</p>
          <div className="row"><button disabled={busy || !status.campaign?.running || !status.agent_ready}>Go available</button></div>
        </form>
      </div>
    );
  }

  const cur = s.current;
  const st = s.stats;
  const state = s.paused ? `On a break (${s.paused.label})` : s.call ? (s.call.phase === "connected" ? `On a call ${mmss(s.call.seconds)}` : "Ringing the customer") : "Available: waiting for the next customer";
  return (
    <div className="stack">
      {error && <p className="error" role="alert">{error}</p>}
      {s.warning && <p className="warn">{s.warning}</p>}
      {notice && <p role="status">{notice}</p>}
      {!s.campaign.running && <p className="warn">Your Marketing Head has paused the campaign. No new customers will be rung.</p>}

      <section className="card">
        <div className="row">
          <h2 className="grow">{state}</h2>
          {s.paused
            ? <button disabled={busy} onClick={() => act("back", {}, "Back on. Smartflo will ring your next customer.")}>I am back</button>
            : (
              <>
                <select value={reason} onChange={(e) => setReason(e.target.value)} aria-label="Break reason"><option value="">Break reason…</option>{status.break_reasons.map((r) => <option key={r.key} value={r.key}>{r.label}</option>)}</select>
                <button disabled={busy || !reason} onClick={() => { act("break", { reason }, (x) => (x.after_call ? "Break started. Finish this call and save its outcome; no new customer will be rung." : "Break started.")); setReason(""); }}>Take a break</button>
              </>
            )}
          <button className="ghost" disabled={busy} onClick={() => act("stop", {}, "You are signed out of the campaign.")}>Sign out of campaign</button>
        </div>
      </section>

      <div className="kpis">
        <div className="card kpi"><div className="muted small">Dials</div><div className="kpi-value">{num(st.dials)}</div><div className="muted small">target {st.target_dials}</div></div>
        <div className="card kpi"><div className="muted small">Connected</div><div className="kpi-value">{num(st.connected)}</div><div className="muted small">talk {mmss(st.talk_seconds)}</div></div>
        <div className="card kpi"><div className="muted small">Spoken to</div><div className="kpi-value">{num(st.spoken)}</div><div className="muted small">target {st.target_talks}</div></div>
        <div className="card kpi"><div className="muted small">Will complete today</div><div className="kpi-value">{num(st.will_complete)}</div></div>
        <div className="card kpi"><div className="muted small">Call backs</div><div className="kpi-value">{num(st.call_backs)}</div></div>
      </div>

      {cur ? <Customer key={cur.id} cur={cur} awaiting={s.awaiting_outcome} outcomes={status.outcomes} onSaved={(r) => { setNotice(r.released ? "Outcome saved. Smartflo will ring your next customer." : r.warning); refresh(); }} /> : (
        <section className="card"><p className="muted">The next customer opens here by itself when the call connects.</p></section>
      )}

      <section className="card scroll">
        <h2>My calls today</h2>
        <table>
          <thead><tr><th>When</th><th>Customer</th><th>Outcome</th><th>Call back at</th><th className="r">Talk</th></tr></thead>
          <tbody>
            {s.calls.map((c) => <tr key={c.id}><td>{when(c.at)}</td><td>{c.customer_name} · {c.application_id}</td><td>{c.outcome_label}</td><td>{c.callback_at ? when(c.callback_at) : ""}</td><td className="r">{mmss(c.talk_seconds)}</td></tr>)}
            {s.calls.length === 0 && <tr><td colSpan="5" className="muted">No calls yet today.</td></tr>}
          </tbody>
        </table>
      </section>
    </div>
  );
}

function localInput(d) {
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}

// What the agent sees once the call is connected (the same fields as the Push to Deal prototype's screen-pop).
function CallDetails({ cur }) {
  const o = cur.offer || {};
  const dash = "—";
  const rows = [
    ["Segment", cur.segment ? (cur.segment.code ? `${cur.segment.code} · ${cur.segment.name}` : cur.segment.name) : dash],
    ["Priority tier", cur.tier ? <span className={`chip tier ${cur.tier.toLowerCase()}`}>{cur.tier}</span> : dash],
    ["Application ID", cur.application_id],
    ["Customer name", cur.name],
    ["Mobile", cur.mobile_screen || cur.mobile],
    ["Offer amount", o.amount != null ? `${rupees(o.amount)}${o.product ? ` · ${o.product}` : ""}` : dash],
    ["ROI", roiText(o) || dash],
    ["EMI (repayment)", o.repayment != null ? `${rupees(o.repayment)}${o.tenure_days ? ` in ${o.tenure_days} days` : ""}` : dash],
    ["Offer expiry", o.expiry ? when(o.expiry) : dash],
    ["Last LOS event", cur.last_event ? <code>{cur.last_event}</code> : dash],
    ["Abandoned at", cur.abandoned_at ? when(cur.abandoned_at) : dash],
    ["Group / agent", cur.agent ? `${cur.group} · ${cur.agent.number ? `agent ${cur.agent.number}` : "agent"}${cur.agent.name ? ` (${cur.agent.name})` : ""}` : dash],
  ];
  return (
    <dl className="calldetails">
      {rows.map(([k, v]) => (<div key={k} className="cd-row"><dt>{k}</dt><dd>{v}</dd></div>))}
    </dl>
  );
}

function Customer({ cur, awaiting, outcomes, onSaved }) {
  const [f, setF] = useState({ outcome: "", note: "", callback_at: "" });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function save(e) {
    e.preventDefault();
    setBusy(true); setError("");
    const body = { lead: cur.id, outcome: f.outcome, note: f.note };
    if (f.outcome === "call_back") body.callback_at = new Date(f.callback_at).toISOString();
    try { onSaved(await api("/marketing/me/outcome", { method: "POST", body })); setF({ outcome: "", note: "", callback_at: "" }); }
    catch (err) { setError(err.message); } finally { setBusy(false); }
  }
  return (
    <section className="card">
      <div className="row"><h2 className="grow">{cur.name}</h2>{awaiting && <span className="chip due">Outcome owed</span>}</div>
      <CallDetails cur={cur} />
      {cur.history.length > 0 && <p className="muted small">Earlier calls: {cur.history.map((h) => `${when(h.at)} ${h.outcome_label}${h.note ? ` (${h.note})` : ""}`).join(" · ")}</p>}
      <form onSubmit={save}>
        <div className="filters">
          <select required value={f.outcome} onChange={(e) => setF({ ...f, outcome: e.target.value })} aria-label="Outcome"><option value="">Outcome…</option>{outcomes.map((o) => <option key={o.key} value={o.key}>{o.label}</option>)}</select>
          {f.outcome === "call_back" && (
            <input type="datetime-local" required min={localInput(new Date())} value={f.callback_at} onChange={(e) => setF({ ...f, callback_at: e.target.value })} aria-label="Call back at" />
          )}
          <input placeholder={f.outcome === "needs_help" ? "What help does the customer need?" : "Note (optional)"} required={f.outcome === "needs_help"} maxLength={300} value={f.note} onChange={(e) => setF({ ...f, note: e.target.value })} aria-label="Note" />
          <button disabled={busy || !f.outcome}>Save outcome</button>
        </div>
        {error && <p className="error" role="alert">{error}</p>}
      </form>
    </section>
  );
}
