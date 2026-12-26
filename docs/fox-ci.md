# X6873 source pilot

Push and PR host checks validate locks and offline fixtures only. On the working
branch `x6873/fox14-sp02`, source sync is manual and owner-only following
[pilot 6f9b1dd](https://github.com/hoshiyomiX/recovery-device_infinix_Infinix-X6873/actions/runs/51871307373).
Dispatch UI requires default branch registration. Check the event SHA and the fox
job summary, not just the workflow badge. A skipped job provides no evidence.

The pilot checks capacity, syncs once, aligns four Fox clones and checks the
event worktree and source pins. `PASS-SOURCE` does not include lunch, compilation,
image inspection or hardware testing. On failure, inspect the first failed
step and add a regression test before another pilot.
