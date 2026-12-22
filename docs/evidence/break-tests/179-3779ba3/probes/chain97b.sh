#!/bin/bash
Y=/tmp/claude-0/-home-user-holdshort/b3bdeecf-38fa-5a12-b69c-9ad1133f790e/scratchpad/bt97
echo "chain97b start $(date -u +%H:%M:%SZ)"
bash $Y/base97.sh 2; bash $Y/base97.sh 3
bash $Y/queue97k.sh > $Y/queue97k.out 2>&1; echo "queue97k done $(date -u +%H:%M:%SZ)"
bash $Y/flaky97.sh
echo "CHAIN 97b DONE $(date -u +%H:%M:%SZ)"
