---
paths:
  - ".local-tickets/**"
  - ".claude/state/**"
---
<!-- Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License). -->
# Ticket operations — local files

Core commands call these operations. Values written `<LIKE_THIS>` come from Project facts in `CLAUDE.md`.

- **get:** read `.local-tickets/<ticket>.md`, plus its companion `.json` when present. In an unattended run,
  use the host-provided `.claude/state/<ticket>/ticket.md` and its `outbox.md`; source decisions are immutable.
- **comment:** append a dated comment to the companion `.json` record, preserving all earlier comments.
  Unattended workers append proposed comments to `.claude/state/<ticket>/outbox.md` instead.
- **label:** update the companion record's `labels` array when authorized.
- **close:** set companion status `closed` only after the configured delivery and all required checks are
  confirmed. A prepared branch, a stopped run or a clean narrative is not delivery evidence.
- **search:** inspect filenames and ticket text under `.local-tickets/`; return actual keys and paths.
- **create:** only for work the owner authorized as a new ticket. Allocate the next unused numeric key under
  `<TICKET_PREFIX>`, write its Markdown request and companion record, then report that created path. Never
  create a follow-up or catch-all ticket automatically to leave a confirmed defect unresolved.

The standing `<OPEN_ITEMS_TICKET>` is a local record too; it can hold only defects explicitly accepted by the
owner by name. Preserve source files and earlier records. No operation calls a hosted tracker or service.
