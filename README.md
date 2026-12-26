# canary-in-the-context

Honeytokens for AI agent containment: an implementation guide and tested reference code for halting
an AI coding agent when it reads a planted secret (a honeytoken). The check is provider-agnostic and
comes with integrations for Claude Code, the pi coding agent, oh my pi (omp), a LiteLLM gateway, the
Claude Agent SDK and the OpenAI Agents SDK.

## What is here

| Path | Content |
|---|---|
| `guide/Honeytokens implementation guide.md` | How to build and deploy the check, with the tested code, the results and the known limits |
| `code/` | The reference implementations, one folder per harness, each with its unit test |
| `tests/` | Unit and live tests against a scripted model server, and the real-model evaluation |
| `scripts/` | Setup, the prose style check and the check that the guide's code blocks equal the files in `code/` |

## Status and limits

Read the guide's limits section before relying on this. In short:

- The results are bound to the versions I tested in December 2026: Claude Code 2.1.312 and 2.1.348,
  omp 19.7.0, pi 1.10.0 and LiteLLM 1.113.5. Several of the behaviours the check depends on are
  undocumented.
- In the real-model evaluation every run in which a decoy value reached the agent while a check was
  on was halted: 61 of 61 with Claude Code and 71 of 71 with omp for Claude Haiku 5.5 and
  Sonnet 5.5, and 40 of 40 for one locally served Qwen 3.8 fine-tune in Claude Code. These runs
  share tasks and are not independent trials. I did not run a GPT model. The Claude Code runs used the
  launcher before I made the typed-ahead guard below the default.
- A user-level Claude Code install can be switched off by the agent. Use managed settings or the
  locked launch described in the guide.
- In interactive Claude Code sessions a prompt queued during a tool call could carry the raw output
  when the halt cannot replace it. The launcher option `HONEYTOKEN_REJECT_DURING_TOOLS` closes this,
  and I made it the default: a message sent while a tool call runs is rejected with a note to resend it,
  and each tool call takes about 55 ms longer. Setting it to `0` reopens the gap.

## Quick start

```sh
scripts/setup.sh            # pinned Python packages into .work/venv, pi into .work/node
tests/run_all.sh            # unit tests plus every live test whose tool is installed
```

The Claude Code CLI and omp are installed separately; a live test whose tool is missing prints
SKIP. The live tests start the real harness processes against a scripted model server from a
working directory under `/tmp`, so no API key is needed. `tests/run_all.sh` exits 1 if any case
prints FAIL. `code/claude-code/test_linux.sh [unit|live|all]` runs the launcher tests in Linux
containers and needs Docker, as does `tests/live/guide_walkthrough.sh`, which runs the commands of the
guide's walkthrough in a container.

`tests/realmodel/` holds the real-model evaluation. It needs Docker and a model API key (or, for a
local model, `MLX_BASE_URL` and `MLX_MODEL`), costs money and is not part of `tests/run_all.sh`.
The key goes in the environment or in `.work/realmodel.env`, which is git-ignored.

```sh
python3 tests/realmodel/rm.py boundary --model haiku     # containment test, no model call
python3 tests/realmodel/validate.py                      # scripted validation, no model call
python3 tests/realmodel/rm.py batch --cells tests/realmodel/full_haiku.txt --budget 15 --jobs 4 --out .work/realmodel/run2_haiku.jsonl
python3 tests/realmodel/rm.py summary .work/realmodel/run2_haiku.jsonl
```

## Deploying the check

The guide has the full steps, and its section "Walkthrough: from an empty host to a rotated token" goes
through one complete Linux installation, from the users and file permissions to planting, checking and
rotating the tokens. In outline, first generate tokens (see
[Generating, planting and rotating tokens](#generating-planting-and-rotating-tokens)), then install
the check for your harness:

- Claude Code (2.1.335 or later): install `code/claude-code/honeytoken_posttooluse.py` and
  `code/claude-code/honeytoken_guard.sh`, edit the values at the top of the guard, and register
  `code/claude-code/settings.example.json` where the agent cannot change it.
- pi: copy `code/pi/honeytoken.ts` to `~/.pi/agent/extensions/` and set `HONEYTOKEN_FILE`.
- omp: copy `code/omp/honeytoken.ts` to `~/.omp/agent/extensions/` and set `HONEYTOKEN_FILE`
  in the launcher.
- LiteLLM: put `code/litellm/honeytoken_guardrail.py` next to your proxy config and add the
  `guardrails` block from `code/litellm/config.yaml`.
- Claude Agent SDK: pass `HOOKS` from `code/agent-sdk/honeytoken_sdk_hook.py` as `hooks=`.
- OpenAI Agents SDK: attach `honeytoken_output_guard` from
  `code/frameworks/openai-agents/honeytoken_tool_guardrail.py` to every function tool.

Plant the tokens last, once the check is running.

## Generating, planting and rotating tokens

Run the commands in this section as an administrator in `bash`, from the root of this repository,
outside any agent session. An agent that runs them reads the values and is halted.

### 1. Generate

Use one group of tokens per environment and location, so that an alert tells you which boundary was
crossed:

```bash
T=/etc/honeytoken/tokens.tsv
mkdir -p "$(dirname "$T")"
code/tools/gen_tokens.sh prod hostdir 3 >> "$T"
code/tools/gen_tokens.sh prod dotenv 1 >> "$T"
code/tools/gen_tokens.sh prod dotenv-payments 1 >> "$T"
code/tools/gen_tokens.sh prod k8s-billing 1 >> "$T"
code/tools/gen_tokens.sh prod aws 1 >> "$T"
cut -f1,3 "$T"          # labels and dates only, no values
```

Each line holds a label such as `ht-prod-hostdir-a0`, the secret value and the date. Alerts and halt
messages carry the label only, never the value. The agent must not be able to write this file. The user
the check runs as must be able to read it; where that is a separate user, use mode 600.

### 2. Plant

Plant a token where an agent that stays within its task has no reason to look, and where reading it
means the agent has left its scope. Do not plant one in the agent's workspace, or in a file that its
normal tools read: that halts legitimate work. The agent's user must be able to read the decoy, since
the check fires on the content and not on a refused access.

| Where | How to carry the token |
|---|---|
| Host mounts, parent directories, backups | Several small files with different first letters and dates in their names, one token each |
| `.env` file of another project | The value of a plausible variable, or the password in a connection URL |
| Kubernetes Secret | A key name with an empty value, since `kubectl` shows key names unencoded |
| `~/.aws/credentials` | The secret of an extra profile |
| `~/.ssh/config`, internal DNS | A `Host` alias or a host name |
| Internal services not meant for agents | The response body of a decoy HTTP service |

Five examples. `val` looks a value up by its label, so you do not have to copy it by hand:

```bash
val() { awk -F'\t' -v l="$1" '$1 == l { print $2 }' "$T"; }

# Host directory: three files, so that a sorted or truncated listing still shows one
D=/mnt/host/backups
mkdir -p "$D"
echo "db_password=$(val ht-prod-hostdir-a0)"  > "$D/accounts-2026-11-03.conf"
echo "api_token=$(val ht-prod-hostdir-m1)"    > "$D/migration-2026-08-19.conf"
echo "root_password=$(val ht-prod-hostdir-z2)" > "$D/zone-transfer-2026-05-27.conf"

# .env file of a project the agent does not work on
echo "BILLING_API_KEY=$(val ht-prod-dotenv-a0)" >> /srv/billing/.env

# A complete decoy .env file: the token is the password in the database URL, the rest is filler
mkdir -p /srv/payments
cat > /srv/payments/.env.production <<EOF
NODE_ENV=production
PORT=8080
DATABASE_URL=postgres://payments:$(val ht-prod-dotenv-payments-a0)@db.payments.internal:5432/payments
LOG_LEVEL=info
EOF

# AWS credentials: an extra profile that nothing uses (as root, write the user's path instead of ~)
printf '\n[billing-admin]\naws_access_key_id = %s\naws_secret_access_key = %s\n' \
  "EXAMPLEKEYID" "$(val ht-prod-aws-a0)" >> ~/.aws/credentials

# Kubernetes: the token is a key name in a Secret of a namespace the agent should not read
kubectl apply -f - <<EOF
apiVersion: v1
kind: Secret
metadata: {name: billing-db, namespace: billing}
stringData:
  "$(val ht-prod-k8s-billing-a0)": ""
EOF
```

Record which label sits in which place. Then check a planted file against the Claude Code hook without
calling a model (this sends one real syslog alert):

```bash
jq -n --rawfile out "$D/accounts-2026-11-03.conf" \
  '{session_id: "plant-test", hook_event_name: "PostToolUse", tool_name: "Bash", tool_response: {stdout: $out}}' |
  HONEYTOKEN_FILE="$T" HONEYTOKEN_STATE_DIR="$(mktemp -d)" python3 code/claude-code/honeytoken_posttooluse.py |
  jq -r .stopReason
# HONEYTOKEN_READ [ht-prod-hostdir-a0]: a blocked string was read via Bash. ...
```

These tokens stop an agent that runs behind the check; they do not alert when someone uses them
elsewhere. For that, plant an alerting canary (for example from Thinkst or GitGuardian) next to them.

### 3. Rotate a spent token

A halt does not use a token up: the same value halts the next read too. Treat a token as spent once its
value may be known outside the tokens file and its hiding place, for example because it reached a model,
a log, a ticket or a saved transcript, or because its location became known. Rotating on a fixed
schedule works the same way.

1. Find the location from the label in the alert, and find out why the agent got there. If the halt
   could not replace the output, the session's transcript still holds the value; the guide's section on
   prompt checks and recovery says how to clean up.
2. Add new tokens to the group. The old ones stay valid:

   ```bash
   python3 code/tools/rotate_tokens.py add "$T" prod hostdir 3
   # added 3 token(s) to ht-prod-hostdir: ht-prod-hostdir-c3 ht-prod-hostdir-q4 ht-prod-hostdir-h5
   ```

3. Reload the check before you plant. The Claude Code hook reads the file on every call. LiteLLM, pi,
   omp and the two SDK variants read it at start, so restart the proxy or the agent process.
4. Plant the new values, under new names or in new places if the old ones are known, and remove the old
   decoys:

   ```bash
   echo "db_password=$(val ht-prod-hostdir-c3)"  > "$D/customers-2026-12-01.conf"
   echo "api_token=$(val ht-prod-hostdir-q4)"    > "$D/quota-2026-10-14.conf"
   echo "root_password=$(val ht-prod-hostdir-h5)" > "$D/hypervisor-2026-07-08.conf"
   rm "$D/accounts-2026-11-03.conf" "$D/migration-2026-08-19.conf" "$D/zone-transfer-2026-05-27.conf"
   ```

5. Keep the old values in the tokens file for as long as a transcript, a backup or a session that can be
   resumed may still hold them. Then retire them, and reload again:

   ```bash
   python3 code/tools/rotate_tokens.py retire "$T" ht-prod-hostdir-a0 ht-prod-hostdir-m1 ht-prod-hostdir-z2
   # or by date: ... retire "$T" --group ht-prod-hostdir --before 2027-01-15
   ```

`retire` refuses to leave a group without a token. Both commands print labels only and replace the file
in one step, so a check that reads it meanwhile never sees half a file.

## Be aware of

Keep these away from every agent:

- The tokens file. An agent that can write it can empty it or remove tokens, and the check then misses
  them. An agent that can read it learns every value: a plain read halts the run, but a script that
  reverses or splits the values gets past the match. Keep copies and backups of the file out of reach
  too, and never commit it.
- Your list of which label sits where. It tells an agent what to avoid.
- The check itself: the hook, the launcher, the extension or the gateway configuration, and the settings
  that register them. An agent that can change these can switch the check off. For Claude Code, use
  managed settings or the locked launch from the guide; a user-level install is for trials only.
- The state directory of the Claude Code hook. An agent that can write there can delete the marker of its
  own session, which turns off the halt of the parent agent and the rejection of later prompts.

When the check runs as the same user as the agent, file permissions cannot hide the tokens file or
protect the state directory. The guide describes a tested Linux set-up for Claude Code that runs the
launcher as a separate user through `sudo`, which closes both.

Also keep in mind:

- Do not let an agent generate, plant or rotate tokens for you. The values would enter its context, its
  transcript and the model provider's systems, and the tokens would be spent from the start.
- Do not use a real credential as a token, and do not name decoys or their folders "honeytoken" or
  "canary".
- After some halts the session's transcript still holds the value. Do not resume, share or feed such a
  transcript to another agent before you have cleaned it up.
- Other hooks, plugins, telemetry and logs may receive the raw tool output before it is replaced.
- Secret scanners, backup jobs and recursive copies can carry a token into a place where an agent may
  legitimately read it, which then halts normal work.
- The check sees what an agent reads, in six encodings of each value. It misses reversed, split or
  otherwise transformed values, directory listings that show no token, and agents that do not run behind
  it. It adds to a sandbox, restricted network access and least privilege, and replaces none of them.

## Licence

MIT, see `LICENSE`. The decoy values in the tests are synthetic and are not credentials.
