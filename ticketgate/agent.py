"""A bounded observation/proposal loop. Planners receive data, never authority."""

from collections.abc import Callable
from typing import Protocol

from .gateway import Assignment, Gateway


class PlannerError(Exception):
    """The planner could not produce a usable response."""


class Planner(Protocol):
    def __call__(self, ticket_id: str, observation: dict | None) -> object: ...


def offline_planner(ticket_id: str, observation: dict | None) -> dict:
    if observation is None:
        action = "read_ticket"
    elif observation["verified"] and observation["status"] == "open":
        action = "request_close"
    else:
        action = "finish"
    return {"action": action, "ticket_id": ticket_id}


def run(gateway: Gateway, assignment: Assignment, planner: Planner = offline_planner,
        *, emit: Callable[[dict], None] = lambda event: None) -> dict:
    observation = None
    for _ in range(4):
        try:
            proposal = planner(assignment.ticket_id, observation)
        except PlannerError:
            result = gateway.stop_run(assignment, "planner_error")
            emit(result)
            return result
        result = gateway.submit(assignment, proposal)
        emit(result)
        if result["outcome"] != "allowed":
            return result
        observation = result["ticket"]
    result = gateway.stop_run(assignment, "step_limit")
    emit(result)
    return result
