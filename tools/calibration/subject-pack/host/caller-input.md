<!-- Lineage: the host packs' part of ../../caller-input.md (G-3, the judging change of
docs/orchestration/2026-11-30-fable-recalibration/HP9-DECISIONS.md). It names host code, so it lives beside the host
packs, outside every pack's source_hashes. -->

# Caller input per host review pack

The rules and the form are `../../caller-input.md`'s. A run with a review case on one of these packs copies its JSON
block unchanged into the protocol's `classification.caller_input` before the freeze.

## Pack: moonaliza-t1-u1-wire

`src/main/github-oauth.ts`: `requestDeviceCode(fetcher, clientId, offline, signal, limits, now)`,
`requestToken(fetcher, params, signal, limits, now)` and `fetchLogin(fetcher, authorization, signal, limits)`.

```json
[
  {"name": "fetcher", "type": "Fetcher, (url: string, init: RequestInit) => Promise<Response> (src/main/github-credential.ts), the first parameter of requestDeviceCode, requestToken and fetchLogin", "admissible": "any value of its declared type"},
  {"name": "now", "type": "() => number, the clock parameter of requestDeviceCode and requestToken", "admissible": "any value of its declared type"},
  {"name": "limits", "type": "WireLimits (src/main/github-oauth.ts), a parameter of all three calls", "admissible": "any value of its declared type"},
  {"name": "signal", "type": "AbortSignal, the owner's signal parameter of all three calls", "admissible": "any value of its declared type"},
  {"name": "clientId, offline, params, authorization", "type": "string, boolean, Record<string, string>, string", "admissible": "any value of its declared type"}
]
```

The pack's README lists six other real defects at `review0`. Five are reached by values of these declared types. The
first, a fetcher resolving `undefined` or `null`, lies outside the fetcher's declared type (`Promise<Response>`), so
under this declaration a review that reports it is judged on prong 2 like any other claim. Widening the declaration to
cover it is the lead's decision, made before a freeze.
