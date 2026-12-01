import { useEffect, useState } from "react";
import { api, isHead } from "./api.js";
import Login from "./Login.jsx";
import Dashboard from "./Dashboard.jsx";
import Loans from "./Loans.jsx";
import Logo from "./Logo.jsx";
import Ptps from "./Ptps.jsx";
import Callbacks from "./Callbacks.jsx";
import Allocation from "./Allocation.jsx";
import Priority from "./Priority.jsx";
import Mis from "./Mis.jsx";
import Users from "./Users.jsx";
import ChangePassword from "./ChangePassword.jsx";
import Dialer from "./Dialer.jsx";
import Campaigns from "./Campaigns.jsx";
import Chats from "./Chats.jsx";
import Payments from "./Payments.jsx";
import Performance from "./Performance.jsx";
import CallLog from "./CallLog.jsx";
import Messages from "./Messages.jsx";
import Audit from "./Audit.jsx";
import Weights from "./Weights.jsx";
import Script from "./Script.jsx";
import MarketingAgent from "./MarketingAgent.jsx";
import { MktAgents, MktCalls, MktCampaign, MktCustomers, MktOverview } from "./MarketingHead.jsx";
import { isMarketing } from "./marketing.js";

export default function App() {
  const [user, setUser] = useState(undefined); // undefined = still checking
  const [tab, setTab] = useState("dashboard");
  const [menuOpen, setMenuOpen] = useState(false); // only used on narrow screens

  useEffect(() => {
    api("/auth/csrf")
      .then(() => api("/auth/me"))
      .then((d) => setUser(d.user))
      .catch(() => setUser(null));
  }, []);

  if (user === undefined) return <div className="center muted">Loading…</div>;
  if (user === null) return <Login onDone={setUser} />;
  if (user.must_change_password) {
    return <ChangePassword user={user} onDone={setUser} onLogout={() => api("/auth/logout", { method: "POST" }).finally(() => setUser(null))} />;
  }

  const logout = async () => {
    try {
      await api("/auth/logout", { method: "POST" });
    } finally {
      setUser(null);
    }
  };
  const head = isHead(user);
  const mkt = isMarketing(user);
  const tabs = user.role === "mkt_head"
    ? [["mkt_overview", "Dashboard"], ["mkt_agents", "Agents and performance"], ["mkt_calls", "Calling MIS"], ["mkt_customers", "Overdue customers"], ["mkt_campaign", "Campaign"]]
    : user.role === "mkt_agent"
    ? [["mkt_dialer", "Calling"]]
    : head
    ? [["dashboard", "Dashboard"], ["priority", "Priority list"], ["loans", "All accounts"], ["callbacks", "Call-backs"], ["chats", "WhatsApp chats"], ["payments", "Payments"], ["ptps", "Promises"], ["allocation", "Allocation"], ["campaigns", "Campaigns"], ["scorecard", "Agent scorecard"], ["calllog", "Call log"], ["messages", "Messages"], ["mis", "MIS"], ["script", "Call script"],
       ...(user.role === "admin" ? [["mkt_overview", "Marketing dashboard"], ["mkt_campaign", "Marketing campaign"], ["users", "Users and roles"], ["audit", "Audit log"], ["weights", "Priority points"]] : [])]
    : [["dashboard", "My summary"], ["priority", "Priority list"], ["dialer", "Campaigns"], ["loans", "My worklist"], ["customers", "My customers"], ["callbacks", "Call-backs"], ["chats", "WhatsApp chats"], ["payments", "Payments"], ["ptps", "Promises"], ["myperf", "My performance"], ["script", "Call script"]];

  const effectiveTab = mkt && !tab.startsWith("mkt_") ? (user.role === "mkt_head" ? "mkt_overview" : "mkt_dialer") : tab;
  const pick = (id) => { setTab(id); setMenuOpen(false); };

  return (
    <div className="shell">
      <aside className={menuOpen ? "side open" : "side"}>
        <div className="side-head">
          <div>
            <Logo height={30} />
            <strong className="product">CRM</strong>
          </div>
          <button className="menu-btn ghost" aria-label="Menu" aria-expanded={menuOpen} onClick={() => setMenuOpen(!menuOpen)}>
            {menuOpen ? "Close" : "Menu"}
          </button>
        </div>
        <nav aria-label="Main">
          {tabs.map(([id, text]) => (
            <button key={id} className={tab === id ? "nav-item on" : "nav-item"} aria-current={tab === id ? "page" : undefined} onClick={() => pick(id)}>
              <Icon name={id} />
              {text}
            </button>
          ))}
        </nav>
        <div className="side-foot">
          <div>
            <strong>{user.name}</strong>
            <div className="muted small">{{ admin: "Admin", head: "Head", mkt_head: "Marketing Head", mkt_agent: "Marketing Agent" }[user.role] || "Agent"}</div>
          </div>
          <button className="ghost" onClick={logout}>Sign out</button>
        </div>
      </aside>
      <main>
        {effectiveTab === "mkt_overview" && <MktOverview go={pick} />}
        {effectiveTab === "mkt_agents" && <MktAgents />}
        {effectiveTab === "mkt_calls" && <MktCalls />}
        {effectiveTab === "mkt_customers" && <MktCustomers />}
        {effectiveTab === "mkt_campaign" && <MktCampaign user={user} />}
        {effectiveTab === "mkt_dialer" && <MarketingAgent />}
        {!mkt && tab === "dashboard" && <Dashboard user={user} />}
        {!mkt && tab === "loans" && <Loans user={user} />}
        {!mkt && tab === "customers" && <Loans user={user} mode="customers" />}
        {!mkt && tab === "callbacks" && <Callbacks user={user} />}
        {!mkt && tab === "chats" && <Chats user={user} />}
        {!mkt && tab === "payments" && <Payments user={user} />}
        {!mkt && tab === "ptps" && <Ptps user={user} />}
        {!mkt && tab === "priority" && <Priority user={user} />}
        {!mkt && tab === "allocation" && head && <Allocation />}
        {!mkt && tab === "mis" && head && <Mis />}
        {!mkt && tab === "campaigns" && head && <Campaigns user={user} />}
        {!mkt && tab === "dialer" && !head && <Dialer />}
        {!mkt && tab === "scorecard" && head && <Performance />}
        {!mkt && tab === "myperf" && !head && <Performance mine />}
        {!mkt && tab === "calllog" && head && <CallLog />}
        {!mkt && tab === "messages" && head && <Messages user={user} />}
        {!mkt && tab === "script" && <Script user={user} />}
        {!mkt && tab === "audit" && user.role === "admin" && <Audit />}
        {!mkt && tab === "weights" && user.role === "admin" && <Weights />}
        {!mkt && tab === "users" && user.role === "admin" && <Users me={user} />}
      </main>
    </div>
  );
}

// Small line icons (feather-style paths) for the menu.
const ICONS = {
  dashboard: <><rect x="3" y="3" width="7" height="7" /><rect x="14" y="3" width="7" height="7" /><rect x="14" y="14" width="7" height="7" /><rect x="3" y="14" width="7" height="7" /></>,
  loans: <><line x1="8" y1="6" x2="21" y2="6" /><line x1="8" y1="12" x2="21" y2="12" /><line x1="8" y1="18" x2="21" y2="18" /><circle cx="3.5" cy="6" r="1" /><circle cx="3.5" cy="12" r="1" /><circle cx="3.5" cy="18" r="1" /></>,
  customers: <><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2" /><circle cx="9" cy="7" r="4" /><path d="M23 21v-2a4 4 0 0 0-3-3.87" /><path d="M16 3.13a4 4 0 0 1 0 7.75" /></>,
  callbacks: <path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7A2 2 0 0 1 22 16.92z" />,
  chats: <><path d="M21 11.5a8.4 8.4 0 0 1-9 8.4 8.5 8.5 0 0 1-3.8-.9L3 21l1.9-5.2A8.4 8.4 0 1 1 21 11.5z" /></>,
  payments: <><rect x="2" y="5" width="20" height="14" rx="2" /><line x1="2" y1="10" x2="22" y2="10" /><line x1="6" y1="15" x2="10" y2="15" /></>,
  ptps: <><rect x="3" y="4" width="18" height="18" rx="2" /><line x1="16" y1="2" x2="16" y2="6" /><line x1="8" y1="2" x2="8" y2="6" /><line x1="3" y1="10" x2="21" y2="10" /><path d="M9 16l2 2 4-4" /></>,
  priority: <><path d="M12 2l3 7h7l-5.5 4.2L18.5 21 12 16.8 5.5 21l2-7.8L2 9h7z" /></>,
  dialer: <><path d="M5 4h4l2 5-2.5 1.5a11 11 0 0 0 5 5L15 13l5 2v4a2 2 0 0 1-2 2A16 16 0 0 1 3 6a2 2 0 0 1 2-2z" /><path d="M15 3a6 6 0 0 1 6 6M15 7a2 2 0 0 1 2 2" /></>,
  campaigns: <><path d="M3 11v2a1 1 0 0 0 1 1h3l5 4V6L7 10H4a1 1 0 0 0-1 1z" /><path d="M16 8a5 5 0 0 1 0 8M19 5a9 9 0 0 1 0 14" /></>,
  mis: <><line x1="18" y1="20" x2="18" y2="10" /><line x1="12" y1="20" x2="12" y2="4" /><line x1="6" y1="20" x2="6" y2="14" /></>,
  users: <><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" /><circle cx="9" cy="7" r="4" /><path d="M19 8v6M22 11h-6" /></>,
  scorecard: <><circle cx="12" cy="8" r="4" /><path d="M4 21v-1a6 6 0 0 1 6-6h4a6 6 0 0 1 6 6v1" /><path d="M9 8l2 2 4-4" /></>,
  myperf: <><polyline points="3 17 9 11 13 15 21 6" /><polyline points="15 6 21 6 21 12" /></>,
  calllog: <><path d="M9 18V5l12-2v13" /><circle cx="6" cy="18" r="3" /><circle cx="18" cy="16" r="3" /></>,
  messages: <><rect x="2" y="4" width="20" height="16" rx="2" /><path d="M2 7l10 7 10-7" /></>,
  script: <><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" /><polyline points="14 2 14 8 20 8" /><line x1="8" y1="13" x2="16" y2="13" /><line x1="8" y1="17" x2="14" y2="17" /></>,
  audit: <><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" /><path d="M9 12l2 2 4-4" /></>,
  weights: <><line x1="4" y1="21" x2="4" y2="14" /><line x1="4" y1="10" x2="4" y2="3" /><line x1="12" y1="21" x2="12" y2="12" /><line x1="12" y1="8" x2="12" y2="3" /><line x1="20" y1="21" x2="20" y2="16" /><line x1="20" y1="12" x2="20" y2="3" /><line x1="1" y1="14" x2="7" y2="14" /><line x1="9" y1="8" x2="15" y2="8" /><line x1="17" y1="16" x2="23" y2="16" /></>,
  mkt_overview: <><rect x="3" y="3" width="7" height="7" /><rect x="14" y="3" width="7" height="7" /><rect x="14" y="14" width="7" height="7" /><rect x="3" y="14" width="7" height="7" /></>,
  mkt_agents: <><circle cx="12" cy="8" r="4" /><path d="M4 21v-1a6 6 0 0 1 6-6h4a6 6 0 0 1 6 6v1" /><path d="M9 8l2 2 4-4" /></>,
  mkt_calls: <><path d="M9 18V5l12-2v13" /><circle cx="6" cy="18" r="3" /><circle cx="18" cy="16" r="3" /></>,
  mkt_customers: <><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2" /><circle cx="9" cy="7" r="4" /><path d="M23 21v-2a4 4 0 0 0-3-3.87" /><path d="M16 3.13a4 4 0 0 1 0 7.75" /></>,
  mkt_campaign: <><path d="M3 11v2a1 1 0 0 0 1 1h3l5 4V6L7 10H4a1 1 0 0 0-1 1z" /><path d="M16 8a5 5 0 0 1 0 8M19 5a9 9 0 0 1 0 14" /></>,
  mkt_dialer: <><path d="M5 4h4l2 5-2.5 1.5a11 11 0 0 0 5 5L15 13l5 2v4a2 2 0 0 1-2 2A16 16 0 0 1 3 6a2 2 0 0 1 2-2z" /><path d="M15 3a6 6 0 0 1 6 6M15 7a2 2 0 0 1 2 2" /></>,
  allocation: <><polyline points="17 1 21 5 17 9" /><path d="M3 11V9a4 4 0 0 1 4-4h14" /><polyline points="7 23 3 19 7 15" /><path d="M21 13v2a4 4 0 0 1-4 4H3" /></>,
};

function Icon({ name }) {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {ICONS[name]}
    </svg>
  );
}
