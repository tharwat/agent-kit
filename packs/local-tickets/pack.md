<!-- Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License). -->
# Local tickets

Select `TICKET_SYSTEM: local-tickets` to use `.local-tickets/<ticket>.md` instead of a hosted tracker.
The file contains the request and recorded owner decisions. Companion `<ticket>.json` files hold status,
labels and append-only comments. Ticket keys still use `<TICKET_PREFIX>-<number>`.

No account, MCP server, token or network access is required. The normal install review and project gates still
apply. Never create a follow-up ticket automatically to discharge a confirmed defect. The Symphony runner
caches local ticket inputs outside the worker's writable source and provides the same core workflow.
