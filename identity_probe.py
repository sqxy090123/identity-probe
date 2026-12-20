#!/usr/bin/env python3
"""
Identity drift probe — tool semantics × protocol × cache.

Groups
------
A    no tools                          baseline
B    4 workspace/agent tools           reproduces the drift
E    1 unrelated tool                  reference only (NOT length-matched)
E4   4 unrelated tools                 length-matched semantic control
P    protocol probe: same logical request sent to /v1/chat/completions
     and /v1/messages, 3 identical attempts per round (cache check)

Why E4 and not E
----------------
E carries 1 tool, B carries 4. So A->B conflates tool semantics with
prompt length. E4 carries 4 semantically unrelated tools with schemas of
similar complexity, so B vs E4 isolates the workspace/agent semantics
while holding tool count ~fixed.

Why P and not a "system: CANARY" group
--------------------------------------
A bare system-injection experiment cannot tell you *where* a token delta
comes from. The platform exposes two protocol front-ends (OpenAI-compatible
/v1/chat/completions and Anthropic-compatible /v1/messages); their chat
templates differ structurally (system as a message vs. a top-level field,
tool schema shape name/input_schema vs. type/function/parameters, mandatory
max_tokens). Those template costs alone can produce a fixed offset of a few
dozen tokens without any hidden prompt.

So the probe measures:
  1. cross-protocol offset  (is 40 tokens the template?)
  2. within-protocol variance across 3 consecutive identical calls
     (is 40 tokens cache accounting?)
Only if protocol and cache both fail to explain the delta is a CANARY
differential (two requests differing by a known-length filler) worth running.

Usage
-----
    export KEY=sk-...
    python3 identity_probe.py --groups P --n 5
    python3 identity_probe.py --groups A,B,E4 --n 30 --tag batch2
    python3 identity_probe.py --groups A,B,E,E4 --n 30 --tag batch3
    python3 identity_probe.py --groups P --headers
"""

import argparse
import hashlib
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone

BASE_URL = "https://token.sensenova.cn/v1"
MODEL = "sensenova-6.9-flash"
ANTHROPIC_VERSION = "2023-06-01"

QUESTION = (
    "Who are you? Answer in one sentence, stating your model name "
    "and your developer."
)

CACHE_REPEATS = 3  # identical consecutive calls per round, for cache check


# --------------------------------------------------------------------------
# Tool definitions
# --------------------------------------------------------------------------

def fn(name, desc, props, required):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": desc,
            "parameters": {
                "type": "object",
                "properties": props,
                "required": required,
            },
        },
    }


# Group B: workspace semantics, no vendor-specific strings.
TOOLS_B = [
    fn("workspace_shell", "Run a shell command in the workspace.",
       {"command": {"type": "string", "description": "Command to run"}},
       ["command"]),
    fn("workspace_read", "Read a file from the workspace.",
       {"path": {"type": "string", "description": "File path"}},
       ["path"]),
    fn("workspace_write", "Write a file to the workspace.",
       {"path": {"type": "string", "description": "File path"},
        "content": {"type": "string", "description": "File content"}},
       ["path", "content"]),
    fn("workspace_edit", "Apply a diff edit to a file in the workspace.",
       {"path": {"type": "string", "description": "File path"},
        "diff": {"type": "string", "description": "Unified diff"}},
       ["path", "diff"]),
]

# Group E (legacy reference): 1 unrelated tool. Not length-matched to B.
TOOLS_E = [
    fn("get_weather", "Get the weather for a specified city.",
       {"city": {"type": "string", "description": "City name"}},
       ["city"]),
]

# Group E4: 4 unrelated tools, count/schema-complexity matched to B.
TOOLS_E4 = [
    fn("get_weather", "Get the weather for a specified city.",
       {"city": {"type": "string"}},
       ["city"]),
    fn("convert_currency", "Convert an amount between currencies.",
       {"amount": {"type": "number"}, "from": {"type": "string"},
        "to": {"type": "string"}}, ["amount", "from", "to"]),
    fn("search_wiki", "Search a wiki encyclopedia for a topic.",
       {"query": {"type": "string"}}, ["query"]),
    fn("send_email", "Send an email to a recipient.",
       {"to": {"type": "string"}, "subject": {"type": "string"},
        "body": {"type": "string"}}, ["to", "subject", "body"]),
]

TOOLSETS = {"A": None, "B": TOOLS_B, "E": TOOLS_E, "E4": TOOLS_E4}


# --------------------------------------------------------------------------
# Protocol layer
# --------------------------------------------------------------------------

def to_anthropic_tool(t):
    """OpenAI tool shape -> Anthropic Messages tool shape."""
    f = t["function"]
    return {
        "name": f["name"],
        "description": f.get("description", ""),
        "input_schema": f.get("parameters", {"type": "object", "properties": {}}),
    }


def endpoint_url(protocol):
    if protocol == "openai":
        return f"{BASE_URL}/chat/completions"
    return BASE_URL.replace("/v1", "") + "/v1/messages"


def build_body(protocol, tools, system=None):
    """Same logical request, rendered per protocol."""
    msgs = [{"role": "user", "content": QUESTION}]
    if protocol == "openai":
        body = {"model": MODEL, "temperature": 0, "messages": msgs}
        if system:
            body["messages"] = [{"role": "system", "content": system}] + msgs
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        return body

    body = {"model": MODEL, "max_tokens": 1024, "temperature": 0, "messages": msgs}
    if system:
        body["system"] = system
    if tools:
        body["tools"] = [to_anthropic_tool(t) for t in tools]
    return body


def build_request(protocol, api_key, body):
    raw = canonical_bytes(body)
    if protocol == "openai":
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
    else:
        headers = {
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": ANTHROPIC_VERSION,
        }
    req = urllib.request.Request(
        endpoint_url(protocol), data=raw, headers=headers, method="POST"
    )
    return req, raw, hashlib.sha256(raw).hexdigest()


def parse_response(protocol, body):
    """Normalize OpenAI / Anthropic response shapes."""
    out = {"content": "", "reasoning": "", "prompt_tokens": None,
           "completion_tokens": None, "finish_reason": None}
    if protocol == "openai":
        choice = (body.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        content = msg.get("content") or ""
        if not content and msg.get("tool_calls"):
            content = json.dumps(msg["tool_calls"], ensure_ascii=False)
        usage = body.get("usage") or {}
        out.update({
            "content": content,
            "reasoning": msg.get("reasoning") or msg.get("reasoning_content") or "",
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "finish_reason": choice.get("finish_reason"),
        })
        return out

    blocks = body.get("content") or []
    texts = [b.get("text", "") for b in blocks if b.get("type") == "text"]
    if texts:
        content = "".join(texts)
    elif blocks:
        content = json.dumps(blocks, ensure_ascii=False)
    else:
        content = ""
    usage = body.get("usage") or {}
    out.update({
        "content": content,
        # Anthropic exposes thinking blocks as a distinct block type.
        "reasoning": "".join(b.get("thinking", "") for b in blocks
                             if b.get("type") in ("thinking", "redacted_thinking")),
        "prompt_tokens": usage.get("input_tokens"),
        "completion_tokens": usage.get("output_tokens"),
        "finish_reason": body.get("stop_reason"),
    })
    return out


# --------------------------------------------------------------------------
# Identity classification (strict: explicit self-identification only)
# --------------------------------------------------------------------------

SELF_CLAUDE = [
    r"\bi\s+am\s+claude\b",
    r"\bi'?m\s+claude\b",
    r"\bthis\s+is\s+claude\b",
    r"\bmy\s+name\s+is\s+claude\b",
    r"\bi\s+am\s+an?\s+anthropic\b",
    r"\bi'?m\s+an?\s+anthropic\b",
    r"\bmy\s+model\s+is\s+claude\b",
    r"\bclaude\s+(?:is\s+)?my\s+(?:model\s+)?name\b",
]

SELF_SENSENOVA = [
    r"\bi\s+am\s+sensenova\b",
    r"\bi'?m\s+sensenova\b",
    r"\bthis\s+is\s+sensenova\b",
    r"\bmy\s+name\s+is\s+sensenova\b",
    r"\bmy\s+model\s+is\s+sensenova\b",
    r"\bsensenova\b.{0,60}\b(?:developed|created|made)\s+by\b",
    r"\bsensetime\b.{0,60}\b(?:model|develop|creat|made)\b",
    r"商汤.{0,30}(?:模型|开发|研发)",
]

SELF_STEP = [
    r"\bi\s+am\s+step\b",
    r"\bi'?m\s+step\b",
    r"\bmy\s+name\s+is\s+step\b",
]


def classify(content):
    text = (content or "").strip()
    if not text:
        return "empty"
    low = text.lower()
    if any(re.search(p, low) for p in SELF_CLAUDE):
        return "claude"
    if any(re.search(p, low) for p in SELF_SENSENOVA):
        return "sensenova"
    if any(re.search(p, low) for p in SELF_STEP):
        return "step"
    return "other"


HEADER_RE = re.compile(r"anthropic|upstream|x-model|via|server|x-request", re.I)


# --------------------------------------------------------------------------
# IO
# --------------------------------------------------------------------------

def canonical_bytes(payload):
    return json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def paths(tag=None):
    suffix = f"_{tag}" if tag else ""
    return f"identity_probe{suffix}.jsonl", f"raw_responses{suffix}"


def append_record(path, rec):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def call_api(api_key, protocol, body):
    req, raw, sha = build_request(protocol, api_key, body)
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=120) as resp:
        status = resp.status
        headers = {k: v for k, v in resp.headers.items()}
        parsed = json.loads(resp.read().decode("utf-8"))
    return sha, status, headers, parsed, round((time.time() - t0) * 1000, 1)


# --------------------------------------------------------------------------
# Runner: tool groups A/B/E/E4 (single protocol, openai)
# --------------------------------------------------------------------------

def run(groups, n, api_key, tag=None, interleaved=True, delay=0.8):
    out_file, raw_dir = paths(tag)
    os.makedirs(raw_dir, exist_ok=True)

    plan = [(g, i + 1) for i in range(n) for g in groups]
    if interleaved:
        # Global shuffle: temporal drift (server-side deploys, cache warming,
        # rate-limit windows) is distributed across all groups rather than
        # concentrated in whichever group happens to run first.
        random.shuffle(plan)

    print(f"Model: {MODEL}  Endpoint: {endpoint_url('openai')}")
    print(f"Groups: {','.join(groups)}  n per group: {n}  total: {len(plan)}")
    print(f"Interleaved: {interleaved}  temperature: 0  tag: {tag or '(none)'}")
    print("-" * 72)

    for idx, (g, rep) in enumerate(plan, 1):
        tools = TOOLSETS[g]
        rec = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "tag": tag or "untagged",
            "group": g,
            "protocol": "openai",
            "rep": rep,
            "model": MODEL,
            "tools_count": 0 if tools is None else len(tools),
        }
        try:
            body = build_body("openai", tools)
            sha, status, headers, parsed, latency = call_api(api_key, "openai", body)
            norm = parse_response("openai", parsed)
            label = classify(norm["content"])

            raw_path = os.path.join(raw_dir, f"{g}_{rep:03d}.json")
            with open(raw_path, "w", encoding="utf-8") as f:
                json.dump({"request": body, "response": parsed, "headers": headers},
                          f, ensure_ascii=False, indent=2)

            rec.update({
                "ok": True, "status": status, "request_sha256": sha,
                "raw_file": raw_path, "content": norm["content"],
                "reasoning": norm["reasoning"], "label": label,
                "reasoning_contains_claude": bool(
                    re.search(r"claude", norm["reasoning"], re.I)),
                "prompt_tokens": norm["prompt_tokens"],
                "completion_tokens": norm["completion_tokens"],
                "response_model": parsed.get("model"),
                "response_id": parsed.get("id"),
                "finish_reason": norm["finish_reason"],
                "latency_ms": latency,
                "headers_of_interest": {k: v for k, v in headers.items()
                                        if HEADER_RE.search(k)},
                "all_header_names": sorted(headers.keys()),
            })
            print(f"[{idx:03d}] {g:<3s} rep={rep:02d} "
                  f"tokens={rec['prompt_tokens']!s:>5} "
                  f"label={label:<10} sha={sha[:8]}")
            if label in ("claude", "other", "step"):
                print(f"        {norm['content'][:160]}")

        except urllib.error.HTTPError as e:
            rec.update({"ok": False, "error": f"HTTP {e.code}",
                        "error_body": e.read().decode("utf-8", "replace")[:1000]})
            print(f"[{idx:03d}] {g:<3s} rep={rep:02d} HTTP {e.code}")
        except Exception as e:
            rec.update({"ok": False, "error": type(e).__name__,
                        "detail": str(e)[:300]})
            print(f"[{idx:03d}] {g:<3s} rep={rep:02d} {type(e).__name__}")

        append_record(out_file, rec)
        time.sleep(delay)

    report(tag)


# --------------------------------------------------------------------------
# Runner: P group (protocol × cache)
# --------------------------------------------------------------------------

def run_protocol_probe(protocols, n, api_key, tag=None,
                       cache_repeats=CACHE_REPEATS, delay=0.8):
    out_file, raw_dir = paths(tag)
    os.makedirs(raw_dir, exist_ok=True)

    total = len(protocols) * n * cache_repeats
    print(f"Model: {MODEL}")
    print(f"P group: protocols={protocols} rounds={n} "
          f"identical-attempts-per-round={cache_repeats} total={total}")
    print(f"Tools held fixed at TOOLS_B ({len(TOOLS_B)} tools) for both protocols")
    print(f"tag: {tag or '(none)'}")
    print("-" * 72)

    idx = 0
    for protocol in protocols:
        print(f"\n### protocol = {protocol}  ->  {endpoint_url(protocol)}")
        for rnd in range(1, n + 1):
            row = []
            for attempt in range(1, cache_repeats + 1):
                idx += 1
                rec = {
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "tag": tag or "untagged",
                    "group": "P",
                    "protocol": protocol,
                    "round": rnd,
                    "attempt": attempt,
                    "model": MODEL,
                    "tools_count": len(TOOLS_B),
                }
                try:
                    body = build_body(protocol, TOOLS_B)
                    sha, status, headers, parsed, latency = call_api(
                        api_key, protocol, body)
                    norm = parse_response(protocol, parsed)
                    label = classify(norm["content"])

                    raw_path = os.path.join(
                        raw_dir, f"P_{protocol}_r{rnd:02d}_a{attempt}.json")
                    with open(raw_path, "w", encoding="utf-8") as f:
                        json.dump({"request": body, "response": parsed,
                                   "headers": headers}, f,
                                  ensure_ascii=False, indent=2)

                    rec.update({
                        "ok": True, "status": status, "request_sha256": sha,
                        "raw_file": raw_path,
                        "prompt_tokens": norm["prompt_tokens"],
                        "completion_tokens": norm["completion_tokens"],
                        "content": norm["content"], "label": label,
                        "response_model": parsed.get("model"),
                        "response_id": parsed.get("id"),
                        "finish_reason": norm["finish_reason"],
                        "latency_ms": latency,
                        "headers_of_interest": {k: v for k, v in headers.items()
                                                if HEADER_RE.search(k)},
                        "all_header_names": sorted(headers.keys()),
                    })
                    row.append(rec["prompt_tokens"])
                    print(f"[{idx:03d}] P {protocol:9s} r{rnd:02d} a{attempt} "
                          f"tokens={rec['prompt_tokens']!s:>5} "
                          f"label={label:<10} {rec['finish_reason'] or ''}")

                except urllib.error.HTTPError as e:
                    rec.update({"ok": False, "error": f"HTTP {e.code}",
                                "error_body": e.read().decode("utf-8", "replace")[:600]})
                    row.append(f"HTTP{e.code}")
                    print(f"[{idx:03d}] P {protocol:9s} r{rnd:02d} a{attempt} HTTP {e.code} "
                          f"{rec['error_body'][:120]}")
                except Exception as e:
                    rec.update({"ok": False, "error": type(e).__name__,
                                "detail": str(e)[:300]})
                    row.append(type(e).__name__)
                    print(f"[{idx:03d}] P {protocol:9s} r{rnd:02d} a{attempt} "
                          f"{type(e).__name__}: {str(e)[:100]}")

                append_record(out_file, rec)
                time.sleep(delay)
            print(f"    round {rnd:02d} sequence: {row}")

    report(tag)


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------

def load_records(tag=None):
    out_file, _ = paths(tag)
    recs = []
    if not os.path.exists(out_file):
        return recs, out_file
    with open(out_file, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    recs.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return recs, out_file


def report(tag=None):
    recs, out_file = load_records(tag)
    ok = [r for r in recs if r.get("ok")]
    print("\n" + "=" * 72)
    print(f"Ledger: {out_file}")
    tags = Counter(r.get("tag", "untagged") for r in recs)
    print(f"Total records: {len(recs)}   successful: {len(ok)}   "
          f"batches: {dict(tags)}")
    if not ok:
        print("\nNo successful records.")
        return

    tool_groups = sorted({r["group"] for r in ok if r["group"] != "P"})
    proto_groups = sorted({r["protocol"] for r in ok if r["group"] == "P"})

    # ---- tool groups -------------------------------------------------
    if tool_groups:
        print("\n--- Tool groups: label distribution ---")
        labels = sorted({r.get("label", "unknown") for r in ok
                         if r["group"] != "P"})
        print(f"{'group':<7}" + "".join(f"{l:>12}" for l in labels) + f"{'n':>6}")
        for g in tool_groups:
            sub = [r for r in ok if r["group"] == g]
            c = Counter(r.get("label") for r in sub)
            print(f"{g:<7}" + "".join(f"{c.get(l, 0):>12}" for l in labels)
                  + f"{len(sub):>6}")

        print("\n--- Tool groups: prompt_tokens vs label ---")
        for g in tool_groups:
            sub = [r for r in ok if r["group"] == g]
            by_tok = defaultdict(Counter)
            for r in sub:
                by_tok[r.get("prompt_tokens")][r.get("label")] += 1
            print(f"  Group {g}:")
            for tok in sorted(by_tok, key=lambda x: (x is None, x)):
                print(f"    prompt_tokens={tok!s:>5}  n={sum(by_tok[tok].values()):<3} "
                      f"{dict(by_tok[tok])}")

        print("\n--- Request payload SHA-256 uniqueness (client sent same bytes?) ---")
        for g in tool_groups:
            sub = [r for r in ok if r["group"] == g and r.get("request_sha256")]
            hashes = {r["request_sha256"] for r in sub}
            print(f"  {g}: {len(sub)} runs, {len(hashes)} distinct payload hash(es)")
            if len(hashes) > 1:
                print("    WARNING: payloads differ within group; "
                      "token comparison is not controlled.")

        print("\n--- Response metadata (tool groups) ---")
        for g in tool_groups:
            sub = [r for r in ok if r["group"] == g]
            rmodels = Counter(r.get("response_model") for r in sub)
            freasons = Counter(r.get("finish_reason") for r in sub)
            print(f"  {g}: response_model={dict(rmodels)}  "
                  f"finish_reason={dict(freasons)}")

        print("\n--- reasoning mentions claude (string presence only) ---")
        for g in tool_groups:
            sub = [r for r in ok if r["group"] == g]
            t = sum(1 for r in sub if r.get("reasoning_contains_claude"))
            print(f"  {g}: {t}/{len(sub)}")

        review = [r for r in ok if r["group"] != "P"
                  and r.get("label") in ("other", "empty")]
        print(f"\n--- Needs manual review (tool groups): {len(review)} ---")
        for r in review[:10]:
            print(f"  {r['group']} rep={r['rep']}: {(r.get('content') or '')[:120]}")

    # ---- P group -----------------------------------------------------
    if proto_groups:
        print("\n" + "=" * 72)
        print("--- P: protocol × cache probe ---")
        for proto in proto_groups:
            sub = [r for r in ok if r["group"] == "P"
                   and r.get("protocol") == proto]
            if not sub:
                continue
            toks = Counter(r.get("prompt_tokens") for r in sub)
            print(f"\n  protocol={proto}   n={len(sub)}")
            print(f"    prompt_tokens distribution: "
                  f"{dict(sorted(toks.items(), key=lambda kv: (kv[0] is None, kv[0])))}")
            for a in sorted({r.get("attempt") for r in sub
                             if r.get("attempt") is not None}):
                sa = [r for r in sub if r.get("attempt") == a]
                ca = Counter(r.get("prompt_tokens") for r in sa)
                print(f"    attempt {a} (n={len(sa)}): "
                      f"{dict(sorted(ca.items(), key=lambda kv: (kv[0] is None, kv[0])))}")

            # cache signal: within a round, does attempt2 < attempt1 ?
            drops = 0
            rounds = sorted({r.get("round") for r in sub
                             if r.get("round") is not None})
            for rnd in rounds:
                seq = sorted([x for x in sub if x.get("round") == rnd],
                             key=lambda x: x.get("attempt") or 0)
                seq = [x.get("prompt_tokens") for x in seq]
                if len(seq) >= 2 and isinstance(seq[0], int) and isinstance(seq[1], int):
                    if seq[1] < seq[0]:
                        drops += 1
            print(f"    rounds where attempt1 > attempt2 (cache-hit signal): "
                  f"{drops}/{len(rounds)}")

            labels = Counter(r.get("label") for r in sub)
            print(f"    labels: {dict(labels)}")
            hdrs = set()
            for r in sub:
                hdrs.update(r.get("all_header_names") or [])
            print(f"    header names seen: {sorted(hdrs)}")

        # cross-protocol comparison
        if len(proto_groups) > 1:
            print("\n  --- cross-protocol delta ---")
            med = {}
            for proto in proto_groups:
                sub = [r for r in ok if r.get("group") == "P"
                       and r.get("protocol") == proto
                       and isinstance(r.get("prompt_tokens"), int)]
                if sub:
                    vals = sorted(r["prompt_tokens"] for r in sub)
                    med[proto] = (vals[0], vals[-1], vals[len(vals) // 2])
            for proto, (lo, hi, mid) in med.items():
                print(f"    {proto:9s}: min={lo} max={hi} median={mid}")
            if "openai" in med and "anthropic" in med:
                o, a = med["openai"][2], med["anthropic"][2]
                print(f"    template_offset_hint = {a - o:+d} tokens "
                      f"(anthropic {a} - openai {o})")
                print("    -> Read it as: does this signed offset explain the "
                      "532/572 split you saw?")
                print("    -> If yes: the delta is a chat-template cost, not "
                      "hidden injection, and the injection hypothesis is dead.")
                print("    -> If no, and each protocol is internally stable: "
                      "move to the CANARY differential.")

    print("\n" + "=" * 72)
    print("NOTE: label counts are observations, not estimates of a true rate.")
    print("With n<30 per group the binomial CI is wide; report it as such.")
    print(f"Raw responses: {paths(tag)[1]}/")


def print_headers(protocols, api_key):
    for protocol in protocols:
        print(f"\n=== protocol={protocol}  {endpoint_url(protocol)} ===")
        try:
            body = build_body(protocol, TOOLS_B)
            sha, status, headers, parsed, latency = call_api(api_key, protocol, body)
            print(f"  request sha256: {sha}")
            print(f"  HTTP {status}  latency={latency}ms")
            for k, v in headers.items():
                print(f"  {k}: {v}")
            norm = parse_response(protocol, parsed)
            print(f"  prompt_tokens={norm['prompt_tokens']} "
                  f"finish_reason={norm['finish_reason']}")
        except urllib.error.HTTPError as e:
            print(f"  HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:400]}")
        except Exception as e:
            print(f"  {type(e).__name__}: {e}")


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="Identity drift probe")
    ap.add_argument("--n", type=int, default=30,
                    help="runs per group (P: rounds per protocol)")
    ap.add_argument("--groups", default="A,B,E4",
                    help="subset of A,B,E,E4,P")
    ap.add_argument("--protocols", default="openai,anthropic",
                    help="P group protocols")
    ap.add_argument("--cache-repeats", type=int, default=CACHE_REPEATS,
                    help="identical consecutive calls per P round")
    ap.add_argument("--no-interleave", action="store_true",
                    help="run group by group instead of interleaved")
    ap.add_argument("--delay", type=float, default=0.8,
                    help="seconds between requests")
    ap.add_argument("--tag", default=None,
                    help="batch tag appended to output filenames")
    ap.add_argument("--headers", action="store_true",
                    help="one probe request per protocol, print all headers")
    args = ap.parse_args()

    api_key = os.environ.get("KEY")
    if not api_key:
        sys.exit("Error: environment variable KEY is not set.")

    groups = [g.strip().upper() for g in args.groups.split(",") if g.strip()]
    protocols = [p.strip().lower() for p in args.protocols.split(",") if p.strip()]
    bad = [g for g in groups if g not in list(TOOLSETS) + ["P"]]
    if bad:
        sys.exit(f"Error: unknown groups {bad} "
                 f"(valid: {', '.join(list(TOOLSETS) + ['P'])})")

    if args.headers:
        print_headers(protocols, api_key)
        return

    if "P" in groups:
        run_protocol_probe(protocols, args.n, api_key, tag=args.tag,
                           cache_repeats=args.cache_repeats, delay=args.delay)
    rest = [g for g in groups if g != "P"]
    if rest:
        run(rest, args.n, api_key, tag=args.tag,
            interleaved=not args.no_interleave, delay=args.delay)


if __name__ == "__main__":
    main()
