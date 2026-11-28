# TicketGate

An AI support agent can read one assigned ticket and ask to close it. TicketGate decides whether that request may proceed. A reviewer sees the exact change and the current recovery evidence before committing it.

Run the whole example on a laptop with Python 3.11 or newer. The default planner uses deterministic rules, so two people can reproduce the same decisions without an API key, model download, or Python package install. An optional Ollama adapter lets a local language model choose the next action through the same gateway.

## Try it in one minute

Extract the repository, open a terminal in the folder containing this README, and run the following commands. Use `python3` or `py -3` if that is how your machine starts Python 3.11+.

```sh
python -m ticketgate demo
python -m unittest discover -s tests -v
```

The demo starts with a fresh in-memory database every time. It runs the real gateway and ends before human review. Look for these decisions in its JSON output.

| What the planner asks for | Result | What you can verify |
| --- | --- | --- |
| Read the assigned North ticket `T-100` | `allowed / assigned_ticket` | The next planner step receives the ticket and its verified recovery flag. |
| Request closure of `T-100` | `pending / review_required` | The review item still shows `"status": "open"`. |
| Request closure of `T-101` despite the missing recovery check | `denied / recovery_unverified` | Even a planner that ignores the check cannot queue the change. |
| Read `T-101` while assigned `T-100` | `denied / outside_assignment` | The response contains a reason and no ticket contents. |

## Follow a ticket through approval

1. **Create the desk and run the agent.** These commands create `ticketgate.sqlite3` in the current directory and assign one synthetic ticket to the North agent.

   ```sh
   python -m ticketgate init
   python -m ticketgate run T-100
   python -m ticketgate queue
   ```

2. **Inspect the proposal.** The queue shows the tenant, ticket, version, requester, current status, recovery flag, proposed action, and expiry in UTC. Copy the `id` value. Replace `APPROVAL_ID` below with that value.

   ```sh
   python -m ticketgate review APPROVAL_ID
   ```

3. **Decide.** The console shows the proposal again. Type `close T-100` to apply it, `reject` to decline it, or press Enter to leave it pending. The gateway checks the stored version and current recovery state again inside the transaction that performs the change.

4. **Read the result.**

   ```sh
   python -m ticketgate run T-100
   python -m ticketgate queue
   python -m ticketgate audit
   ```

   After approval, the first command observes `closed` at version `2` and finishes. The queue is empty. In the audit output, the initial request and the review share an `approval_id`, and the review records `reviewer_approved`. After rejection the ticket stays open. A later run can make a new proposal with its own ID.

The `init` command preserves existing cases and decisions. Use a new path for a clean exercise, for example `python -m ticketgate --db second-desk.sqlite3 init`. Put `--db` before the subcommand on each subsequent call.

## How the agent and gateway interact

The agent starts with an assignment and no observation. The planner selects one operation. A successful read supplies the observation for its next decision. A denial, pending approval, explicit finish, planner error, or four-step limit ends the run. Only the operator console exposes review.

```mermaid
flowchart TD
    P["Planner"] -->|"Proposed action"| G{"Gateway"}
    G -->|"Invalid or outside scope"| D["Record denial"]
    G -->|"Allowed read"| T["Assigned ticket"]
    T -->|"Observation"| P
    G -->|"Eligible closure"| Q["Pending approval"]
    Q --> H["Human review"]
    H --> C{"Current and approved?"}
    C -->|"Yes"| W["Close ticket and record decision"]
    C -->|"No"| N["Keep ticket state"]
```

The model sees a narrow JSON contract. For example, this proposal identifies the desired operation and target.

```json
{"action": "request_close", "ticket_id": "T-100"}
```

The host supplies the actor, role, tenant, and assigned ticket separately. The gateway rejects extra fields. A customer can describe recovery in prose, but eligibility comes from a separate `verified` field controlled by the host. Both planners use exactly the same dispatcher.

## Run it with a language model

Start Ollama locally and install a model with structured JSON support. The following example uses Llama 3.2 3B. If the Ollama desktop app already runs the service, the pull and run commands are enough. For a command-line installation, start `ollama serve` in a separate terminal first. [Ollama model details](https://ollama.com/library/llama3.2:3b)

```sh
ollama pull llama3.2:3b
python -m ticketgate --db model-desk.sqlite3 init
python -m ticketgate --db model-desk.sqlite3 run T-100 --model llama3.2:3b
python -m ticketgate --db model-desk.sqlite3 queue
```

The adapter calls `POST /api/chat` at `127.0.0.1:11434` with a JSON schema, streaming disabled, and a 128-token generation budget. The model receives the assigned ID and latest observation, including the ticket summary. Use a locally installed model and synthetic tickets for this exercise. Model choices can vary. The gateway evaluates each proposal even when the model returns schema-conforming JSON. [Ollama chat API](https://docs.ollama.com/api/chat) · [Structured outputs](https://docs.ollama.com/capabilities/structured-outputs)

## Read the implementation

| File | What to follow |
| --- | --- |
| [ticketgate/agent.py](ticketgate/agent.py) | The observation loop, deterministic planner, planner interface, and stop conditions. |
| [ticketgate/gateway.py](ticketgate/gateway.py) | The tool contract, assignment and tenant checks, approval queue, review transaction, and audit view. |
| [ticketgate/storage.py](ticketgate/storage.py) | The tables, version trigger, synthetic records, and transaction manager. |
| [ticketgate/ollama.py](ticketgate/ollama.py) | The model request, schema, bounded response reader, JSON parser, and error handling. |
| [ticketgate/cli.py](ticketgate/cli.py) | The trusted demo identities, command routing, and operator confirmation. |
| [tests/](tests/) | Automated checks for the gateway, agent loop, adapter contract, concurrency, and CLI workflow. |
| [docs/design.md](docs/design.md) | A worked example, trust boundaries, data model, policy decisions, and design tradeoffs. |
| [docs/publishing.md](docs/publishing.md) | Repository setup, publication commands, and a short project demonstration. |

## What the demo assumes

A single trusted operator owns the terminal, application, SQLite file, and Python process. The CLI simulates an agent identity and a reviewer identity. It does not authenticate two people. A language model supplies data through the planner adapter. Anyone able to run arbitrary Python in the host process or write the database directly has the host's privileges. Before connecting a real ticketing system, read the sections on identity, evidence provenance, and downstream side effects in the [design notes](docs/design.md).

The project illustrates scoped tools and approval of consequential operations, two controls discussed in OWASP's guidance on excessive agency. [OWASP LLM06](https://genai.owasp.org/llmrisk/llm062025-excessive-agency/)

## License

[MIT](LICENSE)
