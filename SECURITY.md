# Security policy

## Supported versions

PoGeo is currently an alpha project. Security fixes are applied to the latest release and the
`master` branch.

## Reporting a vulnerability

Please do not open a public issue for a suspected vulnerability. Use GitHub's private security
advisory feature for this repository and include reproduction steps, affected endpoints, and the
potential impact.

## Security design

PoGeo is read-only by default and does not expose arbitrary SQL. Published schemas, tables,
columns, filters, and geometry fields are allowlisted in `config/collections.yaml`. SQL values are
parameterized, database statements have a timeout, and containers run without root privileges or
additional Linux privileges.

The Compose database administrator and public demo are intended for local use. Protect a
deployment with TLS, a dedicated OAuth audience, least-privilege database credentials, RLS
policies, network controls, secret management and rate limits. Treat Redis, Ollama and the
audit tables as sensitive data stores. Configure the identity provider to reserve human
approval claims for interactive reviewers. Keep approval tokens out of automation.

See [PostGIS deployment](docs/postgis.md) for permissions, cache invalidation and review steps.
