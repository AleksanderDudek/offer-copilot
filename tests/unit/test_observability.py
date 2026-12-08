import json
import logging

from agentkit.llm.capabilities import ConfigIssue
from agentkit.tracing import JsonFormatter, bind_emitter, emit, node_scope, safe_extra


def test_reserved_keys_are_logged_not_crashing(caplog: object) -> None:
    logger = logging.getLogger("test.reserved")
    logger.setLevel(logging.INFO)
    handler = logging.StreamHandler()
    records: list[logging.LogRecord] = []
    handler.emit = records.append  # type: ignore[method-assign]
    logger.addHandler(handler)
    payload = {"server": "x", "tool": "t", "args": {"q": 1}, "message": "hi", "msg": "m"}
    logger.info("tool call", extra=safe_extra(payload))
    logger.warning("model config", extra=safe_extra(ConfigIssue("warning", "KEY is not set").as_dict()))
    out = json.loads(JsonFormatter().format(records[0]))
    assert (
        out["msg"] == "tool call"
        and out["x_args"] == {"q": 1}
        and out["x_message"] == "hi"
        and out["x_msg"] == "m"
    )
    assert json.loads(JsonFormatter().format(records[1]))["x_message"] == "KEY is not set"


def test_emit_adds_node_and_respects_binding() -> None:
    got: list[tuple[str, dict[str, object]]] = []
    emit("ignored", {"a": 1})  # no emitter bound: no-op
    with bind_emitter(lambda t, d: got.append((t, d)), run_id="r"), node_scope("writer"):
        emit("x", {"a": 1})
    assert got == [("x", {"a": 1, "node": "writer"})]
