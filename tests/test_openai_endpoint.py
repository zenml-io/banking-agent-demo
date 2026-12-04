"""The real OpenAI-compatible path, against a local stub server.

Everything else in the suite uses scripted in-process models. This file checks
the part those tests skip: that requests reach an HTTP endpoint in the shape an
OpenAI-compatible server expects, that token usage reported by the server lands
in our spans, and that an endpoint failure is classified as one.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from dispute_desk.domain.enums import Role
from dispute_desk.evals.evaluators import FailureCause, evaluate
from dispute_desk.llm.models import SettingsModelFactory
from dispute_desk.orchestration.pipeline import DisputeDesk
from dispute_desk.orchestration.records import RunStatus
from dispute_desk.settings import ModelProfile, Pricing, Settings


class StubServer:
    """Serves queued chat-completion responses and records the requests it gets."""

    def __init__(self) -> None:
        self.queue: list[tuple[int, dict[str, Any]]] = []
        self.requests: list[dict[str, Any]] = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                stub.requests.append(body)
                status, payload = stub.queue.pop(0)
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/v1"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def tool_call(self, name: str, args: dict[str, Any], *, prompt: int, completion: int) -> None:
        self.queue.append(
            (
                200,
                {
                    "id": f"cmpl-{len(self.queue)}",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "stub-model",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": f"call_{len(self.queue)}",
                                        "type": "function",
                                        "function": {"name": name, "arguments": json.dumps(args)},
                                    }
                                ],
                            },
                        }
                    ],
                    "usage": {
                        "prompt_tokens": prompt,
                        "completion_tokens": completion,
                        "total_tokens": prompt + completion,
                    },
                },
            )
        )

    def close(self) -> None:
        self._server.shutdown()


@pytest.fixture
def stub() -> Iterator[StubServer]:
    server = StubServer()
    yield server
    server.close()


@pytest.fixture
def desk(stub: StubServer, monkeypatch: pytest.MonkeyPatch, policy, seed, knowledge) -> DisputeDesk:
    monkeypatch.setenv("STUB_URL", stub.url)
    monkeypatch.setenv("STUB_KEY", "test-key")
    settings = Settings(
        profiles={
            "stub": ModelProfile(
                model="stub-model",
                base_url_env="STUB_URL",
                api_key_env="STUB_KEY",
                pricing=Pricing(input_per_mtok="2.00", output_per_mtok="10.00"),
                temperature=0.0,
                max_tokens=512,
                extra_body={"reasoning_effort": "high"},
            )
        },
        roles={role: "stub" for role in Role},
    )
    factory = SettingsModelFactory(settings)
    factory.preflight([Role.SINGLE])
    return DisputeDesk(
        settings=settings, model_factory=factory, policy=policy, seed=seed, knowledge=knowledge
    )


async def test_single_agent_run_over_http(desk: DisputeDesk, stub: StubServer, tickets) -> None:
    ticket = tickets["T1-003"]  # pending fuel pre-authorisation
    stub.tool_call("get_transaction", {"transaction_id": "T-9003"}, prompt=3000, completion=40)
    stub.tool_call(
        "close_case",
        {"resolution_code": "pending_not_disputable", "summary": "pending pre-auth"},
        prompt=3400,
        completion=50,
    )
    stub.tool_call(
        "final_result",
        {"customer_message": "The 150.00 EUR is a pending pre-authorisation and will adjust."},
        prompt=3600,
        completion=120,
    )

    run = await desk.run(ticket, mode="single")
    assert run.status is RunStatus.COMPLETED, run.error_message
    assert evaluate(ticket, run).passed

    # Usage reported by the server is what we record and price.
    assert run.usage.model_requests == 3
    assert run.usage.input_tokens == 10_000 and run.usage.output_tokens == 210
    assert float(run.usage.cost_usd) == pytest.approx(10_000 * 2 / 1e6 + 210 * 10 / 1e6)

    # The request is a standard chat-completions call carrying our settings and tools.
    first = stub.requests[0]
    assert first["model"] == "stub-model"
    assert first["temperature"] == 0.0
    assert first["reasoning_effort"] == "high"
    tool_names = {t["function"]["name"] for t in first["tools"]}
    assert {"get_transaction", "file_chargeback", "close_case", "final_result"} <= tool_names
    assert {"search_knowledge", "read_knowledge_section"} <= tool_names
    assert len(tool_names) == 19  # 10 read + 6 write + 2 knowledge + structured output
    system = "\n".join(m["content"] for m in first["messages"] if m["role"] == "system")
    assert "P-04" in system and "2026-11-16" not in system  # static prompt, cacheable
    assert "Today's date: Monday, 16 November 2026" in first["messages"][-1]["content"]
    # The tool result is sent back to the model on the next request.
    assert any(
        m["role"] == "tool" and "pending" in m["content"] for m in stub.requests[1]["messages"]
    )


async def test_http_error_is_an_endpoint_error(
    desk: DisputeDesk, stub: StubServer, tickets
) -> None:
    stub.queue.append(
        (400, {"error": {"message": "model is not loaded", "type": "invalid_request"}})
    )
    run = await desk.run(tickets["T1-003"], mode="single")
    result = evaluate(tickets["T1-003"], run)
    assert run.status is RunStatus.ENDPOINT_ERROR and run.error_role == "single"
    assert not result.scored and result.cause is FailureCause.ENDPOINT_ERROR
