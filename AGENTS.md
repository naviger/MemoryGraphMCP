# Project memory

Use the running MemoryGraphMCP as the development memory for this repository. Use the existing `MemoryGraphMCP` Project node and its linked source Repository. Keep decisions about dependencies or other projects under their own scope.

- Before changing architecture or starting an existing follow-up, consult the [MemoryGraphMCP Project Overview](http://127.0.0.1:3200/projects/230a0395ec1b86f503063b1e1dfdf9503e9309c5eb6054046fcc5e1cc566f97a) or the corresponding graph tools.
- Record material design decisions as ADRs with rationale, consequences, and evidence. Supply the project key to `create_adr` so it links the ADR and returns its graph entity key. Use proposed status for unresolved decisions. Use explicit effective dates when established and preserve supersession history.
- Create or update linked Task nodes for unfinished work. Close a task after verifying the result. Reuse existing records and stable keys when possible.
- When closing a task that implements an ADR, include its project-linked ADR graph key in the implementing commit’s `implemented_adr_keys` with `complete_project_task`. Link implementation and test evidence only when the source supports the relationship. Capture concise conversation summaries when they add useful context.
- Before finishing a development change, verify that relevant memory updates appear under the project. If the running store is unavailable, report which updates are pending.

## Development workflow

Use an interactive Codex session for implementation, testing, and review. Use
MemoryGraphMCP to read project context and record the outcome. The task panel keeps
past agent executions available as read-only history.

- Work on a focused feature branch based on current `origin/main`. Inspect existing local edits before branching or integrating upstream. Use a separate worktree when needed to preserve the user's checkout.
- Before changing architecture or starting a recorded follow-up, call MemoryGraphMCP's `get_project_guidance` with project key `230a0395ec1b86f503063b1e1dfdf9503e9309c5eb6054046fcc5e1cc566f97a`. Read the published global and project guidance, relevant ADRs, and constraint tests. Use the Project Overview if the tool is unavailable.
- Run the checks that cover the change and report their results. For backend changes use `python -m pytest`. For UI changes run `npm run build` from `review-ui` and verify the affected flow. Run `git diff --check` before committing.
- Review and stage only files and hunks belonging to the task. Commit the verified changes on the feature branch. Keep credentials, runtime data, and unrelated local edits out of the commit.
- Deploy completed implementation tasks to the local stack so the user can verify them. Verify the affected flow in the running stack, and record the deployment result with the task outcome.
- Record the verified outcome on the project task. Include the reviewed commit, checks actually run and their results, outstanding findings, and links to relevant ADRs or evidence. Keep the task open if work remains and link any follow-up.
- Get explicit approval before pushing a branch or publishing a pull request. When the user says “finish and deploy” as an instruction for the current change, that phrase is explicit approval to push its feature branch and open its PR into `main`. Continue through the full sequence in the same turn. Wait for required GitHub CI to pass, merge the PR, remove the merged feature branch locally and on GitHub, and remove its worktree after checking for local edits and unique commits. Fast-forward local `main`, deploy from that clean checkout, and verify that local `main`, GitHub `main`, and both running service revisions match. Record the outcome on the project task.
- If publication approval still needs to be requested, include the branch, commit, proposed PR scope, and checks in the request. Use a separate PR for each independently reviewable change.

- Reuse one feature worktree for a change and its follow-ups. Before pruning worktrees or deleting branches, check for local edits and unique commits. Account for squash merges and cherry-picks, and preserve any uncertain work.
- When the requested outcome includes merge and deployment, verify the GitHub merge, fast-forward local `main` when authorized, and deploy via `python scripts/local_deploy.py deploy`. Use `python scripts/local_deploy.py status` to confirm local HEAD, remote main, and both running image revisions agree. Report any pending step explicitly.
- Use Git, GitHub, and the running stack to verify live state. Record the exact implementation, merge, and deployment SHAs and actual checks in MemoryGraphMCP.

## References in responses

- Always name the type of object you reference and include a direct link when one is available. For example, identify a Git commit, pull request, task, or file before giving its SHA, number, or name.
