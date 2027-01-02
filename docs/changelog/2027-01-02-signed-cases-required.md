# Production records only cases their source signed

With `FORTRESS_ENV=production` the worker does not start, and the ledger records no decision, until a person has turned the
`source` floor on. It cannot be turned off there. **Before you upgrade a production ledger,** register the system its cases come
from and record that floor (`DEPLOYMENT.md`, "Who may say what a case is"); a worker started before that waits and says so.
Nothing changes outside production. Delivery record: `APPLY_signed_cases_required.md`.
