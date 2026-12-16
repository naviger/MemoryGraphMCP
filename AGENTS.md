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
- Batch related work toward a single usable outcome. Group related requests or the highest-priority related open tasks, then implement, verify, and deliver the group in one pass. Carry routine follow-through into the same pass. Pause when a blocker or a decision requires the user.
- Before changing architecture or starting a recorded follow-up, call MemoryGraphMCP's `get_project_guidance` with project key `230a0395ec1b86f503063b1e1dfdf9503e9309c5eb6054046fcc5e1cc566f97a`. Read the published global and project guidance, relevant ADRs, and constraint tests. Use the Project Overview if the tool is unavailable.
- Run the checks that cover the change and report their results. For backend changes use `python -m pytest`. For UI changes run `npm run build` from `review-ui` and verify the affected flow. Run `git diff --check` before committing.
- Run Safari verification in a new, dedicated Safari window. Keep every test tab in that window and close only that window when verification ends. Leave the user's existing Safari windows and tabs alone.
- Review and stage only files and hunks belonging to the task. Commit the verified changes on the feature branch. Keep credentials, runtime data, and unrelated local edits out of the commit.
- Record the verified outcome on the project task. Include the reviewed commit, checks actually run and their results, outstanding findings, and links to relevant ADRs or evidence. Keep the task open if work remains and link any follow-up.
- A request to make a repository change authorizes end-to-end delivery by default. Honor explicit limits such as local-only work, draft PRs, or leaving the deployment alone. For reviews, explanations, and other read-only requests, keep the repository and deployment untouched.
- After local verification, push the scoped feature branch and open a PR into `main`. Use one PR per independently reviewable change. Wait for required GitHub CI to pass before merging. After verifying the merge, remove the feature branch on GitHub and locally, and remove its worktree after checking for local edits and unique commits.

- Reuse one feature worktree for a change and its follow-ups. Before pruning worktrees or deleting branches, check for local edits and unique commits. Account for squash merges and cherry-picks, and preserve any uncertain work.
- Fast-forward local `main` to GitHub `main` and deploy from the clean checkout via `python scripts/local_deploy.py deploy`. Run `python scripts/local_deploy.py status` to verify the local and GitHub `main` commits and both running image revisions match. Add `--receipt-scope PROJECT_KEY REPOSITORY_KEY` to the deployment command to record the verified API and UI images in the project. Report any blocked step explicitly.
- Use Git, GitHub, and the running stack to verify live state. Record the exact implementation, merge, and deployment SHAs and actual checks in MemoryGraphMCP.

## Security evidence

Before changing authorization, project-scoped data access, or other security-sensitive code,
read [the security policy](.github/security-evidence.json) for the paths you expect to edit.
Use the change security guidance MCP tool when available. Check the listed regression tests
and record which tests actually ran for the selected commit. Treat an expired decision or
missing result as a gap. Add reviewed decisions and time-limited exceptions to the policy
with their owner, rationale, scope, and approval link.

## References in responses

- Always name the type of object you reference and include a direct link when one is available. For example, identify a Git commit, pull request, task, or file before giving its SHA, number, or name.

## Graph UI

- Put Relationship details beside the graph when available width supports both without
  overlap. It can open initially beside the graph. Place it below the graph at narrower
  widths and start it collapsed. Expanding or collapsing the list must preserve the graph
  canvas height.
