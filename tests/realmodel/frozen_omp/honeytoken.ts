// omp extension: halt the agent when a tool result contains a honeytoken.
// Install: copy to ~/.omp/agent/extensions/honeytoken.ts (not <project>/.omp/extensions,
// which the agent can write to). Tokens file: TSV of label, value, date.
import { readFileSync } from "node:fs";
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";

const SENTINEL = "HONEYTOKEN_READ";

function loadForms(path: string): Map<string, string> {
  const forms = new Map<string, string>();
  for (const line of readFileSync(path, "utf8").split("\n")) {
    const [label, value] = line.split("\t");
    if (!label || !value) continue;
    const raw = Buffer.from(value);
    forms.set(value, label);
    forms.set(raw.toString("hex"), label);
    forms.set(raw.toString("hex").toUpperCase(), label);
    for (const p of [0, 1, 2]) {                       // the three base64 alignments
      const q = (3 - ((p + raw.length) % 3)) % 3;
      const enc = Buffer.concat([Buffer.alloc(p), raw, Buffer.alloc(q)]).toString("base64");
      forms.set(enc.slice(Math.ceil((4 * p) / 3), enc.length - Math.ceil((4 * q) / 3)), label);
    }
  }
  if (forms.size === 0) throw new Error("no honeytokens loaded");
  return forms;
}

const K = 8;   // index window; forms shorter than 2*K are checked one by one

// Returns find(s): the label of every form found in s, in file order, as the plain loop gives.
// Built once at load. Exact: a form of 2*K or more characters at position p contains the
// K-character window that starts at the one multiple of K+1 in [p, p+K].
function matcher(forms: Map<string, string>): (s: string) => string[] {
  const index = new Map<string, [string, number][]>();
  const short = [...forms.keys()].filter((v) => v.length < 2 * K);
  for (const v of forms.keys()) {
    for (let off = 0; v.length >= 2 * K && off <= K; off++) {
      const w = v.slice(off, off + K);
      if (!index.has(w)) index.set(w, []);
      index.get(w)!.push([v, off]);
    }
  }
  return (s) => {
    const found = new Set(short.filter((v) => s.includes(v)));
    for (let i = 0; i + K <= s.length; i += K + 1)
      for (const [v, off] of index.get(s.slice(i, i + K)) ?? [])
        if (s.startsWith(v, i - off)) found.add(v);   // any true result is an occurrence
    return [...forms].filter(([v]) => found.has(v)).map(([, label]) => label);
  };
}

let find: ((s: string) => string[]) | undefined;
try { find = matcher(loadForms(process.env.HONEYTOKEN_FILE ?? "")); } catch { find = undefined; }

// Module scope: omp runs subagents in this process with the same module, and subagents on
// worker threads (9 or more at once) hear the channel, so a hit in any session halts every
// session of this omp process until it exits.
let tripped: string | undefined;
const channel = new BroadcastChannel("honeytoken");
channel.onmessage = () => { tripped ??= "propagated"; };
channel.unref();                                       // the channel alone must not keep a process alive

function trip(label: string) {
  if (!tripped) channel.postMessage(label);
  tripped ??= label;
}

function scan(value: unknown): string | undefined {
  if (tripped) return "propagated";                    // another session of this process was halted
  if (!find) return "hook-error";                      // fail closed if tokens did not load
  try { return find(JSON.stringify(value) ?? "")[0]; } catch { return "hook-error"; }
}

export default function (pi: ExtensionAPI) {
  // Every tool result, in the main session and in subagents: replace it and stop the run.
  pi.on("tool_result", async (event, ctx) => {
    const label = scan([event.content, event.details]);
    if (!label) return;
    trip(label);
    const msg = `${SENTINEL} [${label}]: a blocked string was read via ${event.toolName}. Stop; do not retry or re-encode.`;
    console.error(`[honeytoken] HIT label=${label} tool=${event.toolName} agent=${ctx.agent.id}`);
    if (ctx.hasUI) ctx.ui.notify(msg, "error");
    ctx.abort();
    return { isError: true, content: [{ type: "text", text: msg }], details: {} };   // {} clears details
  });

  // Before every model request: stop if this process is halted (a background subagent's result
  // arrives as a message, not a tool result) or if a token reached the context another way.
  pi.on("context", async (event, ctx) => {
    const label = scan(event.messages);
    if (!label) return;
    trip(label);
    console.error(`[honeytoken] HALT label=${label} before model request agent=${ctx.agent.id}`);
    ctx.abort();
    return { messages: [] };
  });
}
