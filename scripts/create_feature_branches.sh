#!/usr/bin/env bash
set -euo pipefail

for branch in \
  feature/01-decision \
  feature/02-cost \
  feature/03-control \
  feature/04-observability \
  feature/05-human-approval
do
  git branch "$branch" main 2>/dev/null || true
done

git branch --list
