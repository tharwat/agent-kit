<!-- Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License). -->
# Reporting a vulnerability

Use the repository's **Security → Report a vulnerability** form to send a private report to the maintainers.
Include the installed kit version or commit, enabled packs, operating system, runtime versions, a minimal
reproduction, and the observed impact. Use sanitized fixtures and configuration; do not include live
credentials, personal data or private application transcripts.

If the private form is unavailable, open an issue titled **Private security contact requested** with no
vulnerability details. Arrange a private channel with a maintainer before sharing the reproduction.

Relevant reports include a worker accessing protected inputs, credentials or another checkout; bypassed
delivery/review gates; unsafe restart effects; and inaccurate ownership or cleanup of running processes.
Preserve the affected run's version, configuration hashes and relevant sanitized evidence. Do not test a
suspected issue against someone else's project or live service.

Release candidates remain under evaluation. Include the exact version in a report; the project does not
publish a response-time commitment or promise that every historical version receives a backport.
Coordinate public disclosure and any required upstream report with the maintainers.
