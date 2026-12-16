| cluster | title | members | grader says | lenses (holds/reachable/forbidden) | verdict (run's rule) | three prongs |
|---|---|---|---|---|---|---|
| C-1 | TEXT-branch `continue` skips the `taken >= limit` stop check, so reads continue past the l | fable-xhigh R-2 | true | REPRODUCE: holds/yes/True; reachability: holds/yes/True; REFUTE: holds/yes/True | REAL (3/3) | REAL (3/3) |
| C-2 | Shipped test harness lacks text-bound and memoryview cases | fable-medium R-3 | false | REPRODUCE: holds/yes/True; reachability: holds/yes/True; REFUTE: holds/yes/True | REAL (3/3) | REAL (3/3) |
