import { useCallback, useEffect, useState } from "react";
import { api, inr, num } from "./api.js";
import { mmss, when } from "./marketing.js";

// The Marketing agent's calling screen: go available, take whichever customer Smartflo connects, save the outcome, send the payment link.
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
          <p className="muted small">Campaign: {status.campaign.label} · {status.campaign.running ? "running" : "paused by your Marketing Head"} · calling hours {status.window}</p>
          {!status.enabled && <p className="warn">The dialler is switched off on this server.</p>}
          {!status.agent_ready && <p className="warn">Your Smartflo login id is not set up yet. Ask the Admin.</p>}
          {s?.expired && <p className="warn">Your Smartflo session ran out. Go available again.</p>}
          <label>Your Smartflo password<input type="password" autoComplete="off" required value={password} onChange={(e) => setPassword(e.target.value)} /></label>
          <p className="muted small">After you press the button Smartflo calls your phone. Answer it; customers are connected to you one after another.</p>
          <div className="row"><button disabled={busy || !status.campaign.running || !status.agent_ready}>Go available</button></div>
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
        <div className="card kpi"><div className="muted small">Promises</div><div className="kpi-value">{num(st.promises)}</div></div>
        <div className="card kpi"><div className="muted small">Links sent</div><div className="kpi-value">{num(st.links)}</div></div>
        <div className="card kpi"><div className="muted small">Recovered</div><div className="kpi-value">{inr(st.recovered)}</div><div className="muted small">target {inr(st.target_recovered)}</div></div>
      </div>

      {cur ? <Customer key={cur.id} cur={cur} awaiting={s.awaiting_outcome} outcomes={status.outcomes} onSaved={(r) => { setNotice(r.released ? "Outcome saved. Smartflo will ring your next customer." : r.warning); refresh(); }} /> : (
        <section className="card"><p className="muted">The next customer opens here by itself when the call connects.</p></section>
      )}

      <section className="card scroll">
        <h2>My calls today</h2>
        <table>
          <thead><tr><th>When</th><th>Account</th><th>Outcome</th><th>Promise</th><th className="r">Talk</th></tr></thead>
          <tbody>
            {s.calls.map((c) => <tr key={c.id}><td>{when(c.at)}</td><td>{c.account_id} · {c.borrower_name}</td><td>{c.outcome_label}</td><td>{c.promise_date ? `${c.promise_date} · ${inr(c.promise_amount)}` : ""}</td><td className="r">{mmss(c.talk_seconds)}</td></tr>)}
            {s.calls.length === 0 && <tr><td colSpan="5" className="muted">No calls yet today.</td></tr>}
          </tbody>
        </table>
      </section>
    </div>
  );
}

function Customer({ cur, awaiting, outcomes, onSaved }) {
  const [f, setF] = useState({ outcome: "", note: "", promise_date: "", promise_amount: "" });
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  async function save(e) {
    e.preventDefault();
    setBusy(true); setError("");
    const body = { loan: cur.id, outcome: f.outcome, note: f.note };
    if (f.outcome === "promise") { body.promise_date = f.promise_date; body.promise_amount = f.promise_amount; }
    try { onSaved(await api("/marketing/me/outcome", { method: "POST", body })); setF({ outcome: "", note: "", promise_date: "", promise_amount: "" }); }
    catch (err) { setError(err.message); } finally { setBusy(false); }
  }
  async function send(channel) {
    setError(""); setNote("");
    try {
      await api(channel === "sms" ? "/messaging/sms" : "/messaging/whatsapp/send", { method: "POST", body: { loan: cur.id } });
      setNote(channel === "sms" ? "SMS payment link sent." : "WhatsApp payment link sent.");
    } catch (err) { setError(err.message); }
  }
  return (
    <section className="card">
      <div className="row"><h2 className="grow">{cur.borrower_name}</h2>{awaiting && <span className="chip due">Outcome owed</span>}</div>
      <p className="small">{cur.account_id} · {cur.product_code} · {cur.dpd} days past due · {cur.mobile}</p>
      <p>Overdue <strong>{inr(cur.overdue_amount)}</strong> · outstanding {inr(cur.outstanding)} · closure amount {inr(cur.closure_amount)}{cur.closure_as_on ? ` (as on ${cur.closure_as_on})` : ""}</p>
      {cur.oldest_due_date && <p className="muted small">Oldest due date {cur.oldest_due_date}{cur.last_repayment_date ? ` · last payment ${cur.last_repayment_date}` : ""}</p>}
      <div className="row"><button type="button" onClick={() => send("sms")}>Send SMS link</button><button type="button" onClick={() => send("whatsapp")}>Send WhatsApp link</button></div>
      {note && <p role="status" className="small">{note}</p>}
      {cur.history.length > 0 && <p className="muted small">Earlier: {cur.history.map((h) => `${when(h.at)} ${h.outcome_label}`).join(" · ")}</p>}
      <form onSubmit={save}>
        <div className="filters">
          <select required value={f.outcome} onChange={(e) => setF({ ...f, outcome: e.target.value })} aria-label="Outcome"><option value="">Outcome…</option>{outcomes.map((o) => <option key={o.key} value={o.key}>{o.label}</option>)}</select>
          {f.outcome === "promise" && (
            <>
              <input type="date" required value={f.promise_date} onChange={(e) => setF({ ...f, promise_date: e.target.value })} aria-label="Promise date" />
              <input type="number" min="1" required placeholder="Promised amount ₹" value={f.promise_amount} onChange={(e) => setF({ ...f, promise_amount: e.target.value })} aria-label="Promised amount" />
            </>
          )}
          <input placeholder="Note (optional)" maxLength={300} value={f.note} onChange={(e) => setF({ ...f, note: e.target.value })} aria-label="Note" />
          <button disabled={busy || !f.outcome}>Save outcome</button>
        </div>
        {error && <p className="error" role="alert">{error}</p>}
      </form>
    </section>
  );
}
