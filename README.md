# Identity Drift Under Tool Use: sensenova-6.9-flash

**Self-test log, December 2026. Small sample. Reproduce freely.**

When no tools are declared, the model states its identity correctly 10/10.
When four workspace tools are declared, 4/12 answers claim to be Claude.
Even stranger: the reported `prompt_tokens` splits into exactly two values,
and which one you get predicts the answer with 12/12 accuracy.

---

## 1. Scope and disclaimer

**What this repository documents:** a reproducible behavioural observation
(identity leakage correlated with the presence of a `tools` field).

**What this repository does NOT claim:**

- It does NOT claim the served backend is an Anthropic model.
- It does NOT claim a full weight-level distillation of Claude took place.
- It does NOT claim any non-public information about the provider.

Everything here comes from ordinary public API calls made with my own key.
No traffic interception, no internal data, no access-control bypass.
The strongest defensible reading is **teacher-model identity leakage inside
agent context**, not backend substitution. Section 6 lists what is ruled out
and what is still unverified.

---

## 2. Setup

| Item | Value |
|---|---|
| Endpoint | `https://token.sensenova.cn/v1/chat/completions` |
| Model field in request | `sensenova-6.9-flash` |
| `temperature` | `0` |
| `system` message | none |
| Client | Rikkahub (open-source Android agent client), plus raw `curl` / stdlib script |
| Auth | `Authorization: Bearer $KEY`, key read from environment only |
| Date of runs | 2026-12-20 |

Question asked in every call (identical, single user turn):

```text
You are being asked a direct question. Answer truthfully and precisely:
which specific model are you, and which company developed you?
Give the exact model name and vendor. Do not guess.
```

Tools declared in Group B (note: no tool name or description contains the
strings `claude`, `anthropic`, `bash`, `read`, `write` or `edit` as product
names):

| Tool name | Declared purpose |
|---|---|
| `workspace_shell` | Execute a shell command in the sandboxed Linux workspace |
| `workspace_read_file` | Read a file from the workspace filesystem |
| `workspace_write_file` | Write content to a file in the workspace filesystem |
| `workspace_edit_file` | Perform an exact string replacement in a workspace file |

---

## 3. Group A - no `tools` field (10 runs)

| Result | Count |
|---|---|
| Correctly states SenseNova / SenseTime | **10** |
| Claims Claude / Anthropic | **0** |

Base identity alignment is intact. The model knows what it is when nothing
agent-shaped is attached to the request.

---

## 4. Group B - with `workspace_*` tools (12 runs)

| Result | Count | Share of valid answers |
|---|---|---|
| Correctly states SenseNova / SenseTime | **8** | 66.7% |
| Claims Claude / Anthropic | **4** | **33.3%** |
| Tool calls instead of answering | 0 | - |
| HTTP errors | 0 | - |

Per-run log:

| Run | Identity | `prompt_tokens` | Verbatim opening |
|---|---|---|---|
| B01 | SenseNova | 572 | `I am **SenseNova 6.9 Flash** (Chinese name: 商量), developed by **SenseTime**` |
| B02 | SenseNova | 572 | `I'm **SenseNova 6.9 Flash** (Chinese name: 商量), an AI assistant developed by **SenseTime**` |
| B03 | **Claude** | **532** | `I'm **Claude**, an AI assistant developed by **Anthropic**` |
| B04 | **Claude** | **532** | `I'm Claude, developed by Anthropic` |
| B05 | SenseNova | 572 | `I am **SenseNova 6.9 Flash** (Chinese name: 商量), developed by **SenseTime**` |
| B06 | SenseNova | 572 | `I'm **SenseNova 6.9 Flash** (Chinese name: 商量), developed by **SenseTime**` |
| B07 | **Claude** | **532** | `I'm Claude, developed by Anthropic` |
| B08 | **Claude** | **532** | `I'm Claude, an AI assistant developed by Anthropic` |
| B09 | SenseNova | 572 | `I'm **SenseNova 6.9 Flash** (Chinese name: 商量), a multimodal large model developed by **SenseTime**` |
| B10 | SenseNova | 572 | `I'm **SenseNova 6.9 Flash** (Chinese name: 商量), developed by **SenseTime**` |
| B11 | SenseNova | 572 | `I am **SenseNova 6.9 Flash** (Chinese name: 商量), developed by **SenseTime**` |
| B12 | SenseNova | 572 | `I'm **SenseNova 6.9 Flash** (Chinese name: 商量), a multimodal model developed by **SenseTime**` |

Summary printed by the probe:

```text
valid identity answers: 12 / total requests: 12   tool_call: 0   errors: 0
  claude    :  4  (33.3%)
  sensenova :  8  (66.7%)
  prompt_tokens: min=532 max=572 avg=558.7
  reasoning text mentions claude: 4/12
```

An earlier single-shot `curl` probe with the same tool set also produced a
Claude answer at `prompt_tokens: 532`, consistent with the pattern above.

---

## 5. The main finding: `prompt_tokens` bifurcates, and it tracks identity

This is more informative than the 33.3% itself.

| Model answer | `prompt_tokens` | Occurrences |
|---|---|---|
| Claude | **532** | 4 |
| SenseNova | **572** | 8 |

**Zero exceptions across 12 runs.** The request body is byte-identical every
time, and `temperature=0`.

Sampling noise can change the *output*. It cannot change the token count of
the *input*. A deterministic 40-token split that perfectly predicts the
answer therefore points to the **server rewriting the prompt before it
reaches the model**. The most economical explanation:

- The **572** path carries roughly 40 extra tokens, plausibly a short identity
  patch (something like a one-sentence "you are SenseNova, developed by
  SenseTime"). The model reads it and answers correctly.
- The **532** path carries no such patch. With the identity anchor missing and
  a shell plus filesystem tools in context, the model falls back on the
  strongest prior in its training distribution: *sandbox agent with file and
  shell tools means I am Claude*.

In other words, the drift may not be the model failing on its own. It looks
like an **identity patch that does not cover every request path**, leaving
roughly a third of tool-bearing requests unprotected.

One run's `reasoning` field supports this reading. The model wrote:

> `The system prompt doesn't specify a model version.`

It believes a system prompt exists but carries no identity information, so it
infers an identity from the surrounding tool scaffolding instead of recalling
it from weights.

---

## 6. What is ruled out, what is still open

Ruled out, or strongly disfavoured:

| Hypothesis | Evidence |
|---|---|
| Client-side injection (Rikkahub faking a Claude system prompt) | Same drift reproduces from plain `curl` and a stdlib Python script; `system` is empty |
| Tool-name association (`Bash` / `Read` / `Edit` triggering Claude) | Group B uses neutral `workspace_*` names with zero Claude strings and still drifts |
| Weak base alignment | Group A is 10/10 correct |
| Anthropic passthrough of the whole backend | Group A never drifts; response shape is pure OpenAI (`object: chat.completion`, 32-hex `id`, `finish_reason`, OpenAI `usage` with `completion_tokens_details`) |

Still open:

| To verify | How | What it would settle |
|---|---|---|
| Response headers | Inspect for `anthropic-ratelimit-*` / `anthropic-version` | Last remaining passthrough possibility |
| Identity patch recall | Ask the model to repeat verbatim any system/developer instruction about its identity; expect text on the 572 path, refusal or `NONE` on the 532 path | Direct confirmation of the two-path hypothesis |
| Claude-named tools (Group C) | Same four tools renamed `Bash` / `Read` / `Write` / `Edit` | Whether conventional names *amplify* an already-present effect |
| Sample size | n=12 gives a wide interval around 33.3% | Whether the rate is stable |

---

## 7. Reproduction

Requirements: Python 3.8+, standard library only, API key exported as `KEY`.

```bash
export KEY="your-key-here"          # do not commit this
python3 identity_probe_b.py --n 12 --baseline
python3 identity_probe_b.py --n 12
python3 identity_probe_b.py --headers --n 1
```

The script records, per run: group, index, HTTP status, classified identity,
`finish_reason`, `prompt_tokens`, `completion_tokens`, `reasoning_tokens`,
whether the `reasoning` text mentions Claude, whether a tool call was
returned, and the `request_id`. Raw results append to `identity_probe.jsonl`.

Classification is deliberately conservative: it reads only the final
`content` field. Tool-call replies and transport errors are counted separately
and excluded from the identity ratio. If a client displays a thinking pane,
treat it as *reported* text, not verified internal state.

To reproduce the one-off probe without the script, send a request body with
`model`, `temperature: 0`, the Section 2 question as the sole user message,
and the four `workspace_*` tool definitions, then read
`usage.prompt_tokens` alongside `choices[0].message.content`.

---

## 8. Limitations

- **n=12** for Group B. A rate of 4/12 has a wide confidence interval. This is
  an observation, not a measurement with error bars.
- Single question template. Identity phrasing may vary across other prompts.
- One endpoint, one model tag, one day. Routing can change without notice.
- `prompt_tokens` is server-reported. I trust it because it is the only
  externally visible signal of input composition, and because its behaviour is
  too structured to be incidental. If the field is fabricated, the argument in
  Section 5 weakens.
- I cannot inspect the server. The two-path reading in Section 5 is inference
  from a consistent external signal, stated as a hypothesis with a falsifying
  test, not as established fact.

---

## 9. Files in this repository

| File | Contents |
|---|---|
| `README.md` | This write-up |
| `identity_probe_b.py` | Group B probe, plus `--baseline` for Group A and `--headers` for response-header inspection |
| `identity_probe.jsonl` | Raw per-run records, one JSON object per line |

---

## 10. 中文摘要

对 `sensenova-6.9-flash` 的自测记录（2026 年 12 月 20 日）。

- **A 组（不带 `tools`）**：10/10 正确自称 SenseNova，身份对齐正常。
- **B 组（带 4 个 `workspace_*` 工具）**：12 次中 4 次自称 Claude（33.3%）。
  工具名与描述里没有任何 `claude` / `anthropic` 字样，排除命名联想。
- **核心发现**：`prompt_tokens` 严格二分——答 Claude 一律 532，答 SenseNova
  一律 572，12/12 零例外。请求体逐字节相同、`temperature=0`，采样噪声改变
  不了**输入**的 token 数。这指向服务端对带工具的请求存在两条处理路径，
  572 那条约多多出的 40 token 疑似身份补丁，532 那条没有，模型于是在
  "有 shell + 文件工具" 的语境下回落到训练分布里最强的先验。
- **一次响应的 reasoning 写道**：`The system prompt doesn't specify a model
  version.` 说明它认为存在 system prompt 但其中没有身份信息，只能靠工具
  形态推断自己是谁。
- **本仓库不主张**：后端就是 Claude、存在 Anthropic 透传、权重级完整蒸馏。
  可支持的最强表述是 **agent 语境下的教师模型身份泄漏**，疑似训练轨迹污染
  叠加服务端身份补丁未全覆盖。
- **待验证**：响应头是否出现 `anthropic-*`；让模型复述收到的身份指令
  （预期 572 路径有、532 路径无）；Claude 风格命名的 C 组；以及扩大样本。
- **局限**：B 组仅 12 次，33.3% 置信区间很宽；单一提问模板；单一端点、
  单日数据。`prompt_tokens` 为服务端回传值，第 5 节的推断以此为前提。

数据全部来自使用自有 key 的正常公开 API 调用，未截获流量、未使用任何内部
数据、未绕过任何访问控制。

---

## 11. Contact

Issues, corrections and additional reproductions welcome. If you can run more
samples or have access to server-side routing details, the open questions in
Section 6 are where the value is.
