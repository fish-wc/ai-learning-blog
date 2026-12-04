---
name: claw-iot-deploy
description: Build a specified branch via MiFlow and release it to the xiaoai-claw iot 评测/ptr preview deploy space (xiaoai-claw-iot), then verify health — end to end. Use this skill whenever the user asks to "部署到 iot 评测环境", "部署到 iot ptr 环境", "deploy iot to eval/ptr", or to build and release the iot-control branch to the xiaoai-claw iot preview space. Always confirms environment / branch / version with the user before any build or release action.
---

# Deploy to xiaoai-claw-iot eval environment

This skill builds a specified branch via MiFlow and releases it to the `xiaoai-claw-iot` Matrix preview deploy space, then verifies health. It is a real deployment to a **shared** preview environment — every build and release costs time and affects other testers, so the confirmation gate below is mandatory, not bureaucratic.

All tool calls go through the `devx-mcp` MCP server.

## Hard rule: confirm before any write action

Before calling `miflow_run_pipeline` or `matrix_fast_deploy`, present a confirmation block to the user and wait for explicit approval. Deploying the wrong branch or tag to a shared eval space wastes a build, breaks other people's tests, and is awkward to undo. The gate exists because branch names, commit SHAs, and image tags are easy to mistype and the consequences are real — a wrong-tag deploy silently overwrites what another tester is mid-session on.

The confirmation block must contain exactly these three items, resolved from **live data** (not from memory or session context):

- **目标环境** — resolved from `get_deploy_space_by_app_id`: the space named `xiaoai-claw-iot`. Print its `deploy_id`, `env`, `cluster`, and the tag currently running (`currentDeployVersionMainContainerTag`).
- **分支** — the branch to build.
- **版本** — the commit SHA behind that branch, and the image tag that will be produced/deployed.

If the user has not named a branch, ask. Do **not** infer the branch from the current git session without confirming — they may want a different branch than the one you happen to be on.

Do not proceed until the user replies with explicit approval ("确认" / "go" / "yes"). If they hesitate or ask to change something, re-resolve and re-confirm. No silent best-effort deploys.

## Fixed parameters (xiaoai-claw app)

- `app_id`: 365052
- `project_id` (iamTreeId): "513494"
- deploy space name: `xiaoai-claw-iot` — expected `deploy_id`: 102226. **Always re-resolve by name**; if the resolved id ≠ 102226, STOP and tell the user the mapping changed before doing anything else.
- env: preview
- cluster: `alicn-bj-claw-prod` (region chn-beijing)
- image: `micr.cloud.mioffice.cn/xiaoai-claw/xiaoai-claw`
- MiFlow `pipeline_id`: `beb84e7a-c77b-44db-9966-18693eca34b9` (the pipeline attached to this deploy space)
- image tag convention for this space: `personal-<8-char-shortsha>` (e.g. `personal-d9f5b911`)

This skill targets ONLY `xiaoai-claw-iot` (preview). Never deploy to `xiaoai-claw-prod-kata` (deploy_id 99144, production) or any other space through this skill — production release goes through the devx approval workflow, not here.

## Workflow

### 0. Resolve and verify the target space (read-only)
Call `get_deploy_space_by_app_id(app_id=365052, project_id="513494", with_instance_status=true)`.
Find the entry whose `name == "xiaoai-claw-iot"`. Confirm:
- `id` == 102226 — if not, stop and surface the discrepancy to the user.
- `status` == "running".
- Note `currentDeployVersionMainContainerTag` (the currently-running tag — needed as the rollback reference later).
- Note `matrixDeployInfo.branch` and `commit_id` (what is running right now).

### 1. Resolve the branch + version to deploy
Get the branch the user wants. Resolve its HEAD commit (via local git, or ask the user for the commit SHA / tag). Compute the expected image tag: `personal-` + first 8 chars of the commit SHA. Sanity-check the prefix length against the existing tag noted in step 0 (this space uses 8-char prefixes).

### 2. Confirm gate
Present the confirmation block (目标环境 / 分支 / 版本, all from live data) and wait for explicit approval. This is the cheapest point to catch a mistake — honor it.

### 3. Build via MiFlow
First check `miflow_get_execution_records(project_id="513494", pipeline_id="beb84e7a-c77b-44db-9966-18693eca34b9")` — pushes to the branch may have already auto-triggered a build. If a build for this exact commit is already running or recently succeeded, reuse it and skip re-triggering.

Otherwise call:
`miflow_run_pipeline(project_id="513494", pipeline_id="beb84e7a-c77b-44db-9966-18693eca34b9", branch=<branch>, run_message="deploy iot eval: <branch> @ <shortsha>")`.

Track the run:
- `miflow_get_execution_records(...)` → take the latest `pipeline_run_id` (the `id` field).
- `miflow_get_pipeline_run_state(project_id, pipeline_id, pipeline_run_id)` → read task statuses; if a task failed, capture its `id` and `podName`.
- On failure: `miflow_get_task_logs(project_id, pipeline_id, pipeline_run_id, task_id, pod_name, failed_only=true)` → show the failed steps to the user. Offer `miflow_retry_task` only after the user decides; do not auto-retry.

### 4. Confirm the new image tag exists
Call `matrix_list_image_tags(image="micr.cloud.mioffice.cn/xiaoai-claw/xiaoai-claw", project_id="513494", commitSha=<short or full sha>)` (or `search=<tag>`).
Verify the tag `personal-<shortsha>` is present. Right after a build finishes, the tag may take a moment to register — retry once before concluding it's missing. Never deploy a tag that doesn't exist in the registry.

### 5. Release to the deploy space
Call:
```
matrix_fast_deploy(
  deploy_id="102226",
  project_id="513494",
  tag=<new tag>,
  reason="<short reason, ≤100 chars>",
  deploy_config=[{"cluster_name":"alicn-bj-claw-prod","percentage":1}]
)
```
`percentage: 1` = 100% rollout. This is a single-replica eval space, so full rollout is correct — do not attempt a partial canary.

### 6. Verify
- `matrix_get_deploy_status(deploy_id="102226", project_id="513494")` — wait until the release reports complete.
- `matrix_get_deploy_units(deploy_id="102226", project_id="513494")` → take `deploy_unit_id`.
- `matrix_get_pod_list(deploy_id, deploy_unit_id, project_id)` → take a `pod_name`.
- `matrix_exec_curl_health(deploy_id, deploy_unit_id, pod_name, port="18789", path="healthz", project_id)` — expect HTTP 200.
- If health fails, read startup logs with `matrix_get_pod_log_file` (use `matrix_get_pod_log_tree` first to find the log path) before deciding to roll back.

### 7. Rollback on failure
If health checks fail or the pod is crash-looping:
- `matrix_list_deploy_versions(deploy_id="102226", project_id="513494")` → find the `version_id` of the previous version (the one before the tag you just deployed; you noted the prior running tag in step 0).
- `matrix_deploy_rollback(deploy_id="102226", version_id=<previous>, project_id="513494", reason="iot eval health check failed after deploy of <tag>")`.
- Re-verify health on the rolled-back version.

## Report back
When done, report concisely: branch + commit + tag deployed, `deploy_id`, final health status, and the previous tag (kept as rollback reference). If you rolled back, say so plainly — do not hedge.
