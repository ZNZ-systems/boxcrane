1. Each engine is a complete `engine/out` folder, as for `../start/start.zsh`. The CLI `boxcrane` in it matters here: give each engine its own one.
2. Run one mode at a time, through the lock: `for m in one many kill status; do /tmp/10wh-r2/bench.sh ./exec.zsh $m main=/path/main/engine/out new=/path/new/engine/out; done`. Each takes 30 to 60 s and 30 rounds.
3. It uses its own HOME (`~/.bx-exec-bench`) and runs one VM at a time with 3 CPUs and 1024 MiB. The engines take turns in three blocks, each block with its own start, because a VM belongs to the engine that started it. `BLOCKS=` changes that.
4. `one` and `many` go through a `bx` launcher like the installed one, with `</dev/null` as agents and scripts do it. A call with real input takes a slower way, about 3 ms more.
5. `kill` counts from SIGKILL until Linux sees the end of the command. With engines from before this change the command runs on. Then there is no time, and the last lines count how often that happened.
6. `status` needs `WORKSPACES=3` for the second row, which is three VMs at the same time: `WORKSPACES=3 MEMORY=512 ./exec.zsh status ...`. It also checks that the answer has the memory of every workspace.
7. Engines with a network device take one DHCP address per workspace (w1 to w3) and keep it. For loops, prefer builds without one.
8. `./exec.zsh clean DIR` deletes the workspaces.
