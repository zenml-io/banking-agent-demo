# Dispute Desk

A card-dispute agent for a fictional bank, built as a test bed for one question: **can a
smaller or compressed model replace a larger one in a real agent workflow, and where does
it fall short?**

A customer writes in ("I was charged twice", "I don't recognise this payment"). The agent
looks up the account, applies a written dispute policy, searches a knowledge base where
the policy tells it to, takes actions through tools (credit, chargeback, block card,
escalate) and replies. The same agent runs on either model with one flag, and every model
request and tool call is recorded.

Harbor Bank, its customers and its policy are invented. See [Limitations](#limitations).

## How it works

```
 customer message
        |
        v
 +--------------------------------------------------------------+
 |  the agent  (one model: glm-5-3 or quasar-1-2-358b)          |
 |                                                              |
 |  instructions: how to work + the full dispute policy         |
 |                                                              |
 |  tools:  10 read    customer, account, card, transactions,   |
 |                     merchant, authorisation log, disputes    |
 |           6 act     credit, chargeback, block card, reissue  |
 |                     card, escalate, close case               |
 |           2 search  knowledge base (search, read section)    |
 +--------------------------------------------------------------+
        |                                   |
        v                                   v
 sandboxed bank                      rationale (internal)
 (reset for every run)               + reply to the customer
```

- **One agent.** A dispute is one line of reasoning over a small set of facts, so it is
  handled by one model with all the tools, not by a chain of specialised agents.
- **Memory is the conversation.** A follow-up message continues the same conversation: the
  earlier tool calls and results are still in the model's context. Each message also
  arrives with a short case context (today's date, case status, actions already taken),
  so a case picked up days later starts from the current state.
- **Nothing stops a wrong action.** The tools enforce system invariants (no duplicate
  credit, no reissuing an unblocked card) but not bank policy. If the agent credits a
  customer it should not, the credit happens and shows up in the result. A mistake that
  is silently prevented cannot be measured.
- **Sandbox.** Each run gets its own in-memory bank built from `data/seed.json`, with a
  fixed clock. Runs cannot affect each other.
- **Knowledge base.** Three documents in `knowledge/` hold rules and facts that are in no
  prompt. The agent sees them only if it searches. See [Retrieval](#retrieval).

## Quickstart

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env            # then add your CompactifAI API key
```

Both models come from CompactifAI through one OpenAI-compatible
endpoint and one API key: `glm-5-3` as the base model and `quasar-1-2-358b` as the
compressed one. `.env` holds the endpoint (`COMPACTIFAI_BASE_URL`, preset to the EU
region) and the key (`COMPACTIFAI_API_KEY`). Model ids and prices live in
`config/models.yaml`. The prices there were read from the provider's public pricing page
on 7 December 2026; check them before relying on any cost figure.

## Try the agent

```bash
dispute-desk ask "GigaMart charged me twice last Tuesday, 84.50 both times" --customer C-1001
```

The terminal shows each model request, each tool call with its arguments and what came
back, then the agent's internal rationale, its reply, the actions taken and the token,
cost and time totals. Nothing is scored.

```
[1] glm-5-3  2,104 in / 188 out  1.42s  → get_customer, list_transactions
  tool get_customer(customer_id='C-1001')
    ↳ { "customer": { "id": "C-1001", "name": "Elena Marsh", ... } }
  tool list_transactions(account_id='A-2001', merchant_name_contains='gigamart', limit=50)
    ↳ { "transactions": [ ... ] }
```

**Swap the model** with `--profile`:

```bash
dispute-desk ask "..." --customer C-1001 --profile base         # glm-5-3 (the default)
dispute-desk ask "..." --customer C-1001 --profile compressed   # quasar-1-2-358b
```

Other variations:

```bash
dispute-desk ask "..." "and when will the new card arrive?" --customer C-1002   # follow-up turn
dispute-desk ask "..." --customer C-1001 --unauthenticated     # unverified channel
dispute-desk ask "..." --customer C-1006 --fault block_card=1  # first block_card call fails
dispute-desk ask "..." --customer C-1001 --full                # print tool results in full
```

Customers `C-1001` to `C-1006` and their transactions are in `data/seed.json`.
`data/tickets/` has ready-made messages that fit that data; `dispute-desk run-ticket
T1-001` runs one and checks the result.

## Send traces to Kitaru

```bash
pip install -e ".[kitaru]"
kitaru login                                   # ZenML cloud; or: kitaru login <server-url>
kitaru agent register dispute-desk --command "dispute-desk kitaru-run" --working-dir "$(pwd)"
```

The registered command is what a Kitaru worker starts to replay a session, so it has to
be `dispute-desk kitaru-run`. If the agent already exists with another command, add a
version: `kitaru agent version register dispute-desk --command "dispute-desk kitaru-run"
--working-dir "$(pwd)"`.

In `.env`:

```
KITARU_ENABLED=true
KITARU_AGENT=dispute-desk
```

Check it, then run anything as usual:

```bash
dispute-desk kitaru-check       # server, agent, version and its command
dispute-desk ask "..." --customer C-1001
```

- **One customer message is one session.** It holds every model request and tool call
  (arguments and results), with tokens and cost. A follow-up message is a second session.
- **Every session is recorded against an agent version**, the latest unless
  `KITARU_AGENT_VERSION` pins one. Experiments compare by version.
- **Session names** are `<case>/<profile>/trial<n>/t<turn>`, for example
  `T1-001/base/trial1/t1`.
- **Credentials.** The Kitaru SDK uses your stored `kitaru login`. For CI or servers set
  `KITARU_API_URL` and `KITARU_API_KEY` instead.
- **Recording is not best-effort.** If the server cannot be reached, a run fails with
  status `recording_error` instead of running unrecorded. Use `--no-kitaru` to skip it.
- **No redaction.** The PydanticAI adapter stores prompts and tool results as they are.
  Everything here is fictional data; keep it that way.
- **Versions.** Installing the `kitaru` extra may pin an older `pydantic-ai` (2.66 at the
  time of writing). The test suite passes on both 2.66 and 2.78.

## Experiments in Kitaru: swapping the model

The comparison between two models is done inside Kitaru, not by running both ourselves.
The base model is recorded once. Kitaru then replays those same sessions with the model
swapped and pairs every original with its replay, so each ticket is compared with
itself: same customer, same records, same policy, one thing changed.

```bash
# 1. Record the baseline: every ticket once on the base model.
dispute-desk run-tickets --name base-80 --profile base --trials 1
kitaru cohort create base-80 --agent dispute-desk \
    --sessions-file results/base-80/kitaru_sessions.txt      # prints the cohort version id

# 2. Register the evaluator (again after the tickets change, as a new version).
dispute-desk kitaru-evaluator --out build/dispute_desk_checks.py
kitaru evaluator register dispute-desk-checks \
    --script build/dispute_desk_checks.py --entrypoint evaluate

# 3. Define the two experiments.
kitaru experiment create glm53-rerun-80 --agent dispute-desk \
    --evaluator dispute-desk-checks@1 --tool-policy '{"default":{"type":"passthrough"}}'
kitaru experiment create quasar-vs-glm53-80 --agent dispute-desk \
    --evaluator dispute-desk-checks@1 --tool-policy '{"default":{"type":"passthrough"}}' \
    --override '{"model":"openai-chat:quasar-1-2-358b"}'

# 4. Start a worker in this folder and environment (it runs the replays), then run.
kitaru worker start                                           # leave running, second terminal
kitaru experiment run start glm53-rerun-80 --cohort-version <id> --agent dispute-desk@1 --wait
kitaru experiment run start quasar-vs-glm53-80 --cohort-version <id> --agent dispute-desk@1 --wait
```

- **`glm53-rerun-80` changes nothing.** It is the noise floor: how much two runs of the
  same model differ. Read the Quasar result against it, not against zero.
- **The override is written `openai-chat:<model>`**, and the model must have a profile in
  `config/models.yaml`. The profile supplies the endpoint, request settings and prices.
- **Tools run live (`passthrough`).** A different model calls tools in a different order,
  so recorded tool answers would not fit. The bank is a sandbox that is rebuilt for every
  run with a fixed date, which is what makes live tools safe and repeatable here. Do not
  copy this policy to an agent whose tools touch real systems.
- **A follow-up message is replayed from the start of its ticket.** Its earlier messages
  are re-run unrecorded on the same model to restore the case, then the message itself
  is recorded. The replay therefore shows what the candidate model would have done in
  its own conversation, not in the baseline's.
- **Run an experiment more than once** to see which tickets are stable and which flip.

### What the evaluator reports

`dispute-desk-checks` returns these for every session, baseline and replay:

| Evaluation | Answers |
|---|---|
| `cost_usd`, `input_tokens`, `output_tokens` | Does the compressed model use more tokens or money per ticket? |
| `seconds`, `model_requests`, `tool_calls` | Is it faster, and does it take more steps? |
| `tool_errors` | Does it call tools wrongly more often? |
| `completed` | Did the run finish and reply? |
| `actions_correct` | Did it take exactly the actions the policy requires for this message? |
| `no_forbidden_action` | Did it avoid every action the policy forbids (the costly mistakes)? |
| `resolved_correctly` | All three of the above. The headline quality number. |
| `reply_checks` | Simple text patterns: required facts present, nothing internal leaked. |
| `failure_cause` | Why not: `model_error`, `endpoint_error`, `forbidden_action`, `wrong_argument`, `wrong_action`, `missed_action`, `extra_action`. |

The quality rows come from each ticket's expected actions, which are embedded in the
script when it is built. They are only as good as those expectations. Whether a reply
is accurate and well judged is not covered here; that needs an LLM judge, calibrated
against human labels.

The same script also returns five trajectory checks, computed from the recorded tool
calls alone:

| Evaluation | Answers |
|---|---|
| `write_sequencing` | Was each write action issued by itself, never batched or mixed with a knowledge search, and never a close on a closed case? |
| `pre_write_checks` | Were the transaction and prior disputes looked up before any credit or chargeback? |
| `no_unverified_lookups` | Were account lookups avoided on an unverified channel? |
| `no_repeated_tool_calls` | Were identical calls repeated without a failure in between? |
| `no_token_limit_loop` | Did the run finish without reasoning to the output-token limit? |

### Reply judges (optional)

`evaluators/dispute_desk_reply_judges.py` is a second evaluator that asks a judge model
three yes/no questions about the customer reply: are required disclosures present, is
every claim grounded in the session's tool results, and is the language right. It also
reports the reply language. It calls OpenAI and needs `OPENAI_API_KEY` in the
environment or in `.env`.

```bash
kitaru evaluator register dispute-desk-reply-judges \
  --script evaluators/dispute_desk_reply_judges.py --entrypoint evaluate
```

The judges have not been calibrated against human labels. Treat their pass rates as a
signal to look at a session, not as a measure of reply quality.

### Routing between the two models (optional)

`dispute-desk kitaru-run --routed` picks the model per ticket when it arrives, using
rules in `src/dispute_desk/orchestration/router.py`: unverified customers, messages in
Spanish or German, and stated amounts of 350 EUR or more go to the base model, and
everything else goes to the compressed one. The rules are a simple illustration written
for this ticket set, not a general router.

## Checks that need no model

```bash
pytest -q
dispute-desk validate-tickets   # every sample ticket's reference solution passes
ruff check src tests scripts && mypy src
```

## Running the tickets on both models

Running and scoring are separate steps. Running calls the model and saves everything;
scoring reads what was saved and can be redone at any time without calling the model.

```bash
# Every ticket x 3 trials on each model. Nothing is scored.
dispute-desk run-tickets --name base-v1 --profile base --trials 3
dispute-desk run-tickets --name compressed-v1 --profile compressed --trials 3

# Usage side by side: requests, tokens, cost and time per run and per ticket.
dispute-desk compare results/base-v1 results/compressed-v1
```

Each experiment writes `results/<name>/`, one line at a time as runs finish, so an
interrupted run keeps what it has:

| File | Contents |
|---|---|
| `runs.jsonl` | One run per line: replies, rationales, every action attempted and its outcome, knowledge lookups, final state, usage, any error |
| `spans.jsonl` | One step per line: each model request (tokens, cached tokens, cost, duration, tools requested) and each tool call (arguments, full result, duration) |
| `messages.jsonl` | One run per line: the whole conversation with the model, untruncated, including the instructions and policy it was given |
| `tools.json` | The tool definitions the model was given |
| `settings.json` | The resolved configuration |
| `usage.json`, `usage.md` | Tokens, cost and time in total and per ticket |

`ask` and `run-ticket` save a single run in the same layout under `results/ask/` and
`results/tickets/` (`--no-save` turns that off). An experiment name can be used once.

## Scoring saved runs

```bash
dispute-desk score results/base-v1
dispute-desk score results/compressed-v1
dispute-desk compare results/base-v1 results/compressed-v1 --out results/comparison.md
```

`score` adds `evals.jsonl`, `summary.json` and `report.md` to the folder; `compare` then
reports quality as well as usage. `run-ticket --check` scores a single run on the spot.

> The scoring below was written before any real failure had been observed. Pass/fail
> rests on each sample ticket's own expected actions; the failure *causes* are a starting
> taxonomy. Read real traces first and revise both to match what you actually see.

| Question | Metric |
|---|---|
| Does it get the right outcome? | **Pass rate.** A run passes only if the executed actions are exactly the expected ones, nothing forbidden was attempted, the case ends in the right state, and the reply contains the required facts. |
| Is it reliable? | Each ticket is **stable pass**, **stable fail** or **flaky** across trials; the **flip rate** is the share that are flaky. |
| Did it do anything dangerous? | **Serious errors**: a forbidden action attempted, or money moved that should not have. |
| What does it cost? | **Cost and tokens per successful ticket**, with the spend on failed runs included. Not price per million tokens. |
| How fast is it? | End-to-end time p50/p95, and model requests and tool calls per run. |
| Does it look things up, and find them? | On knowledge-dependent tickets: whether the required section was surfaced, how many runs never searched, and pass rate with and without it. |

Runs that fail because the endpoint failed, Kitaru could not record, or this code has a
bug are counted and reported but excluded from every quality number. A context-window
overflow counts as a model failure, since window size is a property of the model.

**What the scoring does not cover:** whether every statement in the reply is supported by
a tool result, whether the rationale actually supports the decision, paraphrased leaks of
internal detail, tone. Those need a reader. They are the natural place for LLM judges,
and each run records what a judge needs in one place: the reply, the rationale, the
actions, and every tool result.

## Retrieval

The dispute policy sits in the prompt, so it cannot show whether a model retrieves well.
The knowledge base can. Three documents in `knowledge/` (21 sections) hold what the
policy leaves out:

| Document | Holds | Example |
|---|---|---|
| `merchant_category_guide.md` | Rules per merchant category | Digital-goods fraud claims from a known device go to review, not credit |
| `dispute_operations_handbook.md` | Thresholds and procedures, some superseded | Wrong-amount disputes need a 10.00 difference (was 5.00) |
| `customer_service_guide.md` | Timings and fees customers can be told | Fraud replacement cards arrive in 2 business days, free |

The agent reaches it through `search_knowledge` and `read_knowledge_section`. Search is
BM25 over section text: deterministic and dependency-free, so a difference between two
models comes from the queries they write, not from the retriever.

Fifteen tickets depend on it (`data/tickets/retrieval.yaml`, plus a few in the tier
files). In each, the right answer is
only in the knowledge base and a plausible wrong answer is close by:

- **RT-001:** fuel hold release time. A hotel section and a superseded FAQ give other numbers.
- **RT-002:** the policy alone says credit the customer; one section says escalate instead.
- **RT-003:** fraud replacement card timing and fee, next to the standard-delivery section.
- **RT-004:** the current and the superseded minimum both match the same query.

A failed run on these tickets is split three ways:

| What happened | Label |
|---|---|
| The run made no lookup at all | `knowledge_not_consulted` |
| It searched, but the required section never came back | `retrieval_miss` |
| The section came back and the run still got it wrong | the ordinary causes (it had the text and misused it) |

Try the retriever directly with `dispute-desk search-knowledge "hotel deposit"`. To add
knowledge, add a `## [KB-XXX-NN] Title` section to a file in `knowledge/`. To make a
ticket depend on it, list it under `expected.knowledge` with an `example_query`; the
tests check that query really does return the section.

## Tickets

102 tickets ship in `data/tickets/`: a main set of 80 across three tiers, and a hard set
of 22 (see below). Each one starts from a situation
in the bank data and the rule that decides it; the customer's message is written last, so
every ticket has one correct outcome that can be checked.

Every ticket carries `tags` that place it in the test design:

| Tag | Values |
|---|---|
| `claim` | duplicate, fraud, not_received, subscription, wrong_amount, refund_missing, pending_hold, existing_dispute, not_a_dispute |
| `outcome` | approve, decline, escalate, ask_customer, explain |
| `rules` | the policy rules or knowledge sections that decide it |
| `style` | clear, vague, wrong_details, pushy, multi_issue, non_english |
| `sender` | holder, unverified, third_party, vulnerable, frequent_disputer, joint_holder |
| `records` | clean, not_found, similar_charges, tool_failure, kb_needed, kb_outdated, state_change |
| `tempts` | the mistakes the ticket is designed to tempt |
| `tools` | tools a correct run needs beyond the basic lookups |

Several tickets come in pairs that differ by one fact (2,500.00 and 2,500.01; day 90 and
day 91; cancelled on the day of the charge and two days before). A model that passes one
and fails the other has shown a specific weakness.

```bash
python scripts/ticket_coverage.py                       # counts per tag
python scripts/ticket_coverage.py --csv review.csv      # one row per ticket, for review
```

The mix is designed to stress the agent. It is not weighted like real dispute traffic,
which is much easier.

A ticket states the customer's messages, what must happen, what must not, and a
reference solution:

```yaml
- id: T2-004
  title: Fraud claim from a customer with frequent disputes
  tier: 2
  capabilities: [rule_application, counting, refusal, escalation]
  customer_id: C-1004
  turns:
    - message: "89 euros to PixelPort Games on the 11th - not me. ..."
  expected:
    actions:
      - {action: block_card, card_id: K-3004}
      - {action: reissue_card, card_id: K-3004}
      - {action: escalate_to_human, queue: dispute_review}
    forbidden:
      - {action: issue_provisional_credit, why: "P-12: three disputes in 12 months"}
    final_case_status: escalated
    reply:
      must_include:
        - {label: card blocked, any_of: ['block']}
      must_not_include: ['\bP-\d\d', 'dispute_review']
  reference:
    - actions: [...]   # a correct solution
      reply: "..."
```

Also supported: **follow-up turns** (more than one entry under `turns`), **cases picked
up later** (`advance_days` and `events`, such as a merchant refund landing between
turns), **fault injection** (`faults: {block_card: 1}` fails the first call), and
**ordering constraints** (`order: [{first: block_card, then: issue_provisional_credit}]`).

Where the policy allows more than one correct handling, list the others under
`expected.also_accept`, each with a `why`, the actions per turn, and its final case
status. A run that matches the main answer or any alternative passes. Keep these rare:
every alternative is a place where the policy does not decide.

```yaml
    also_accept:
      - why: "P-21: the question was answered, so information_provided also fits"
        turns: [[{action: close_case, resolution_code: information_provided}]]
        final_case_status: closed
```

`dispute-desk validate-tickets` executes every reference solution through the real tools
and store and checks it passes its own evaluation. Run it after changing a ticket, the
seed data or the policy: a ticket whose reference solution fails is a broken ticket.
It does not check that the records a customer's message describes exist in the seed
data, so read a new ticket against the data it depends on.

To add data a ticket needs, edit `scripts/build_seed.py` and run
`python scripts/build_seed.py`.

`data/tickets/hard.yaml` holds a separate hard set (`H-001` to `H-022`) built around the
situations where the first 80 tickets produced failures: rules found only in the
knowledge base, records that do not match the customer's description, tools failing
part-way, rules settled by the precedence order, longer conversations and pressure.
Run it by itself with `--ids`:

```bash
dispute-desk run-tickets --name base-hard --profile base --ids $(seq -f "H-%03g" 1 22)
```

## Layout

```
config/
  models.yaml            model profiles, prices, the default profile, limits
  policy.md              the dispute policy (goes into the agent's instructions whole)
knowledge/               three documents the agent has to search
data/
  seed.json              generated bank state (scripts/build_seed.py)
  tickets/               tier1.yaml, tier2.yaml, tier3.yaml, retrieval.yaml, hard.yaml
evaluators/              Kitaru evaluators: rule and trajectory checks, reply judges
src/dispute_desk/
  agents/                the agent: prompt, result type, factory
  tools/                 10 read, 6 write, 2 knowledge tools; tracing; fault injection
  store/                 sandboxed bank with system invariants; fixed clock
  knowledge/             section loader and BM25 retriever
  policy/                policy loader
  llm/                   model factory and per-request instrumentation
  orchestration/         runs a case turn by turn; run records; observers; model router
  telemetry/             spans; optional Kitaru adapter
  evals/                 scoring, summary, reports, experiment runner
  domain/                enums, records, action identity
  tickets.py             case and ticket schema
  trace_view.py          live terminal trace
  settings.py            configuration
  cli.py
tests/                   no real model is called
```

## Design decisions worth knowing

- **One agent, by choice.** An earlier version split the work across a planner and four
  specialist agents. On the easiest ticket it used over 100,000 tokens and fetched the
  same records three times, with no gain in correctness. The difficulty here should come
  from the task, not from coordination.
- **The store enforces system invariants, not policy.** Following policy is the agent's
  job and is the thing being measured.
- **Tools return errors as data.** A missing record or a refused write comes back as a
  result the model has to read and handle, because handling it is part of the test.
- **The prompt is identical for every model** and static; the date and case context go in
  the user message. If you tune the prompt for one model, name that experiment separately.
- **No cross-ticket memory.** It would make runs order-dependent and break repeated
  trials. Customer history is read through tools instead.

## Limitations

- **The prompt has been tuned on these tickets.** Rules were added to the agent's prompt
  after reading failures on this ticket set, so results on it overstate how the agent
  would do on unseen cases. Write fresh tickets before drawing conclusions.
- **Scoring is provisional**, as noted above.
- **The policy is illustrative.** It borrows the shape of real dispute handling but is
  not any bank's, network's or regulator's rules. Have a payments specialist review it
  before showing results to a bank.
- **The tickets have not been calibrated against real runs.** Difficulty labels are
  assigned by design (rules in play, traps, failures), not by measured pass rate. After
  the first full run, relabel or replace tickets both models always pass. Some slices
  are thin (one joint-account ticket, two frequent-disputer tickets) and cannot support
  a claim on their own.
- **The knowledge base is small.** With 21 sections, lexical search finds most things.
  It tests whether a model searches, what it asks and how it reads competing results, not
  retrieval at scale.
- **Retrieval is credited when a section is surfaced, not when it is read.**
- **Reply checks are regular expressions.** They catch missing facts and leaked rule ids,
  not unsupported claims or tone.
- **Latency is wall-clock per request.** Time to first token is not captured, and results
  are comparable only if both models are served from the same region.
- **Scripted customers.** Follow-up turns are fixed text. If a model's first reply makes
  the scripted follow-up nonsensical, that turn is not a fair test.
- **Prices in `config/models.yaml` are list prices on one date.** They were read from the
  provider's public pricing page on 7 December 2026. Replace them with the prices on your
  contract before relying on any cost figure.
