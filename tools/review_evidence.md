# Check independent review evidence against a pinned SHA

Run `python tools/review_evidence.py PIN LIVE < checks.json`. Supply full SHAs, reading LIVE again immediately before posting. If heads differ stop with SUPERSEDED. Exit 0 means no gaps in the supplied rows. Exit 2 means gaps: missing, failed, stale or reused evidence, or SUPERSEDED (then the only gap listed). Exit 1 with an error on stderr and nothing on stdout means the input was refused, whatever LIVE is: not exactly two arguments, a terminal on stdin (the rows are read only from stdin, never from a file named as an argument), a SHA that is not 40 lowercase hex characters, stdin that is not JSON (or nested too deeply to parse, or repeats a key within an object), a top level that is not an array, a row that is not an object with a check, or a duplicate or unknown check. The exit status holds even when stdout is closed before the report is written. A clean result still requires a human or independent review.

Use an array with one row per check. Each has check, reviewer, sha, passed (boolean) and evidence (a reproduction or log reference). See the adjacent test. First inspect correctness against the requested range. For coverage map the concrete failing input to an assertion. For documentation verify examples against observed behavior. For verification reproduce the result and record skipped checks. The independent reviewer must use a distinct identity, read the actual diff, and reconcile disagreements. Reviewers are compared ignoring case, spacing and Unicode compatibility forms, so a name spelled otherwise is still reused. Labels alone cannot prove independence.

## Local candidate experiment

Before adding Falcon H1 or OLMo as routing candidates, record model digest, tool support, host hardware, prompt format, time, peak memory and full cost including verification. Compare against a qualified profile on the same unseen coding tasks and a no-delegation control. Report failed builds and unnecessary calls. Leave candidates unqualified when an eligibility check is missing. This companion changes no production policy.

Run the focused test with `cd tools && python -m unittest test_review_evidence`.
