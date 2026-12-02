# Architecture decision records

| ADR | Title | Status | Date |
| --- | --- | --- | --- |
| [0001](0001-task-state-owner.md) | Task state gets a single in-repo owner module; on-disk formats stay frozen because agent hosts read and write them | accepted (amended 2026-10-16) | 2026-10-15 |
| [0002](0002-owner-reconcile-library-api.md) | The task-state owner's reconcile() and watchdog reads stay a library API; production reconciliation stays in task_crosscheck | accepted | 2026-10-17 |
| [0003](0003-rename-to-holdshort.md) | The project is renamed Holdshort; frozen records and other projects' names keep the old spelling | accepted | 2026-10-20 |
| [0004](0004-bounded-execution-in-python.md) | Command execution is bounded and contained in Python; the reliability-first direction is the owner's to adopt | accepted for the executor; the mission change declined for now | 2026-12-01 |
| [0005](0005-supervisor-death-and-one-supervisor-per-task.md) | A supervisor's death leaves no command running and the task stopped; one supervisor per task | accepted | 2026-12-01 |
| [0006](0006-cleanup-after-a-normal-exit.md) | Ending what a command leaves running after a normal exit is opt-in, and its result says what was verified | accepted | 2026-12-02 |
| [0007](0007-resource-limits-for-supervised-commands.md) | Resource limits for a supervised command are opt-in, each says its scope, and none is claimed without evidence | accepted for the first pass | 2026-12-02 |
