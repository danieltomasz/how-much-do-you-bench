---
name: platform-work
description: Recipes for any task about where and how things run, in any tool - infrastructure as code, clusters, images, shell scripts, scheduling, CI, access and secrets. Use before you read or change any of these.
---
# Platform work

## After every edit, run the checker

| File | Command |
|---|---|
| `*.tf` | `tofu validate` (or `terraform validate`) in that folder |
| `*.sh` | `bash -n script.sh` |
| manifests | `kubectl apply --dry-run=server -f <folder>` |
| `*.py` | `python -m py_compile file.py` |
| anything else | the project's own build, lint or test: see README, Makefile, package.json, CI files |

If a file contains `\"` where a plain `"` belongs, you escaped it by mistake. Fix it.

## Terraform

- Point to other resources by reference, never by typed id or IP range.
- Follow the whole path of the traffic: listener, target, health check, security
  groups on both sides, outgoing rules, subnets, routes.
- Change only what is asked. What is private stays private.

## Any other tool

- Read its `--help` and the config that is there before you change anything.
- Ask the running system for its state. Files can be out of date.
- Use its dry run, plan or validate command first, if it has one.

## Kubernetes

- The cluster is the truth. The files may miss things. List every kind:
  ```bash
  kubectl api-resources --verbs=list --namespaced -o name | xargs -n1 kubectl get -n NS --ignore-not-found --show-kind
  ```
- Look for the old name inside objects too: service addresses, role bindings,
  network policies, config values.
- Data in a volume does not move with a manifest. Stop the writer, copy the
  data, compare the files, and only then delete the old volume. Delete last.
- Copy secrets inside the cluster. Never write them to files.
- At the end apply the files again. Nothing may break or come back.

## Docker

- Deleting a file in a later step does not remove it from the image. `ARG`,
  `ENV` and `COPY` stay in layers and history.
- Use a secret only in a build stage you do not ship, and copy only the result.
- After the build, search every layer and the image config for the secret.
- A changed input must lead to a new result, not to an old cached layer.

## Bash

- Quote variables. Handle no matches, spaces in names and a second run.
- `find -mtime +7` means 8 days or more. Use `-maxdepth 1` to stay in one folder.
- Test on a copy, or with the script that rebuilds the starting state.
