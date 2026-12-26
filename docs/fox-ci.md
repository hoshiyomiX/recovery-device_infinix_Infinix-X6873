# X6873 source pilot

Push and PR host checks validate locks and offline fixtures only. On the working
branch `x6873/fox14-sp02`, the owner can request one fresh source pilot by
changing a path listed in `orfox_X6873.yml` and starting the final commit title
with `ci(fox-source): `. Reruns are rejected. Check the event SHA and the fox
job summary, not just the workflow badge. A skipped job provides no evidence.

The pilot checks capacity, syncs once, aligns four Fox clones and checks the
event worktree and source pins. `PASS-SOURCE` does not include lunch, compilation,
image inspection or hardware testing. On failure, inspect the first failed
step and add a regression test before another pilot. Retire the push trigger
after success or cancellation of the pilot series.
