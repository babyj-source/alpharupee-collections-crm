"""What each role may do. The Roles screen reads this, so the screen and the rules cannot drift apart."""

ROLES = [
    {
        "role": "admin",
        "label": "Admin",
        "summary": "Runs the system: users and roles, plus everything the Head can do.",
        "can": [
            "Create, edit, activate and deactivate users; reset passwords; unlock accounts",
            "Everything a Head can do",
        ],
    },
    {
        "role": "head",
        "label": "Head",
        "summary": "Runs collections: sees every account and the team's numbers.",
        "can": [
            "See all accounts, the dashboard, the priority list and the MIS reports",
            "Allocate accounts to agents (tick-box or CSV) and load reference contacts",
            "Download the loan report (numbers masked)",
        ],
    },
    {
        "role": "agent",
        "label": "Agent",
        "summary": "Works the accounts allocated to them.",
        "can": [
            "See only their own accounts, call-backs, promises and priority list",
            "Record call outcomes, promises to pay, notes and reference contacts",
            "Reveal a phone number when needed (every reveal is logged)",
        ],
    },
    {
        "role": "mkt_head",
        "label": "Marketing Head",
        "summary": "Runs the Marketing team: sees every Marketing agent, the dashboards and every overdue customer.",
        "can": [
            "See Marketing agent activity, dashboards, call MIS and agent performance",
            "See all overdue customers and their Marketing history; reveal a number (every reveal is logged)",
            "Send SMS and WhatsApp payment links, one by one or in bulk; start or pause the Marketing campaign",
            "Cannot see Collections allocations, priority list, MIS or WhatsApp chats",
        ],
    },
    {
        "role": "mkt_agent",
        "label": "Marketing Agent",
        "summary": "Takes the calls of the Marketing campaign.",
        "can": [
            "Go available, take the next customer the campaign connects, save the outcome and a promise to pay",
            "Send the SMS or WhatsApp payment link to the customer on the line",
            "See their own calls and performance only; cannot open the overdue list or download anything",
        ],
    },
]
