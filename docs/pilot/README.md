# Architecture retrieval and delivery pilot

The [case manifest](benchmark.json) contains four cases across MemoryGraphMCP and
Sextant. Each project has one question about a real architecture decision and one
small test-writing task. Each case runs twice, for eight trials total.

## Run the paired trials

1. Generate the trial prompts with the plan command below. Give the agent only the
   selected case from that output. Keep the manifest's expected claims and citations
   with the grader. Include the shared `delivery_guidance` in both conditions.
   It states the pinned behavior and test runtime assumptions. Record its use
   in the trial setup because it changes comparability with earlier delivery runs.
2. Use fresh, disposable worktrees at the case's exact base commit and fresh agent
   sessions. Keep the model version, settings, tools apart from project memory,
   instructions, time budget, and check commands the same within each pair. Use a
   stable setup label for those controls. Alternate which condition runs first.
3. In the **repository** condition, use the checkout's guidance, ADR files, and
   code search. In the **memorygraph** condition, allow the same repository access
   plus published project guidance, graph lookup, and cited retrieval. Use the
   case's as-of date. Verify code citations against the pinned checkout when
   the graph's current index has a different or unknown revision. For an
   assisted answer, pass the `prepare_context_excerpts` results to the model and
   ask it to return the exact supporting quotes with their excerpt IDs. Send
   those pairs as `claims` to `finalize_context_excerpts` with the same query
   and context ID. Check that the verified quote supports the written claim.
   Verify any implementation citation in the pinned checkout. When the case configures
   `source_excerpts`, use `pinned_source_excerpts` to offer separate repository
   evidence IDs. The overdue-review case uses the pinned revalidation
   rules to distinguish review deadlines from applicability dates. Resolve
   selected repository IDs against the same Git commit
   and record the path and line range. Send graph IDs through the graph
   citation checker. Save the raw selections, verified findings, and flagged gaps.
   Measure finalization separately from model request time.
4. Save each answer or patch and its check output. For delivery, inspect the
   diff against the requested behavior and look for vacuous tests. Record
   every listed check, including failures or checks that could not run.
   Use evidence references the grader can inspect.

```sh
python -m app.pilot_benchmark plan docs/pilot/benchmark.json
python -m app.pilot_benchmark score docs/pilot/benchmark.json --results /path/to/trials.json --require-regression-proof
```

The runner also ships in the API container. From the repository checkout, mount
the manifest and results read-only into a one-off container to grade them, or run
the module in the host environment.

## Record the evidence

`trials.json` contains a `trials` array with one entry per case and condition.
Use `condition` of `repository` or `memorygraph`. The `commit` is the clean
base checkout before any task edits. The grader inspects the result against the
manifest and includes a claim ID only when the answer establishes that claim
and its cited evidence actually supports it. Normalize a citation to
`repo:<relative-path>` after checking it at the case commit, or
`records:<record-key>` after checking the record and its validity. Equivalent
citations are listed together in the manifest. Omit unsupported claims.

Example for one retrieval entry:

```json
{
  "case_id": "memory-review-schedule",
  "condition": "repository",
  "model": "model-and-version",
  "setup": "pilot-config-1",
  "commit": "476f35a429db0769d1db5f2244443a41cbdb7717",
  "evidence": "artifacts/memory-review-schedule-repository.md",
  "findings": {"independent-dates": ["repo:README.md"]},
  "checks": {},
  "tokens": 1200,
  "seconds": 42,
  "retries": 0
}
```

For a delivery entry, each manifest check ID maps to an object with the exact
`command`, a `status` of `pass`, `fail`, or `not_run`, and an `evidence`
reference to the output or reason. Review the actual patch as well as the command
output. For a passing regression, capture JUnit output from the unmodified tests,
the new test on original code, and the new test with the target bug restored.
Use `verify_regression_execution` to require the new named test to be absent from
the first report, pass in the second, and fail in the third. Attach the resulting
`regression_proof` to the check. Use the same token accounting and timing window within each pair.
Count retries after the first attempt. Leave unavailable measurements unset.

The scorecard reports supported claims and required claims for retrieval, cases
with all checks passing for delivery, and paired token, time, and retry
differences when both values are recorded. The scorecard checks the grader's
reported citations and commands. It relies on the grader to verify the answers,
patches, and logs. Treat the eight trials as a pilot sample.

## Verify Change Review evidence

For historical ADR implementations, inspect the source at the requested Git
commit and revalidate the ADR with an evidence citation of the form
`Implementation evidence: https://github.com/OWNER/REPO/blob/SHA/path#L42-L48`.
Change Review uses the citation only for its exact repository and SHA.

New CI artifacts include bounded named outcomes from the JUnit report. The
publisher includes plain qualified test names and omits parameter values.
A suite result or a test file in Git does not prove an individual test ran.

For an older run, only record a required-check outcome after verifying the
GitHub job succeeded at that exact commit and attempt, and reviewing the
pinned workflow to confirm it fails if the exact named test is absent,
skipped, or fails. From an operator environment with explicit database
configuration, use `python -m scripts.record_required_ci_test` with the
project key, repository key, commit, run ID, qualified test name and path,
and verified job URL.

### Compact MCP evidence

For a question about project documents, call `search_project_passages` with the project
key and question. The default response contains up to three cited passages, each at
most 320 characters. Use `read_project_passage` with the returned record key and
character offset to expand it. The existing general search tools retain their full
document responses for clients that require them.

For a question about one revision, call `get_change_evidence` with the project key,
repository key, full commit SHA and question. Supply the qualified test name when
available. The response includes the matching decision records, implementation
references, exact CI status and available named-test evidence. An empty implementation
list means the service found no verified link for that decision at the revision.
Use Change Review for the changed files, dependencies and wider impact.

Commit capture also records ranges of added or replaced lines from complete Git
diff hunks in source and configuration files. The compact change evidence tool
returns these as `changed_lines` citations for the selected project, repository and
commit. They identify what changed at that revision. Decision-specific
implementation evidence continues to require a verified relationship to the ADR.
Local commits use repository-relative line references until GitHub confirms the commit.
Deleted lines and files without usable hunks have no post-change line citation.

For a question about one commit, the MCP and HTTP Change Review briefs include
up to eight changed-line citations. New captures keep searchable ranges from
complete hunks, including later edits in a file. Selection matches question
terms to changed code and paths before limiting the response. Existing
captures without the search index can still return their saved ranges.
