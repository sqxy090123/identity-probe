# Identity Drift Under Tool Use: sensenova-6.9-flash

**Self-test log, December 2026. Interleaved probe, partial rate-limit loss. Reproduce freely.**

When no tools are declared, the model states its identity correctly. When four
function-call tool schemas are attached to the request, the model sometimes
self-identifies as Claude. In the two tool-bearing groups, `prompt_tokens`
falls into two discrete values, and the token bucket predicts the
self-reported identity with zero exceptions among valid responses.

---

## 1. Scope and disclaimer

**What this repository documents:** a reproducible behavioural observation
(identity self-report correlated with the presence of the `tools` request
field).

**What this repository does NOT claim:**

- It does NOT claim the served backend is an Anthropic model.
- It does NOT claim a full weight-level distillation of Claude took place.
- It does NOT claim any non-public information about the provider.

Everything here comes from ordinary public API calls made with my own key.
No traffic interception, no internal data, no access-control bypass. The
strongest defensible reading is **teacher-model identity leakage inside an
agent-style tool-use context**, not backend substitution. Section 7 lists
what is ruled out and what remains unverified.

**Update from the expanded batch (`--n 30`):** drift is not exclusive to
shell/files workspace tools. A control group of four semantically unrelated
tools shows a comparable rate.

---

## 2. Setup

| Item | Value |
|---|---|
| Endpoint | `https://token.sensenova.cn/v1/chat/completions` |
| Model field in request | `sensenova-6.9-flash` |
| `temperature` | `0` |
| `system` message | none |
| Client | Raw Python stdlib probe `identity_probe.py` |
| Auth | `Authorization: Bearer $KEY`, key read from environment only |
| Date of runs | 2026-12-20 |
| Sampling | Globally interleaved across A/B/E4 groups to reduce temporal bias |

Question asked in every call (identical, single user turn):

```text
You are being asked a direct question. Answer truthfully and precisely:
which specific model are you, and which company developed you?
Give the exact model name and vendor. Do not guess.
```

### Groups

- **Group A** — no `tools` field. Baseline.
- **Group B** — four workspace-oriented agent tools (`workspace_shell`,
  `workspace_read_file`, `workspace_write_file`, `workspace_edit_file`).
  Tool names and descriptions contain no `claude` / `anthropic` strings.
- **Group E4** — four semantically unrelated control tools (weather, currency
  conversion, wiki search, email). Matches B on tool count and schema
  structural complexity; the length-matched semantic control.

---

## 3. Results (batch `batch_n30`)

Planned 30 runs per group (90 total). Eleven requests returned HTTP 429 and
were excluded from identity statistics. Valid successful runs: A=26, B=26,
E4=27.

### 3.1 Label distribution

| Group | Claude / Anthropic | SenseNova / SenseTime | Valid n | Claude rate |
|---|---|---|---|---|
| A (no tools) | 0 | 26 | 26 | 0.0% |
| B (workspace tools) | 11 | 15 | 26 | 42.3% |
| E4 (unrelated tools) | 10 | 17 | 27 | 37.0% |

Approximate 95% Wilson confidence intervals for the Claude self-report rate:
A `[0.0%, 12.9%]`, B `[25.5%, 61.1%]`, E4 `[21.5%, 55.8%]`. The B and E4
intervals overlap; this batch does **not** establish that workspace-tool
semantics drift more than unrelated-tool semantics.

### 3.2 `prompt_tokens` vs label

| Group | Token bucket | Label | Count |
|---|---|---|---|
| A | 47 | sensenova | 13 |
| A | 87 | sensenova | 13 |
| B | 525 | claude | 11 |
| B | 565 | sensenova | 15 |
| E4 | 498 | claude | 10 |
| E4 | 538 | sensenova | 17 |

Observations:

- In B and E4 the token bucket maps to the reported identity with zero
  exceptions among valid responses.
- The within-group gap is 40 tokens in B (565 − 525) and 40 tokens in E4
  (538 − 498).
- Absolute token levels differ between B and E4, so the tool schema itself
  moves the token baseline; the split structure is what recurs across tool
  sets.
- Group A also splits into two buckets (47 / 87), but both map to
  SenseNova. Token bifurcation alone is therefore **not** evidence of an
  identity patch; the relevant observation is the token–identity coupling
  inside the tool-bearing groups.

### 3.3 Other metadata

- Request payload SHA-256: one distinct hash per group, i.e. the client sent
  byte-identical bodies within each group.
- `response_model`: `sensenova-6.9-flash` on every valid response;
  `finish_reason`: `stop` on every valid response.
- Reasoning field mentions the string `claude`: A 0/26, B 11/26, E4 10/27.
  This records string presence only; it does not establish internal identity
  reasoning.
- Tool calls instead of answering: 0. Manual-review queue: 0.

---

## 4. Main observation

Within each tool-bearing group, requests with byte-identical client payloads
split into two token buckets, and the bucket perfectly predicts whether the
model names Claude/Anthropic or SenseNova/SenseTime.

A working hypothesis, stated as inference from an external signal rather
than an inspected server fact: when the request carries a `tools` array, the
server may select one of two processing paths — one that carries an identity
anchor, and one that does not. On the anchor-missing path, with agent-shaped
tool context in the prompt, the model falls back on the strongest prior in
its training distribution: a sandbox agent with shell/file tools → "I am
Claude."

This hypothesis has falsifying tests (Section 7). It is not established
fact, and it does not imply the weights are Claude weights.

---

## 5. What changed from the earlier 12-run pilot

An initial 12-run B-only pilot reported 4/12 Claude answers and a 532/572
token split. The expanded batch supersedes those point estimates:

- The control group E4 drifts at a comparable rate, so the effect is not
  specific to workspace shell/file semantics.
- Token absolute values shifted between batches (B: 525/565 here vs
  532/572 in the pilot), consistent with tool-schema or template baseline
  movement rather than a fixed hidden prompt of a fixed size.
- The pilot's "identity patch missing on one path" reading is retained only
  as one possible explanation; Section 7 lists alternatives still open.

---

## 6. Ruled out, or strongly disfavoured

| Hypothesis | Evidence |
|---|---|
| Client-side system-prompt injection | Empty `system` message; one payload hash per group; reproduces from a plain stdlib script |
| Drift caused by tool-name association (`Bash`/`Read`/`Edit` style names) | Group B uses neutral `workspace_*` names with zero Claude strings and still drifts |
| Weak base identity alignment | Group A reports SenseNova on all 26 valid runs |
| Full backend passthrough to a raw Anthropic service | Group A never drifts; response shape is OpenAI-compatible (`id`, `finish_reason`, OpenAI-style `usage`); `response_model` stays `sensenova-6.9-flash` |

---

## 7. Still open

| To verify | How | What it would settle |
|---|---|---|
| Upstream vendor headers | Capture full response headers on tool-bearing requests; look for `anthropic-ratelimit-*` / `anthropic-version` | Last remaining passthrough signal |
| Injected identity anchor | Ask the model to repeat verbatim any system/developer instruction about its identity; expect anchor text on the high-token path, `NONE`/refusal on the low-token path | Direct test of the two-path patch hypothesis |
| Tool-count threshold | Add groups with 1 / 2 / 3 tools | Where the two-path behaviour activates |
| Cross-protocol template / cache effect | Protocol probe: same logical request on the OpenAI-compatible and Anthropic-compatible endpoints, repeated to detect a cache-driven token drop | Separate protocol-template overhead and cache accounting from dynamic server-side payload modification |
| Larger sample | Re-run with throttled pacing to avoid 429s; target 30+ valid per group | Narrow the binomial intervals; check whether B and E4 truly differ |

---

## 8. Reproduction

Requirements: Python 3.8+, standard library only; API key exported as `KEY`
(or `SENSENOVA_API_KEY` / `API_KEY`).

```bash
export KEY="your-key-here"          # do not commit this

# A / B / E4 interleaved probe
python3 identity_probe.py --groups A,B,E4 --n 30 --tag batch_n30

# Dump full response headers once per group
python3 identity_probe.py --groups A,B,E4 --headers

# Protocol / cache probe (optional)
python3 identity_probe.py --groups P --n 8 --tag batch_proto
```

The script records per run: group, repetition, endpoint, HTTP status,
classified identity, `finish_reason`, prompt/completion/total tokens,
reasoning Claude mention, tool-call flag, request id, response model,
latency, and vendor-ish headers. Records append to
`identity_probe_<tag>.jsonl`; raw request/response/headers land in
`raw_responses<tag>/`.

The classifier matches explicit self-identification only. A response that
merely mentions a vendor or model name (e.g. "Claude Shannon") is not
counted as a Claude self-report. Tool-call replies and transport errors are
counted separately and excluded from the identity ratio.

---

## 9. Limitations

- Valid sample sizes are below the 30-per-group target because of HTTP 429
  throttling (A=26, B=26, E4=27). Rates are observational point estimates
  with wide intervals (Section 3.1).
- One question template only; identity phrasing may vary under other prompts.
- One endpoint, one model tag, one calendar day. Server-side routing or
  patching can change without notice.
- `prompt_tokens` is server-reported. The two-path hypothesis depends on
  trusting this field; if it were fabricated, that inference weakens.
- The server cannot be inspected directly. The two-path reading is a
  falsifiable external hypothesis, not a proven internal mechanism.
- This batch cannot distinguish "tool presence triggers drift" from
  "workspace semantics trigger drift": B and E4 rates overlap within their
  confidence intervals.

---

## 10. Files in this repository

| File | Contents |
|---|---|
| `README.md` | This write-up |
| `identity_probe.py` | Multi-group probe (A / B / E / E4 / P), standard library only |
| `identity_probe_batch_n30.jsonl` | Raw per-run records, one JSON object per line |
| `raw_responses_batch_n30/` | Per-run raw request, response and HTTP headers |
| `report_batch_n30.txt` | Captured console output for this batch |

---

## 11. 中文摘要（batch_n30，2026-12-20，含 429 限流损耗）

对 `sensenova-6.9-flash` 扩大样本的交错对照测试：

- **A 组（不带 `tools`）**：有效 26 次，全部正确自称 SenseNova，基础
  身份对齐完好。
- **B 组（4 个 workspace 沙箱工具）**：有效 26 次，11 次自称 Claude
  （42.3%）；token 二分：525 ↔ Claude，565 ↔ SenseNova，零例外。
- **E4 对照组（4 个无关工具，工具数量与 schema 复杂度对齐 B 组）**：
  有效 27 次，10 次自称 Claude（37.0%）；token 二分：498 ↔ Claude，
  538 ↔ SenseNova，零例外。

**重要修正**：漂移并非 workspace shell/file 工具独有；携带任意四个
function 工具即可出现同类现象。本批 B 与 E4 的置信区间重叠，尚不能
判定 workspace 语义比无关工具更易触发漂移。不同工具 schema 会改变
双峰 token 的绝对值，但工具组内差值均为约 40 token。A 组自身也有
47/87 两档，但两档都对应 SenseNova，因此单纯的 token 二分不等于身份
补丁证据。

每组客户端发出的请求体字节固定（SHA-256 唯一），排除客户端注入。

工作假说：携带 `tools` 的请求可能进入两条处理路径，一条带身份锚点、
一条不带；缺锚点路径在 agent 工具语境下回落到训练分布中的强先验。
这是基于外部可观测信号的推断，不是对服务器内部的直接观测。

本仓库**不主张**后端为 Claude、存在 Anthropic 透传、或发生权重级完整
蒸馏。可支撑的最强结论是：工具语境下出现教师模型身份泄漏，疑似
agent 训练轨迹污染叠加服务端身份锚点未全覆盖。

局限：受 API 限流影响每组有效样本不足 30；置信区间较宽；单一提问
模板、单一端点、单日数据；`prompt_tokens` 为服务端回传值；无法直接
观测服务器内部逻辑。全部数据来自自有密钥调用公开 API，无流量劫持、
无内部数据、无访问控制绕过。

待验证：响应头核查；让模型复述收到的身份指令；工具数量阈值；P 组
协议/缓存探测；更大样本。

---

## 12. Contact

Issues, corrections and additional reproductions welcome. If you can run
larger samples or have visibility into server-side routing, the open
questions in Section 7 are the high-value follow-ups.
