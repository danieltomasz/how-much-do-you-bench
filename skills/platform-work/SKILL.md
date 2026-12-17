---
name: platform-work
description: Recipes for any task about where and how things run, in any tool - infrastructure as code, clusters, images, git history, servers, containers, SSH, shell scripts, CI, access and secrets. Use before you read or change any of these.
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
- New address for the same thing (rename, `count` to `for_each`, into a module): write
  one `moved` block per old address. The plan must show 0 to destroy.

## Kubernetes

- The cluster is the truth. The files may miss things. List every kind:
  ```bash
  kubectl api-resources --verbs=list --namespaced -o name | xargs -n1 kubectl get -n NS --ignore-not-found --show-kind
  ```
- Live settings can be newer than the files. First run `kubectl diff -f <folder>`.
  Put every live value that differs into the files, or your `apply` puts the old
  value back. Do this before the first edit.
- Look for the old name inside objects too: service addresses, role bindings,
  network policies, config values.
- Data in a volume does not move with a manifest. Stop the writer, copy the
  data, compare the files, and only then delete the old volume. Delete last.
- Copy secrets inside the cluster. Never write them to files.
- Bigger disk: look at `allowVolumeExpansion` of the storage class. If true, raise the
  request on the claim. If not, make a new claim and copy. The claim template of a
  StatefulSet cannot change: patch each claim, `kubectl delete sts X --cascade=orphan`,
  apply the new file. Done when `status.capacity` shows the new size, not the request.
- Deleting a claim waits until no pod uses it. Scale down first, use `--timeout=30s`.
- At the end apply the files again. Nothing may break or come back. Compare the live
  config and secrets with a copy from before.

## Docker

- Deleting a file in a later step does not remove it from the image. `ARG`,
  `ENV` and `COPY` stay in layers and history.
- Use a secret only in a build stage you do not ship, and copy only the result.
- After the build, search every layer and the image config for the secret.
- A changed input must lead to a new result, not to an old cached layer.
- Small image: list the size per layer first. Build in one stage, and copy only what
  runs into a clean small base: no compilers, caches, tests, sources or dev packages.
  `chown` or `chmod` in a later step stores the files twice: use `COPY --chown`.
- Then run the real command in the new image, as its own user. Check shared libraries,
  certificates, time zones, data files, entrypoint, and env as before.

## Git history

- Look everywhere: `git for-each-ref`, `git stash list`, `git log --all -S'<secret>'`,
  commit and tag messages. Look for every form of it, such as base64.
- `pip install git-filter-repo`, then replace the text. Do not drop files or commits
  that have other content:
  ```bash
  printf '%s==>REMOVED\n' "$SECRET" > /tmp/rules
  git filter-repo --force --replace-text /tmp/rules --replace-message /tmp/rules
  git reflog expire --expire=now --all && git gc -q --prune=now
  git cat-file --batch-all-objects --batch | grep -caF "$SECRET"   # must be 0
  ```
- It removes the remote `origin`: note the URL before and put it back. Never push.
- Compare with before: refs, number of commits per branch, authors, dates, files that
  are not in git. Delete your backups and `/tmp/rules`.

## Server or container you cannot reach

- Try the real connection first (`ssh -v`), then go from outside to inside: is it
  running, address, route and firewall, is the service on and listening on that port.
- SSH: `sshd -t` finds errors, `sshd -T` shows what really counts. In `sshd_config.d`
  the first value wins. Read the server's log. Check `AllowUsers`, `AuthorizedKeysFile`,
  the shell of the user, and owner and mode of home (not writable for others), `.ssh`
  (700) and `authorized_keys` (600).
- After each fix try the real connection again, until it works. There can be five faults.
- Do not make it less safe to make it work: no root login, passwords or open firewall.
- It must survive a restart: enable the service, change the file and not only the
  running state, restart, and connect again.

## Bash

- Quote variables. Handle no matches, spaces in names and a second run.
- `find -mtime +7` means 8 days or more. Use `-maxdepth 1` to stay in one folder.
- Test on a copy, or with the script that rebuilds the starting state.

## Any other tool

- Read its `--help` and the config that is there before you change anything.
- Ask the running system for its state. Files can be out of date.
- Use its dry run, plan or validate command first, if it has one.
