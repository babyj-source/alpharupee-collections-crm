// Small helpers shared by the Marketing screens.
export const mmss = (s) => `${Math.floor((s || 0) / 60)}:${String((s || 0) % 60).padStart(2, "0")}`;
export const hhmm = (s) => { const m = Math.round((s || 0) / 60); return m >= 60 ? `${Math.floor(m / 60)} h ${m % 60} m` : `${m} m`; };
export const when = (t) => (t ? new Date(t).toLocaleString("en-IN", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) : "");
export const STATE = { ringing: "Ringing a customer", on_call: "On a call", available: "Available", break: "On a break", idle: "Screen idle", offline: "Offline" };
export const isMarketing = (u) => !!u && (u.role === "mkt_head" || u.role === "mkt_agent");
// The Marketing Head's screens are open to the Admin too (to support the team).
export const isMktHead = (u) => !!u && (u.role === "mkt_head" || u.role === "admin");
// "1.75% per day" / "36% per year"; blank when the LOS has no rate.
export const roiText = (o) => (o && o.roi_rate != null && o.roi_unit ? `${o.roi_rate}% per ${o.roi_unit}` : "");
export const rupees = (n) => (n == null ? "" : `₹${Number(n).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`);
