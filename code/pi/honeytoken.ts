// pi extension: halt the agent when a tool result contains a honeytoken.
// Install: copy to ~/.pi/agent/extensions/honeytoken.ts (not a project directory,
// which the agent can write to). Tokens file: TSV of label, value, date.
import { readFileSync } from "node:fs";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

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

export default function (pi: ExtensionAPI) {
  let find: ((s: string) => string[]) | undefined;
  try { find = matcher(loadForms(process.env.HONEYTOKEN_FILE ?? "")); } catch { find = undefined; }

  pi.on("tool_result", async (event, ctx) => {
    let label: string | undefined;
    try {
      if (!find) label = "hook-error";                 // fail closed if tokens did not load
      else {
        const text = JSON.stringify([event.content, event.details, event.structuredContent]) ?? "";
        if (text.includes(`${SENTINEL} [`)) label = "propagated";   // a child pi process was halted
        label = find(text)[0] ?? label;                // first form in file order, as before
      }
    } catch { label = "hook-error"; }
    if (!label) return;
    const msg = `${SENTINEL} [${label}]: a blocked string was read via ${event.toolName}. Stop; do not retry or re-encode.`;
    console.error(`[honeytoken] HIT label=${label} tool=${event.toolName}`);
    if (ctx.hasUI) ctx.ui.notify(msg, "error");
    ctx.abort();
    return { isError: true, content: [{ type: "text", text: msg }], details: undefined, structuredContent: undefined };
  });
}
