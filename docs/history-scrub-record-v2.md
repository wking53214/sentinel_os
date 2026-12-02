# History scrub record (v2)

On 2026-10-21 the repository history was rewritten to remove two files that
should not have stayed public: an internal writing-style prompt file under
`docs/prompts/` and a self-signed development TLS private key under
`sentinel_os/certs/`.

What this changed:

- Every commit ID changed. The commit IDs stamped in COMPLIANCE.md, the
  README and the glossary were updated to match, and the doc-freshness CI
  check passes again.
- Branches and the three release tags were moved onto the rewritten history.
- Clones or forks made before the rewrite still hold the old history. Delete
  or re-clone them.
- GitHub keeps hidden pull request refs and cached commit views. A request to
  GitHub Support to purge them is separate from this repository.

The earlier plan document (v1) named the specific commits and file. It was
removed from the current tree so this repository does not point readers at
what was removed.

## Addendum (2026-12-02): one copy of the development key remains

The scrub matched files by path. A copy of the same self-signed development
key survives in older history inside an archived project snapshot that the
scrub did not open. It is reachable from the current branches. This record
does not name the commit or the file, for the same reason as above.

What was checked on 2026-12-02: the key belongs to a self-signed certificate
whose subject and issuer are both a localhost placeholder (organization
"Iceberg", placeholder state and city), with no subject alternative name,
issued 2026-07-04 and valid until 2027-07-04. Nothing in the repository's
current code trusts it.

Owner decision: the key is treated as a throwaway development key, so the
history is not rewritten a second time. A second rewrite would change every
commit ID again, invalidate the IDs stamped in COMPLIANCE.md and the README,
and break the submodule pin in GSA-815.

Consequences:

- No deployment, test fixture or client may be configured to trust that
  certificate or use that key. The certificate stays valid until 2027-07-04,
  so anything that ever trusted it should stop now.
- Any real use needs a newly generated key and certificate.
- If the key ever secured anything real, treat it as compromised, replace it,
  and revisit the decision to leave the history alone.
