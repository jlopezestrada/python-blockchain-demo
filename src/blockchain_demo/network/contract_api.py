"""What a node can be asked about contracts, as functions from a node to JSON documents."""

from __future__ import annotations

from typing import Any

from blockchain_demo.contracts.assembler import disassemble
from blockchain_demo.contracts.library import EXAMPLES, ContractExample
from blockchain_demo.contracts.vm import TraceStep, code_to_json
from blockchain_demo.errors import ContractError, SerializationError
from blockchain_demo.network.checks import (
    not_found,
    read_fields,
    require_address,
    require_bool,
)
from blockchain_demo.network.node import Node
from blockchain_demo.state import Contract
from blockchain_demo.utils import require_int

MAX_EVENTS = 50
MAX_TRACE = 2_000
_MAX_TRACE_TEXT = 1_000_000
"""Characters on all the stacks of a trace. Without it, an answer could take 100 MB."""

_EXAMPLE_BY_CODE = {example.code: example for example in EXAMPLES.values()}


def _contract_view(node: Node, contract: Contract) -> dict[str, Any]:
    example = _EXAMPLE_BY_CODE.get(contract.code)
    return {
        "address": contract.address,
        "name": contract.name,
        "creator": contract.creator,
        "balance": node.chain.balance_of(contract.address),
        "example": None if example is None else example.name,
    }


def example_of(contract: Contract) -> ContractExample | None:
    """Return the example of the library with exactly the code of a contract."""
    return _EXAMPLE_BY_CODE.get(contract.code)


def find_contract(node: Node, address: str) -> Contract:
    """Return a contract or raise the error for a missing one."""
    try:
        return node.chain.contract(address)
    except ContractError as error:
        raise not_found(str(error)) from error


def contracts(node: Node) -> dict[str, Any]:
    """List the deployed contracts."""
    return {"contracts": [_contract_view(node, item) for item in node.chain.contracts()]}


def contract(node: Node, address: str) -> dict[str, Any]:
    """Return a contract with its program, its storage and its last events."""
    found = find_contract(node, address)
    example = example_of(found)
    events = [
        {
            "height": item.block.height,
            "transaction": item.transaction.hash,
            "name": name,
            "value": v,
        }
        for item in node.chain.history(address)
        if item.receipt.contract == address
        for name, v in reversed(item.receipt.events)
    ]
    return {
        **_contract_view(node, found),
        "source": disassemble(found.code) if example is None else example.source,
        "instructions": code_to_json(found.code),
        "storage": dict(found.storage),
        "methods": None if example is None else _method_views(example),
        "events": events[:MAX_EVENTS],
    }


def _method_views(example: ContractExample) -> list[dict[str, Any]]:
    return [
        {
            "name": method.name,
            "params": [{"name": item.name, "type": str(item.type)} for item in method.params],
            "payable": method.payable,
            "view": method.view,
            "description": method.description,
        }
        for method in example.methods
    ]


def examples() -> dict[str, Any]:
    """Return the contracts of the library."""
    return {
        "examples": [
            {
                "name": example.name,
                "title": example.title,
                "description": example.description,
                "source": example.source,
                "methods": _method_views(example),
            }
            for example in EXAMPLES.values()
        ]
    }


def dry_run(node: Node, address: str, body: object) -> dict[str, Any]:
    """Run a contract on this node only, without changing anything."""
    fields = read_fields(body, {"args"}, {"caller", "amount", "trace"})
    if not isinstance(fields["args"], list):
        raise SerializationError("args must be a list")
    caller = require_address(fields["caller"], "caller") if "caller" in fields else None
    amount = require_int(fields.get("amount", 0), "amount")
    wants_trace = require_bool(fields.get("trace", False), "trace")
    find_contract(node, address)
    recorder = _Recorder()
    result = node.chain.dry_run(
        address,
        *fields["args"],
        caller=caller,
        amount=amount,
        trace=recorder.record if wants_trace else None,
    )
    view = {
        "success": result.success,
        "return_value": result.return_value,
        "gas_used": result.gas_used,
        "error": result.error,
        "events": [{"name": name, "value": value} for name, value in result.events],
        "storage": result.storage,
    }
    return {**view, "trace": recorder.steps} if wants_trace else view


class _Recorder:
    """Keeps the first steps of a run, up to a limit."""

    def __init__(self) -> None:
        self.steps: list[dict[str, Any]] = []
        self._text = 0

    def record(self, step: TraceStep) -> None:
        self._text += sum(len(str(value)) for value in step.stack)
        if len(self.steps) < MAX_TRACE and self._text <= _MAX_TRACE_TEXT:
            self.steps.append(
                {
                    "position": step.position,
                    "instruction": list(step.instruction),
                    "gas_left": step.gas_left,
                    "stack": list(step.stack),
                }
            )
