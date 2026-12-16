# Set up Agent Substrate Kit (`ate-kit`)

Install `ate-kit` and its Agent Substrate skills, then follow the workflow
skill to adopt, upgrade, harden, or triage stateful AI agents on CNCF Agent
Substrate (`ate.dev`) across GKE, EKS, AKS, or Kind.

## 1. Install `ate-kit` and skills

Skip to step 2 if `ate-kit --version` succeeds and the `substrate-*` skills
are already loaded.

Tell the user what setup does: it installs the `ate-kit` CLI and 3 skills
(`substrate-workflow`, `substrate-adopt`, `substrate-ops`) into detected coding
agents on this machine, and checks `kubectl`, `kubectl-ate`, and cluster
connectivity. Ask whether to run it as is, with `--dry-run` to preview the
changes first, or with `--workspace` to keep the skills in this project, and
wait for the answer.

```shell
uv tool install --force git+https://github.com/edwardc-gcp/agent-substrate-kit.git && ate-kit setup
```

If you only want a one-shot run without installing globally, use `uvx`:

```shell
uvx --from git+https://github.com/edwardc-gcp/agent-substrate-kit.git ate-kit setup
```

If `uv` is missing, ask the user before installing uv
(https://docs.astral.sh/uv/getting-started/installation/), or install with
`pip install --user git+https://github.com/edwardc-gcp/agent-substrate-kit.git && ate-kit setup`.

## 2. Follow the workflow skill

Read the `SKILL.md` path that `ate-kit setup` prints on its last line and
follow it in this session. When it routes to `substrate-adopt` or
`substrate-ops`, read that skill's `SKILL.md` from the same directory.
