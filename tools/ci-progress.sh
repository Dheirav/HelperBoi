#!/bin/bash
# Read-only progress of a GitHub Actions run: steps finished out of total, per job.
# Usage: tools/ci-progress.sh [run-id] [--watch]   (default: the CI run in NEXT.md)
# No ETA: step durations vary too much to derive a rate from a handful of steps.
run=44168819796; watch=0
for a in "$@"; do case $a in --watch) watch=1;; *) run=$a;; esac; done
show() {
  gh run view "$run" --repo Dheirav/HelperBoi --json status,conclusion,jobs --jq '
    ([.jobs[].steps[]|select(.status=="completed")]|length) as $d | ([.jobs[].steps[]]|length) as $t |
    "PROGRESS: \($d) of \($t) steps\n" +
    ([.jobs[]|"  \(.name): \(.status) \(.conclusion)"]|join("\n")) +
    "\nRUN: \(.status) \(.conclusion)"' 2>&1
}
if [ $watch = 1 ]; then while true; do show; s=$(show | tail -1); case $s in *"completed"*) break;; esac; sleep 10; done; else show; fi
