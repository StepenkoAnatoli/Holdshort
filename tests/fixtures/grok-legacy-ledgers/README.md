# Legacy ledger pairs (genuine)

Ledger pairs in the format `hosts/grok/dispatch.py` wrote before ledger
generations (commit cf4640134bbb0acdc8afc89d39f278195caaa1e7, the last
commit before the format changed), written by that commit's own functions:

- `reserved-only/`: one reservation (`_reserve`); its `.auth` is the empty
  file the lock created.
- `issued-consumed/`: one dispatch reserved, issued and consumed
  (`_reserve`, `_record_issued`, `_consume`). The hashes and nonce are
  sha256 values of fixed labels, not a real dispatch.

The current dispatcher refuses both, and changes neither file
(`tools/test_grok_host.py`, q29); see "Legacy and full ledgers" in
`hosts/grok/README.md`.
