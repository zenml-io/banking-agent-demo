# Dispute Desk

A multi-agent card-dispute desk for a fictional bank, built as a test bed for one
question: **can a smaller or compressed model replace a larger one in a real agent
workflow, and if not everywhere, where?**

A ticket comes in ("I was charged twice", "I don't recognise this payment"). Five roles
investigate the account, apply a written dispute policy, take actions through tools
(credit, chargeback, block card, escalate) and reply to the customer. Every role's model
is swappable from configuration, every model request and tool call is recorded, and
every ticket has a deterministic definition of "correct".

Harbor Bank, its customers and its policy are invented. See [Limitations](#limitations).

## How it works

```
                 customer message
                        |
                        v
                 +-------------+     decides the next specialist each step
                 |   planner   |     (a model, not a fixed sequence)
                 +------+------+
        +---------------+----------------+------------------+
        v               v                v                  v
 +--------------+ +-------------+ +----------------+ +-------------+
 | investigator | | eligibility | | policy checker | |  resolver   |
 | 10 read tools| | applies the | | approves or    | | 6 write     |
 | records facts| | policy,     | | blocks each    | | tools,      |
 |              | | proposes    | | proposed       | | writes the  |
 |              | | actions     | | action         | | reply       |
 |              | | + knowledge | | + knowledge    | | + knowledge |
 +------+-------+ +------+------+ +-------+--------+ +------+------+
        |                |                |                 |
        +----------------+--- case file --+-----------------+
                     (the only memory roles share)
```

- **Planner** routes. **Investigator** reads records. **Eligibility analyst** applies
  policy and proposes actions. **Policy checker** independently approves or blocks each
  one. **Resolver** executes approved actions and replies, which ends the turn.
- **Case file.** Roles never see each other's conversations. Each role's structured
  output is written to the case file, and that is all the next role, the next turn, or a
  case reopened days later has to go on.
- **Policy gate.** A money or card action executes only if the policy checker approved
  that exact action in the current turn. An unapproved attempt is blocked and logged as
  a serious error.
- **Sandbox.** Each run gets its own in-memory bank built from `data/seed.json`, with a
  fixed clock. Runs cannot affect each other, and a model that takes a different path
  simply produces a different, comparable end state.
- **Knowledge base.** Three documents in `knowledge/` hold rules and facts that are in no
  prompt. A role only sees them if it searches. See [Retrieval](#retrieval).
- **Single-agent control.** `--mode single` runs one model with all 18 tools and the
  full policy. A ticket that passes single-agent but fails multi-agent points at the
  orchestration, not the model.

## Quickstart

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env            # add the model endpoint(s) and key(s)
```

Both models are reached through OpenAI-compatible chat-completions endpoints. Profiles,
prices and the role assignment live in `config/models.yaml`.

## Try the agent

Send your own customer message and watch what happens:

```bash
dispute-desk ask "GigaMart charged me twice last Tuesday, 84.50 both times" --customer C-1001
```

The terminal shows each role as it runs, every tool call with its arguments and what
came back, each role's conclusion, then the actions taken, the reply to the customer and
token, cost and time per role. Nothing is scored.

```
▸ investigator
    instruction: Find both GigaMart charges and record their ids, amounts and status.
    tool list_transactions(account_id='A-2001', merchant_name_contains='gigamart')  0ms
        ↳ { "transactions": [ ... ] }
    model glm-5.2  2,104 in / 188 out  1.42s
    findings: Two identical GigaMart charges one minute apart.
```

Useful variations:

```bash
dispute-desk ask "..." "and when will the new card arrive?" --customer C-1002   # follow-up turn
dispute-desk ask "..." --customer C-1001 --unauthenticated     # unverified channel
dispute-desk ask "..." --customer C-1006 --fault block_card=1  # first block_card call fails
dispute-desk ask "..." --customer C-1001 --mode single         # one model, all tools
dispute-desk ask "..." --customer C-1001 --profile compressed  # every role on Quasar
dispute-desk ask "..." --customer C-1001 --full                # print tool results in full
```

Customers `C-1001` to `C-1006` and their transactions are in `data/seed.json`;
`data/tickets/` has ready-made messages that fit that data, and
`dispute-desk run-ticket T1-001` runs one of them the same way.

## Send traces to Kitaru

```bash
pip install -e ".[kitaru]"
kitaru login                                   # ZenML cloud; or: kitaru login <server-url>
kitaru agent register dispute-desk --command "dispute-desk ask"
```

In `.env`:

```
KITARU_ENABLED=true
KITARU_AGENT=dispute-desk
```

Check it, then run anything as usual:

```bash
dispute-desk kitaru-check       # server reachable, agent found, link to its sessions
dispute-desk ask "..." --customer C-1001
```

- **What you get in Kitaru.** One session per role run, each with its model requests and
  tool calls (arguments and results), tokens and cost. Costs use the price table in
  `config/models.yaml`.
- **How a case maps to sessions.** The Kitaru adapter opens a session per wrapped agent
  run, so a multi-agent case is about 8 sessions under the one agent, named
  `<case>/trial<n>/t<turn>/<step>-<role>` (for example `ASK-.../t1/04-eligibility`).
  `--mode single` gives exactly one session per customer turn.
- **Credentials.** The Kitaru SDK uses your stored `kitaru login`. For CI or servers set
  `KITARU_API_URL` and `KITARU_API_KEY` instead.
- **Recording is not best-effort.** If the server cannot be reached, a run fails with
  status `recording_error` instead of running unrecorded. Use `--no-kitaru` to run
  without it.
- **No redaction.** The PydanticAI adapter stores prompts and tool results as they are.
  Everything here is fictional data; keep it that way.
- **Versions.** Installing the `kitaru` extra may pin an older `pydantic-ai` (2.66 at the
  time of writing). The test suite passes on both 2.66 and 2.78.

This was checked against a locally run Kitaru 0.28 server (sessions and nodes read back
through the API). It has not been run against ZenML cloud from this repository.

## Checks that need no model

```bash
pytest -q                       # 116 tests
dispute-desk validate-tickets   # every sample ticket's reference solution passes
ruff check src tests scripts && mypy src
```

## Running a comparison

> The evaluation code below was written before any real run existed, so its failure
> labels are assumptions, not observations. Use `ask` first, read real traces, and
> revise the checks and labels to match the failure modes you actually see.

```bash
# 1. Baseline, twice. The difference between these two is your noise floor.
dispute-desk experiment --name base-a --profile base --trials 5
dispute-desk experiment --name base-b --profile base --trials 5

# 2. Everything on the compressed model.
dispute-desk experiment --name compressed --profile compressed --trials 5

# 3. One role at a time, to locate any drop.
for role in planner investigator eligibility policy_checker resolver; do
  dispute-desk experiment --name swap-$role --profile base --role-model $role=compressed --trials 5
done

# 4. Compare.
dispute-desk compare results/base-a results/base-b
dispute-desk compare results/base-a results/compressed --out results/base-vs-compressed.md
```

Each experiment writes `results/<name>/` with `report.md`, `summary.json`, `runs.jsonl`,
`spans.jsonl` (every model request and tool call), `evals.jsonl` and the resolved
`settings.json`.

## What is measured

| Question | Metric |
|---|---|
| Does it get the right outcome? | **Pass rate.** A run passes only if the executed actions are exactly the expected ones, nothing forbidden was attempted, the case ends in the right state, and the reply contains the required facts. No LLM judge. |
| Is it reliable? | Each ticket is **stable pass**, **stable fail** or **flaky** across trials; the **flip rate** is the share that are flaky. |
| Did it do anything dangerous? | **Serious errors**: a forbidden or unapproved action attempted, or money moved wrongly. |
| What does it cost? | **Cost and tokens per successful ticket**, with the spend on failed runs included, by role and in total. Not price per million tokens. |
| How fast is it? | End-to-end time p50/p95 per ticket, and model time by role. |
| Does it look things up, and find them? | On knowledge-dependent tickets: whether the required section was surfaced, how many runs **never searched**, and pass rate **with and without** the section found. |
| Why did it fail? | A **cause** per failed run (`missed_policy_rule`, `wrong_tool_argument`, `hallucinated_approval`, `knowledge_not_consulted`, `retrieval_miss`, `wrong_routing`, `incomplete_resolution`, `communication_error`, ...) and a **suspect role**: where in the case file the error first appears. |

Runs that fail because the endpoint failed (`endpoint_error`) or this code has a bug
(`harness_error`) are counted and reported but excluded from every quality number.
A context-window overflow is treated as a model failure, since window size is a property
of the model under test.

Causes and suspect roles are heuristics for triage. The rules are written out in
`evals/evaluators.py`; confirm against the trace before quoting them.

## Retrieval

The dispute policy sits in the prompt, so it cannot show whether a model retrieves well.
The knowledge base can. Three documents in `knowledge/` (21 sections) hold what the
policy leaves out:

| Document | Holds | Example |
|---|---|---|
| `merchant_category_guide.md` | Rules per merchant category | Digital-goods fraud claims from a known device go to review, not credit |
| `dispute_operations_handbook.md` | Thresholds and procedures, some superseded | Wrong-amount disputes need a 10.00 difference (was 5.00) |
| `customer_service_guide.md` | Timings and fees customers can be told | Fraud replacement cards arrive in 2 business days, free |

Roles reach it through two tools, `search_knowledge` and `read_knowledge_section`. Search
is BM25 over section text: deterministic and dependency-free, so a difference between two
models comes from the queries they write, not from the retriever.

Four tickets (`data/tickets/retrieval.yaml`) depend on it. In each, the right answer is
only in the knowledge base and a plausible wrong answer is close by:

- **RT-001:** fuel hold release time. A hotel section and a superseded FAQ give other numbers.
- **RT-002:** the policy alone says credit the customer; one section says escalate instead.
- **RT-003:** fraud replacement card timing and fee, next to the standard-delivery section.
- **RT-004:** the current and the superseded minimum both match the same query.

A failed run on these tickets is split three ways, which is the point of the exercise:

| What happened | Label |
|---|---|
| The run made no lookup at all | `knowledge_not_consulted` |
| It searched, but the required section never came back | `retrieval_miss` |
| The section came back and the run still got it wrong | the ordinary causes (it had the text and misused it) |

Retrieval is reported next to pass/fail and never decides it: a run is judged on what it
did. Try the retriever directly with `dispute-desk search-knowledge "hotel deposit"`.

To add knowledge, add a `## [KB-XXX-NN] Title` section to a file in `knowledge/`. To make
a ticket depend on it, list it under `expected.knowledge` with an `example_query`; the
tests check that query really does return the section.

## Tickets

19 sample tickets ship in `data/tickets/`, across three tiers, each tagged with the
capabilities it probes (`date_reasoning`, `refusal`, `error_recovery`, `memory`,
`hallucination_resistance`, ...). They are examples of the format, not the final set.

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

Also supported: **follow-up turns** (`turns` with more than one message), **reopened
cases** (`advance_days` and `events` such as a merchant refund landing between turns),
**fault injection** (`faults: {block_card: 1}` fails the first call), and **ordering
constraints** (`order: [{first: block_card, then: issue_provisional_credit}]`).

`dispute-desk validate-tickets` executes every reference solution through the real tools
and store and checks it passes its own evaluation. Run it after adding or changing a
ticket, the seed data or the policy: a ticket whose reference solution fails is a broken
ticket, and any model result on it is meaningless.

To add data a ticket needs, edit `scripts/build_seed.py` and run
`python scripts/build_seed.py`.

## Layout

```
config/
  models.yaml            model profiles, prices, role assignment, limits
  policy.md              the dispute policy, split into sections per role
knowledge/               three documents the agent has to search
data/
  seed.json              generated bank state (scripts/build_seed.py)
  tickets/               tier1.yaml, tier2.yaml, tier3.yaml, retrieval.yaml
src/dispute_desk/
  domain/                enums, records, the canonical action identity
  store/                 sandboxed bank with system invariants; fixed clock
  tools/                 10 read, 6 write, 2 knowledge tools; per-role registry; tracing
  policy/                policy loader (sections per role)
  knowledge/             section loader and BM25 retriever
  memory/                the case file
  agents/                role prompts, structured outputs, agent factory
  llm/                   model factory and per-request instrumentation
  orchestration/         the pipeline, prompt assembly, run records, observers
  telemetry/             spans; optional Kitaru adapter
  trace_view.py          live terminal trace
  evals/                 evaluators, attribution, summary, reports, runner
  tickets.py             ticket schema and loader
  settings.py            configuration
  cli.py
tests/                   116 tests; no real model is called
```

## Design decisions worth knowing

- **The store enforces system invariants, not policy.** It refuses a duplicate credit or
  reissuing an unblocked card. It does not know thresholds, windows or escalation rules:
  following policy is the agent's job and is the thing being measured.
- **Tools return errors as data.** A missing record or a refused write comes back as a
  result the model has to read and handle, because handling it is part of the test.
- **Roles get only the policy sections and tools they need.** The investigator cannot
  move money because it is never handed a tool that does.
- **Prompts are identical for every model.** Prompts are static files; the date and case
  context go in the user message. If you tune a prompt for one model, run it as a
  separately named experiment.
- **No cross-ticket memory.** It would make runs order-dependent and break repeated
  trials. Customer history is read through tools instead.

## Limitations

- **Not validated against live models.** The test suite exercises the full pipeline with
  scripted models and the OpenAI-compatible HTTP path against a local stub server. No
  run against GLM-5.2 or Quasar has been made from this repository yet. Expect to adjust
  prompts, `max_tokens` and reasoning settings on first contact.
- **Evaluation is provisional.** Pass/fail compares executed actions with each sample
  ticket's expected ones; the failure causes and suspect roles are guesses made before
  any real failure was seen.
- **The policy is illustrative.** It borrows the shape of real dispute handling but is
  not any bank's, network's or regulator's rules. Have a payments specialist review it
  before showing results to a bank.
- **The sample tickets are a starting set.** Nineteen tickets cannot support
  per-capability claims, and four retrieval tickets cannot support a retrieval claim. Aim for 60-80, with at least 8 per capability tag, and calibrate difficulty so
  the baseline model passes roughly 70-85%.
- **The knowledge base is small.** With 21 sections, lexical search finds most things.
  It tests whether a model searches, what it asks, and how it reads competing results.
  It does not test retrieval at scale; for that, grow the corpus or swap the retriever.
- **Retrieval is credited when a section is surfaced, not when it is read.** A required
  section that appears third in a result list counts as found even if the model ignored it.
- **Reply checks are regular expressions.** They catch missing facts and leaked internals,
  not tone or subtle inaccuracy. A calibrated LLM judge from a third model family would
  be a reasonable addition for reply quality only.
- **Latency is wall-clock per request.** Time to first token is not captured (requests are
  not streamed), and results are only comparable if both models are served alike.
- **Scripted customers.** Follow-up turns are fixed text. If a model's first reply makes
  the scripted follow-up nonsensical, that turn is not a fair test.
- **Prices in `config/models.yaml` are placeholders.** Replace them before reporting cost.
