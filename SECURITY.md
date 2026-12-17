# Security policy

Report suspected vulnerabilities privately through [GitHub's vulnerability reporting form](https://github.com/avltree9798/hoshiko/security/advisories/new).
Include the affected revision, the boundary affected, and the impact. Do not include credentials or production data.

Hoshiko is pre-release. Security fixes target the current `master` branch.

Hoshiko runs trusted Python applications as the service user. Separate processes and virtual
environments do not isolate applications from one another at the OS level. Dashboard accounts and
deployment tokens can deploy code and should be treated as service-user access. See the
[deployment guidance](README.md#dashboard-and-remote-deploys) for administrative access and storage.
