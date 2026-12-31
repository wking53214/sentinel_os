# The multi-worker breaker test no longer depends on which worker drains the queue

Date: 2026-12-31. Test only: no production code changes.

## Why

`test_multi_worker_breakers.py` stops the database for two workers, restores it, waits for the 12 waiting
jobs to finish and then required both workers to have logged `circuit entering HALF_OPEN`. An open breaker
makes that move only when a job reaches it. If one worker finished all the jobs first, the other sat idle
with nothing to try, and the test failed with `mwA never probed` although nothing was wrong. It was seen
once, in a local run with other test shards on the same machine.

## What changed

- **Step 1.** After the backlog is done, the test offers two more jobs a second until both workers have
  probed (60 second limit), then waits for those jobs to finish too. Waiting longer without new jobs would
  not help: an idle worker never probes.

Pre-existing test edited: `test_two_workers_trip_independently_lose_nothing_and_recover`, by step 1. It still
requires both workers to probe, at least one breaker to close, every job to complete and none to dead-letter.

## Tested

- Race forced (worker mwA paused with SIGSTOP from the recovery until the backlog is done): the old test
  fails with `mwA never probed`, the new one passes. The pause is not in the committed test.
- Without the pause, the new test passed in 2 of 2 runs, with the four runs sharing one machine.

## Not verified

- The full suite was not run locally for this change; the pull request's CI runs it.
