"""Deterministic source builders for spec-derived protected workspace files."""

from __future__ import annotations

import json
from typing import Any

from service_factory.render.spec_surfaces import EventView, FieldView, OperationView
from service_factory.spec.models import NormalizedSpec


def _json_literal(value: Any) -> str:
    text = json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False)
    chunks: list[str] = []
    for line in text.splitlines(keepends=True):
        start = 0
        while start < len(line):
            end = len(line)
            while end > start and len(f"    {line[start:end]!r}") > 96:
                end -= 1
            if end == start:
                end += 1
            chunks.append(f"    {line[start:end]!r}")
            start = end
    return "json.loads(\n" + "\n".join(chunks) + "\n)"


def _dataclass_block(name: str, fields: list[FieldView]) -> list[str]:
    ordered = [field for field in fields if not field.optional] + [
        field for field in fields if field.optional
    ]
    lines = ["@dataclass(frozen=True, slots=True)", f"class {name}:"]
    if not ordered:
        lines.append("    pass")
    else:
        lines.extend(f"    {field.dataclass_decl}" for field in ordered)
    return lines


def _collect_type_names(fields: list[FieldView], names: set[str]) -> None:
    for field in fields:
        if "Any" in field.py_type:
            names.add("Any")
        if "Literal" in field.py_type:
            names.add("Literal")


def contracts_source(context: dict[str, Any]) -> str:
    events: list[EventView] = context["events"]
    operations: list[OperationView] = context["operations"]
    type_names: set[str] = {"Protocol"}
    chunks: list[list[str]] = []

    for event in events:
        _collect_type_names(event.data_fields, type_names)
        chunks.append(_dataclass_block(event.data_class, event.data_fields))

    publisher_lines = ["class EventPublisher(Protocol):"]
    if events:
        for event in events:
            publisher_lines.append(
                f"    def {event.publish_method}(self, data: {event.data_class}, *, "
                "key: str) -> None: ..."
            )
    else:
        publisher_lines.append("    pass")
    chunks.append(publisher_lines)

    for operation in operations:
        _collect_type_names(operation.request_fields, type_names)
        _collect_type_names(operation.result_fields, type_names)
        chunks.append(_dataclass_block(operation.command_class, operation.request_fields))
        chunks.append(_dataclass_block(operation.result_class, operation.result_fields))
        chunks.append(
            [
                f"class {operation.handler_class}(Protocol):",
                f"    def handle(self, command: {operation.command_class}) -> "
                f"{operation.result_class}: ...",
            ]
        )

    for event in events:
        if event.role != "consumed" or event.handler_class is None:
            continue
        chunks.append(
            [
                f"class {event.handler_class}(Protocol):",
                f"    def handle(self, event: {event.data_class}) -> None: ...",
            ]
        )

    typing_line = "from typing import " + ", ".join(sorted(type_names))
    lines = [
        '"""Typed application contracts generated from the service spec."""',
        "",
        "from __future__ import annotations",
        "",
        "from dataclasses import dataclass",
        typing_line,
        "",
        "",
        "class EventPublishError(RuntimeError):",
        '    """Raised when an event cannot be published to the broker."""',
        "",
        '    def __init__(self, message: str, *, reason: str = "publish_failed") -> None:',
        "        super().__init__(message)",
        "        self.reason = reason",
    ]
    for chunk in chunks:
        lines.extend(["", ""])
        lines.extend(chunk)
    lines.append("")
    return "\n".join(lines)


def _pydantic_model_block(name: str, fields: list[FieldView], *, extra_forbid: bool) -> list[str]:
    lines = [f"class {name}(BaseModel):"]
    body: list[str] = []
    if extra_forbid:
        body.append('    model_config = ConfigDict(extra="forbid")')
    if fields:
        if extra_forbid:
            body.append("")
        body.extend(f"    {field.pydantic_decl}" for field in fields)
    if not body:
        body.append("    pass")
    lines.extend(body)
    return lines


def http_source(context: dict[str, Any]) -> str:
    package: str = context["package"]
    operations: list[OperationView] = context["operations"]
    type_names: set[str] = {"Any"}
    uses_config = False
    uses_field = False
    contracts_imports: set[str] = {"EventPublishError", "EventPublisher"}
    use_case_imports: set[tuple[str, str]] = set()
    chunks: list[list[str]] = []

    for operation in operations:
        if operation.request_model is not None:
            chunks.append(
                _pydantic_model_block(
                    operation.request_model,
                    operation.request_fields,
                    extra_forbid=operation.request_extra_forbid,
                )
            )
            uses_config = uses_config or operation.request_extra_forbid
            _collect_type_names(operation.request_fields, type_names)
            uses_field = uses_field or any(
                "Field(" in field.pydantic_decl for field in operation.request_fields
            )
        chunks.append(
            _pydantic_model_block(
                operation.response_model,
                operation.result_fields,
                extra_forbid=operation.response_extra_forbid,
            )
        )
        uses_config = uses_config or operation.response_extra_forbid
        _collect_type_names(operation.result_fields, type_names)
        uses_field = uses_field or any(
            "Field(" in field.pydantic_decl for field in operation.result_fields
        )
        contracts_imports.add(operation.command_class)
        use_case_imports.add((operation.handler_module, operation.handler_class))

    gate_lines = [
        "class PublishGate:",
        '    """Bounded admission and dedicated executor for blocking handlers."""',
        "",
        "    def __init__(",
        "        self, *, max_concurrency: int, admission_timeout_seconds: float",
        "    ) -> None:",
        "        self._admission_timeout_seconds = admission_timeout_seconds",
        "        self._semaphore = asyncio.Semaphore(max_concurrency)",
        "        self._executor = ThreadPoolExecutor(",
        '            max_workers=max_concurrency, thread_name_prefix="publish"',
        "        )",
        "        self._closed = False",
        "",
        "    async def run(self, function: Callable[..., Any], *args: Any) -> Any:",
        "        if self._closed:",
        '            raise EventPublishError("event publish failed", reason="publisher_failed")',
        "        try:",
        "            await asyncio.wait_for(",
        "                self._semaphore.acquire(),",
        "                timeout=self._admission_timeout_seconds,",
        "            )",
        "        except TimeoutError:",
        '            raise EventPublishError("event publish overloaded", '
        'reason="overload") from None',
        "        loop = asyncio.get_running_loop()",
        "        try:",
        "            future = loop.run_in_executor(self._executor, function, *args)",
        "        except Exception:",
        "            self._semaphore.release()",
        "            raise",
        "",
        "        def _release(_future: Any) -> None:",
        "            try:",
        "                loop.call_soon_threadsafe(self._semaphore.release)",
        "            except RuntimeError:",
        "                pass",
        "",
        "        future.add_done_callback(_release)",
        "        return await asyncio.shield(future)",
        "",
        "    def close(self) -> None:",
        "        self._closed = True",
        "        self._executor.shutdown(wait=True, cancel_futures=True)",
        "",
        "    async def aclose(self) -> None:",
        "        self._closed = True",
        "        await asyncio.to_thread(",
        "            self._executor.shutdown, wait=True, cancel_futures=True",
        "        )",
    ]
    chunks.append(gate_lines)

    router_lines = [
        "def create_router(publisher: EventPublisher, gate: PublishGate) -> APIRouter:",
        "    router = APIRouter()",
    ]
    for operation in operations:
        router_lines.append(
            f"    handler_{operation.use_case} = {operation.handler_class}(publisher)"
        )
    if operations:
        router_lines.append("")
    for index, operation in enumerate(operations):
        handler_var = f"handler_{operation.use_case}"
        decorator_args = (
            f'"{operation.path}", '
            f"status_code={operation.success_status}, "
            f"response_model={operation.response_model}"
        )
        router_lines.append(f"    @router.{operation.method.lower()}({decorator_args})")
        if operation.request_model is not None:
            router_lines.append(
                f"    async def {operation.use_case}(body: {operation.request_model}) -> "
                f"{operation.response_model}:"
            )
            if operation.request_fields:
                assignments = ", ".join(
                    f"{field.name}=body.{field.name}" for field in operation.request_fields
                )
                router_lines.append(f"        command = {operation.command_class}({assignments})")
            else:
                router_lines.append(f"        command = {operation.command_class}()")
        else:
            router_lines.append(
                f"    async def {operation.use_case}() -> {operation.response_model}:"
            )
            router_lines.append(f"        command = {operation.command_class}()")
        router_lines.append(f"        result = await gate.run({handler_var}.handle, command)")
        if operation.result_fields:
            result_args = ", ".join(
                f"{field.name}=result.{field.name}" for field in operation.result_fields
            )
            router_lines.append(f"        return {operation.response_model}({result_args})")
        else:
            router_lines.append(f"        return {operation.response_model}()")
        if index != len(operations) - 1:
            router_lines.append("")
    router_lines.extend(["", "    return router"])
    chunks.append(router_lines)

    lines = [
        '"""HTTP inbound adapter generated from the OpenAPI contract."""',
        "",
        "from __future__ import annotations",
        "",
        "import asyncio",
        "from collections.abc import Callable",
        "from concurrent.futures import ThreadPoolExecutor",
        "from typing import " + ", ".join(sorted(type_names)),
        "",
        "from fastapi import APIRouter",
        "from pydantic import "
        + ", ".join(
            sorted(
                [
                    "BaseModel",
                    *(["ConfigDict"] if uses_config else []),
                    *(["Field"] if uses_field else []),
                ]
            )
        ),
        "",
        f"from {package}.application.contracts import "
        + ", ".join(sorted(contracts_imports, key=str.lower)),
    ]
    for module, handler_class in sorted(use_case_imports):
        lines.append(
            f"from {package}.application.use_cases.{module}.handler import {handler_class}"
        )
    for chunk in chunks:
        lines.extend(["", "", *chunk])
    lines.append("")
    return "\n".join(lines)


def kafka_source(context: dict[str, Any]) -> str:
    package: str = context["package"]
    events: list[EventView] = context["events"]
    data_classes = sorted({event.data_class for event in events})
    contracts_names = sorted([*data_classes, "EventPublishError"])
    consumed_events = [event for event in events if event.role == "consumed"]
    has_consumer = bool(consumed_events)
    output_topics: list[str] = []
    for event in events:
        if event.topic not in output_topics:
            output_topics.append(event.topic)

    topic_lines = ["EVENT_TOPICS: dict[str, str] = {"]
    for event in events:
        topic_lines.append(f'    "{event.name}": "{event.topic}",')
    topic_lines.append("}")
    output_topic_lines = [
        "OUTPUT_TOPICS: list[str] = [" + ", ".join(f'"{topic}"' for topic in output_topics) + "]"
    ]

    const_lines = ["_ENVELOPE_CONSTANTS: dict[str, dict[str, Any]] = {"]
    for event in events:
        const_lines.append(
            f'    "{event.name}": {{"event_type": "{event.envelope_event_type}", '
            f'"schema_version": {event.envelope_schema_version}, '
            f'"source": "{event.envelope_source}"}},'
        )
    const_lines.append("}")

    schema_map = {event.name: event.payload_schema for event in events}
    import_lines = [
        "import json",
        "import logging",
        "import threading",
        "import time",
        "from dataclasses import asdict, dataclass"
        if has_consumer
        else "from dataclasses import asdict",
        "from datetime import UTC, datetime",
        "from typing import Any",
        "from uuid import uuid4",
        "",
        "import structlog",
        (
            "from confluent_kafka import Consumer, KafkaError, Producer, TopicPartition"
            if has_consumer
            else "from confluent_kafka import Producer"
        ),
        "from confluent_kafka.admin import AdminClient",
        "",
        f"from {package}.application.contracts import " + ", ".join(contracts_names),
        f"from {package}.infrastructure.metrics import record_event_produced",
    ]
    source_lines: list[str] = [
        '"""Kafka adapter generated from the event contract."""',
        "",
        "from __future__ import annotations",
        "",
        *import_lines,
        "",
        *topic_lines,
        "",
        *output_topic_lines,
        "",
        *const_lines,
        "",
        "logger = structlog.get_logger(__name__)",
        '_KAFKA_LOGGER = logging.getLogger("confluent_kafka")',
    ]
    if has_consumer:
        source_lines.extend(
            [
                "",
                "EVENT_SCHEMAS: dict[str, dict[str, Any]] = " + _json_literal(schema_map),
                "",
                "def _now() -> str:",
                '    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")',
                "",
                "",
                "def build_envelope(",
                "    event_type: str,",
                "    data: dict[str, Any],",
                "    *,",
                "    occurred_at: str | None = None,",
                ") -> dict[str, Any]:",
                "    constants = _ENVELOPE_CONSTANTS[event_type]",
                "    return {",
                '        "event_id": str(uuid4()),',
                '        "event_type": constants["event_type"],',
                '        "schema_version": constants["schema_version"],',
                '        "source": constants["source"],',
                '        "occurred_at": occurred_at or _now(),',
                '        "data": data,',
                "    }",
                "",
                "",
                "def encode_envelope(envelope: dict[str, Any]) -> bytes:",
                "    return json.dumps(",
                "        envelope, sort_keys=True, separators=(',', ':'), ensure_ascii=False",
                '    ).encode("utf-8")',
                "",
                "",
                "def decode_event(raw: bytes) -> dict[str, Any]:",
                "    try:",
                '        payload = json.loads(raw.decode("utf-8"))',
                "    except (UnicodeDecodeError, json.JSONDecodeError) as exc:",
                '        raise ValueError("invalid event envelope") from exc',
                "    if not isinstance(payload, dict):",
                '        raise ValueError("invalid event envelope")',
                "    required = {",
                '        "event_id",',
                '        "event_type",',
                '        "schema_version",',
                '        "source",',
                '        "occurred_at",',
                '        "data",',
                "    }",
                "    if not required <= set(payload):",
                '        raise ValueError("invalid event envelope")',
                '    event_type = payload.get("event_type")',
                "    if not isinstance(event_type, str) or event_type not in EVENT_SCHEMAS:",
                '        raise ValueError("unknown event type")',
                '    if not isinstance(payload.get("data"), dict):',
                '        raise ValueError("invalid event data")',
                "    return payload",
                "",
                "",
                "@dataclass(frozen=True, slots=True)",
                "class KafkaMessage:",
                "    topic: str",
                "    partition: int",
                "    offset: int",
                "    key: str | None",
                "    value: bytes",
                "",
                "",
            ]
        )
    else:
        source_lines.extend(
            [
                "",
                "def _now() -> str:",
                '    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")',
                "",
                "",
                "def build_envelope(",
                "    event_type: str,",
                "    data: dict[str, Any],",
                "    *,",
                "    occurred_at: str | None = None,",
                ") -> dict[str, Any]:",
                "    constants = _ENVELOPE_CONSTANTS[event_type]",
                "    return {",
                '        "event_id": str(uuid4()),',
                '        "event_type": constants["event_type"],',
                '        "schema_version": constants["schema_version"],',
                '        "source": constants["source"],',
                '        "occurred_at": occurred_at or _now(),',
                '        "data": data,',
                "    }",
                "",
                "",
                "def encode_envelope(envelope: dict[str, Any]) -> bytes:",
                "    return json.dumps(",
                "        envelope, sort_keys=True, separators=(',', ':'), ensure_ascii=False",
                '    ).encode("utf-8")',
                "",
                "",
            ]
        )
    source_lines.extend(
        [
            "class _Delivery:",
            '    __slots__ = ("done", "error")',
            "",
            "    def __init__(self) -> None:",
            "        self.done = threading.Event()",
            "        self.error: Any = None",
            "",
            "    def complete(self, error: Any) -> None:",
            "        self.error = error",
            "        self.done.set()",
            "",
            "",
            "class KafkaPublisherAdapter:",
            "    def __init__(",
            "        self,",
            "        *,",
            "        bootstrap_servers: str,",
            "        security_protocol: str | None = None,",
            "        sasl_mechanism: str | None = None,",
            "        sasl_username: str | None = None,",
            "        sasl_password: str | None = None,",
            "        delivery_timeout_seconds: float = 10.0,",
            "    ) -> None:",
            "        config: dict[str, Any] = {",
            '            "bootstrap.servers": bootstrap_servers,',
            '            "enable.idempotence": True,',
            '            "acks": "all",',
            '            "message.timeout.ms": max(1, int(delivery_timeout_seconds * 1000)),',
            "        }",
            '        admin_config: dict[str, Any] = {"bootstrap.servers": bootstrap_servers}',
            "        if security_protocol:",
            '            config["security.protocol"] = security_protocol',
            '            admin_config["security.protocol"] = security_protocol',
            "        if sasl_mechanism:",
            '            config["sasl.mechanism"] = sasl_mechanism',
            '            admin_config["sasl.mechanism"] = sasl_mechanism',
            "        if sasl_username:",
            '            config["sasl.username"] = sasl_username',
            '            admin_config["sasl.username"] = sasl_username',
            "        if sasl_password:",
            '            config["sasl.password"] = sasl_password',
            '            admin_config["sasl.password"] = sasl_password',
            "        self._config = config",
            "        self._admin_config = admin_config",
            "        self._delivery_timeout_seconds = delivery_timeout_seconds",
            "        self._producer = Producer(config, logger=_KAFKA_LOGGER)",
            "        self._admin_client: Any = None",
            "        self._admin_lock = threading.Lock()",
            "        self._pending_lock = threading.Lock()",
            "        self._pending: set[_Delivery] = set()",
            "        self._poller_failed = threading.Event()",
            "        self._stop_event = threading.Event()",
            "        self._poller = threading.Thread(",
            '            target=self._poll_loop, name="kafka-delivery-poller", daemon=True',
            "        )",
            "        self._poller.start()",
            "",
            "    def _poll_loop(self) -> None:",
            "        while not self._stop_event.is_set():",
            "            try:",
            "                self._producer.poll(0.05)",
            "            except Exception:",
            '                logger.error("kafka_poller_failed")',
            "                self._poller_failed.set()",
            "                self._fail_pending()",
            "                return",
            "",
            "    def _fail_pending(self) -> None:",
            "        with self._pending_lock:",
            "            pending = list(self._pending)",
            "            self._pending.clear()",
            "        for delivery in pending:",
            '            delivery.complete(RuntimeError("publisher unavailable"))',
            "",
            "    def is_healthy(self) -> bool:",
            "        return not self._poller_failed.is_set()",
            "",
            "    def _metadata_client(self) -> Any:",
            "        with self._admin_lock:",
            "            if self._admin_client is None:",
            "                self._admin_client = AdminClient(\n"
            "                    self._admin_config, logger=_KAFKA_LOGGER\n"
            "                )",
            "            return self._admin_client",
            "",
            "    def _publish(\n"
            "        self, event_type: str, data: dict[str, Any], *, key: str\n"
            "    ) -> None:",
            "        topic = EVENT_TOPICS[event_type]",
            "        payload = encode_envelope(build_envelope(event_type, data))",
            "        delivery = _Delivery()",
            "        with self._pending_lock:",
            "            if self._poller_failed.is_set():",
            "                raise EventPublishError(",
            '                    "event publish failed", reason="publisher_failed"',
            "                )",
            "            self._pending.add(delivery)",
            "",
            "        def on_delivery(err: Any, _msg: Any) -> None:",
            "            if err is None:",
            "                record_event_produced(topic=topic, event=event_type)",
            "            delivery.complete(err)",
            "            with self._pending_lock:",
            "                self._pending.discard(delivery)",
            "",
            "        try:",
            "            self._producer.produce(",
            "                topic=topic,",
            '                key=key.encode("utf-8"),',
            "                value=payload,",
            "                on_delivery=on_delivery,",
            "            )",
            "        except Exception as exc:",
            "            with self._pending_lock:",
            "                self._pending.discard(delivery)",
            '            raise EventPublishError("event publish failed", '
            'reason="produce_error") from exc',
            "        if self._poller_failed.is_set():",
            "            with self._pending_lock:",
            "                self._pending.discard(delivery)",
            "            raise EventPublishError(",
            '                "event publish failed", reason="publisher_failed"',
            "            )",
            "        if not delivery.done.wait(self._delivery_timeout_seconds):",
            "            with self._pending_lock:",
            "                self._pending.discard(delivery)",
            "            raise EventPublishError("
            '"event publish timed out", reason="delivery_timeout")',
            "        if delivery.error is not None:",
            "            reason = (",
            '                "publisher_failed" if self._poller_failed.is_set() '
            'else "delivery_error"',
            "            )",
            '            raise EventPublishError("event publish failed", reason=reason)',
            "",
            "    def ping(self, timeout: float = 1.0) -> None:",
            "        if self._poller_failed.is_set():",
            '            raise RuntimeError("event broker unavailable")',
            "        deadline = time.monotonic() + max(0.0, float(timeout))",
            "        remaining = deadline - time.monotonic()",
            "        if remaining <= 0:",
            '            raise RuntimeError("event broker unavailable")',
            "        try:",
            "            metadata = self._metadata_client().list_topics(timeout=remaining)",
            "            topics = metadata.topics",
            "        except Exception as exc:",
            '            raise RuntimeError("event broker unavailable") from exc',
            "        for topic in OUTPUT_TOPICS:",
            "            topic_metadata = topics.get(topic)",
            "            if (",
            "                topic_metadata is None",
            '                or getattr(topic_metadata, "error", None) is not None',
            "            ):",
            '                raise RuntimeError("event broker unavailable")',
            '            partitions = getattr(topic_metadata, "partitions", None)',
            "            if not isinstance(partitions, dict) or not partitions:",
            '                raise RuntimeError("event broker unavailable")',
            "            for partition_metadata in partitions.values():",
            '                if getattr(partition_metadata, "error", None) is not None:',
            '                    raise RuntimeError("event broker unavailable")',
            '                leader = getattr(partition_metadata, "leader", None)',
            "                if not isinstance(leader, int) or leader < 0:",
            '                    raise RuntimeError("event broker unavailable")',
            "        if self._poller_failed.is_set():",
            '            raise RuntimeError("event broker unavailable")',
            "",
            "    def close(self) -> None:",
            "        self._stop_event.set()",
            "        if self._poller.is_alive():",
            "            self._poller.join(timeout=2.0)",
            "        self._producer.flush(5.0)",
            "        self._fail_pending()",
        ]
    )
    for event in events:
        source_lines.extend(
            [
                "",
                f"    def {event.publish_method}(self, data: {event.data_class}, *, "
                "key: str) -> None:",
                f'        self._publish("{event.name}", asdict(data), key=key)',
            ]
        )
    if has_consumer:
        source_lines.extend(
            [
                "",
                "",
                "class KafkaEventConsumer:",
                "    def __init__(",
                "        self,",
                "        *,",
                "        bootstrap_servers: str,",
                "        group_id: str,",
                "        topics: list[str],",
                "        poll_timeout_seconds: float = 1.0,",
                "        security_protocol: str | None = None,",
                "        sasl_mechanism: str | None = None,",
                "        sasl_username: str | None = None,",
                "        sasl_password: str | None = None,",
                "    ) -> None:",
                "        config: dict[str, Any] = {",
                '            "bootstrap.servers": bootstrap_servers,',
                '            "group.id": group_id,',
                '            "enable.auto.commit": False,',
                '            "enable.auto.offset.store": False,',
                '            "auto.offset.reset": "earliest",',
                '            "enable.partition.eof": False,',
                "        }",
                "        if security_protocol:",
                '            config["security.protocol"] = security_protocol',
                "        if sasl_mechanism:",
                '            config["sasl.mechanism"] = sasl_mechanism',
                "        if sasl_username:",
                '            config["sasl.username"] = sasl_username',
                "        if sasl_password:",
                '            config["sasl.password"] = sasl_password',
                "        self._consumer = Consumer(config, logger=_KAFKA_LOGGER)",
                "        self._topics = list(topics)",
                "        self._poll_timeout_seconds = poll_timeout_seconds",
                "",
                "    def start(",
                "        self, start_offsets: dict[str, dict[int, int] | None] | None = None",
                "    ) -> None:",
                "        if start_offsets is None or not all(",
                "            start_offsets.get(topic) for topic in self._topics",
                "        ):",
                "            self._consumer.subscribe(self._topics)",
                "            return",
                "        self._consumer.assign([",
                "            TopicPartition(topic, partition, offset)",
                "            for topic in self._topics",
                "            for partition, offset in (start_offsets[topic] or {}).items()",
                "        ])",
                "",
                "    def poll(self, timeout: float | None = None) -> KafkaMessage | None:",
                "        poll_timeout = (",
                "            self._poll_timeout_seconds if timeout is None else timeout",
                "        )",
                "        message = self._consumer.poll(poll_timeout)",
                "        if message is None:",
                "            return None",
                "        error = message.error()",
                "        if error is not None:",
                "            if error.code() == KafkaError.UNKNOWN_TOPIC_OR_PART:",
                "                return None",
                '            raise RuntimeError("event consume failed")',
                "        raw_key = message.key()",
                "        raw_value = message.value()",
                "        topic = message.topic()",
                "        partition = message.partition()",
                "        offset = message.offset()",
                "        if topic is None or partition is None or offset is None:",
                '            raise RuntimeError("event consume failed")',
                "        key_text = (",
                '            raw_key.decode("utf-8", errors="replace")',
                "            if raw_key is not None",
                "            else None",
                "        )",
                "        return KafkaMessage(",
                "            topic=topic,",
                "            partition=partition,",
                "            offset=offset,",
                "            key=key_text,",
                '            value=raw_value if raw_value is not None else b"",',
                "        )",
                "",
                "    def commit(self, message: KafkaMessage) -> None:",
                "        self._consumer.commit(",
                "            offsets=[",
                "                TopicPartition(",
                "                    message.topic, message.partition, message.offset + 1",
                "                )",
                "            ],",
                "            asynchronous=False,",
                "        )",
                "",
                "    def close(self) -> None:",
                "        self._consumer.close()",
                "",
            ]
        )
    return "\n".join(source_lines)


def metrics_source(context: dict[str, Any]) -> str:
    service_name: str = context["service_name"]
    operations: list[OperationView] = context["operations"]
    events: list[EventView] = context["events"]
    has_consumed_events = any(event.role == "consumed" for event in events)
    framework_routes = (
        "/health/live",
        "/health/ready",
        "/openapi.json",
        "/docs",
        "/docs/oauth2-redirect",
        "/redoc",
    )
    route_paths = [*framework_routes, *(operation.path for operation in operations)]
    routes = "[" + ", ".join(f'"{route}"' for route in route_paths) + "]"
    event_names = "[" + ", ".join(f'"{event.name}"' for event in events) + "]"
    http_series = ", ".join(
        f"({operation.method.upper()!r}, {operation.path!r}, {str(operation.success_status)!r})"
        for operation in operations
    )
    event_series = ", ".join(
        f"({event.name!r}, {event.topic!r}, {event.role!r})" for event in events
    )
    lines = [
        '"""Prometheus metrics for the generated service."""',
        "",
        "from __future__ import annotations",
        "",
        "from prometheus_client import (",
        "    CollectorRegistry,",
        "    Counter,",
        "    Histogram,",
        "    generate_latest,",
        "    start_http_server,",
        ")",
        "",
        f'SERVICE_NAME = "{service_name}"',
        f"HTTP_ROUTES = {routes}",
        'HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD")',
        'UNMATCHED_ROUTE = "unmatched"',
        'UNKNOWN_METHOD = "OTHER"',
        'UNKNOWN_STATUS = "unknown"',
        "PUBLISH_FAILURE_REASONS = (",
        '    "delivery_timeout",',
        '    "delivery_error",',
        '    "produce_error",',
        '    "publisher_failed",',
        '    "overload",',
        '    "publish_failed",',
        ")",
        f"EVENT_NAMES = {event_names}",
        f"HTTP_SERIES = [{http_series}]",
        f"EVENT_SERIES = [{event_series}]",
        "REGISTRY = CollectorRegistry()",
        "http_requests_total = Counter(",
        '    "http_requests_total",',
        '    "HTTP requests total.",',
        '    ("service", "route", "method", "status"),',
        "    registry=REGISTRY,",
        ")",
        "http_request_duration_seconds = Histogram(",
        '    "http_request_duration_seconds",',
        '    "HTTP request duration in seconds.",',
        '    ("service", "route", "method"),',
        "    registry=REGISTRY,",
        ")",
        "events_produced_total = Counter(",
        '    "events_produced_total",',
        '    "Events produced total.",',
        '    ("service", "topic", "event"),',
        "    registry=REGISTRY,",
        ")",
        "event_publish_failures_total = Counter(",
        '    "event_publish_failures_total",',
        '    "Event publish failures total.",',
        '    ("service", "reason"),',
        "    registry=REGISTRY,",
        ")",
    ]
    if has_consumed_events:
        lines.extend(
            [
                "events_consumed_total = Counter(",
                '    "events_consumed_total",',
                '    "Events consumed total.",',
                '    ("service", "topic", "event"),',
                "    registry=REGISTRY,",
                ")",
            ]
        )
    lines.extend(
        [
            "",
            "",
            "def normalize_route(route: str) -> str:",
            "    return route if route in HTTP_ROUTES else UNMATCHED_ROUTE",
            "",
            "",
            "def normalize_method(method: str) -> str:",
            "    normalized = method.upper()",
            "    return normalized if normalized in HTTP_METHODS else UNKNOWN_METHOD",
            "",
            "",
            "def normalize_status(status: int) -> str:",
            "    return str(status) if 100 <= status <= 599 else UNKNOWN_STATUS",
            "",
            "",
            "def record_http_request(",
            "    *,",
            "    route: str,",
            "    method: str,",
            "    status: int,",
            "    duration_seconds: float,",
            ") -> None:",
            "    normalized_route = normalize_route(route)",
            "    normalized_method = normalize_method(method)",
            "    normalized_status = normalize_status(status)",
            "    http_requests_total.labels(",
            "        service=SERVICE_NAME,",
            "        route=normalized_route,",
            "        method=normalized_method,",
            "        status=normalized_status,",
            "    ).inc()",
            "    http_request_duration_seconds.labels(",
            "        service=SERVICE_NAME, route=normalized_route, method=normalized_method",
            "    ).observe(max(0.0, duration_seconds))",
            "",
            "",
            "def record_event_produced(*, topic: str, event: str) -> None:",
            "    events_produced_total.labels(",
            "        service=SERVICE_NAME, topic=topic, event=event",
            "    ).inc()",
            "",
            "",
            "def normalize_publish_failure_reason(reason: str) -> str:",
            '    return reason if reason in PUBLISH_FAILURE_REASONS else "publish_failed"',
            "",
            "",
            "def record_publish_failure(*, reason: str) -> None:",
            "    event_publish_failures_total.labels(",
            "        service=SERVICE_NAME, reason=normalize_publish_failure_reason(reason)",
            "    ).inc()",
            "",
            "",
        ]
    )
    if has_consumed_events:
        lines.extend(
            [
                "def record_event_consumed(*, topic: str, event: str) -> None:",
                "    events_consumed_total.labels(",
                "        service=SERVICE_NAME, topic=topic, event=event",
                "    ).inc()",
                "",
                "",
            ]
        )
    lines.extend(
        [
            "",
            "",
            "def _init_series() -> None:",
            "    for method, route, status in HTTP_SERIES:",
            "        http_requests_total.labels(",
            "            service=SERVICE_NAME, route=route, method=method, status=status",
            "        ).inc(0)",
            "        http_request_duration_seconds.labels(",
            "            service=SERVICE_NAME, route=route, method=method",
            "        )",
            "    for event_name, topic, role in EVENT_SERIES:",
        ]
    )
    if has_consumed_events:
        lines.extend(
            [
                "        counter = (",
                "            events_produced_total if role == 'produced' "
                "else events_consumed_total",
                "        )",
            ]
        )
    else:
        lines[-1] = "    for event_name, topic, _role in EVENT_SERIES:"
        lines.append("        counter = events_produced_total")
    lines.extend(
        [
            "        counter.labels(",
            "            service=SERVICE_NAME, topic=topic, event=event_name",
            "        ).inc(0)",
            "",
            "",
            "_init_series()",
            "",
            "",
            'def start_metrics_server(port: int, host: str = "0.0.0.0") -> None:',
            "    start_http_server(port, addr=host, registry=REGISTRY)",
            "",
            "",
            "def render_metrics() -> bytes:",
            "    return generate_latest(REGISTRY)",
            "",
        ]
    )
    return "\n".join(lines)


def consumer_source(context: dict[str, Any]) -> str:
    package: str = context["package"]
    service_name: str = context["service_name"]
    consumed: list[EventView] = context["consumed_events"]
    if not consumed:
        return "\n".join(
            [
                '"""Kafka consumer entrypoint (this service declares no consumed events)."""',
                "",
                "from __future__ import annotations",
                "",
                "",
                "def main() -> int:",
                "    return 0",
                "",
                "",
                'if __name__ == "__main__":',
                "    raise SystemExit(main())",
                "",
            ]
        )
    data_classes = sorted({event.data_class for event in consumed})
    handler_imports = sorted(
        (event.handler_module, event.handler_class)
        for event in consumed
        if event.handler_module and event.handler_class
    )
    dispatch_lines = [
        "def _dispatch(",
        "    publisher: KafkaPublisherAdapter,",
        "    event_type: str,",
        "    data: dict[str, Any],",
        ") -> None:",
    ]
    for event in consumed:
        dispatch_lines.extend(
            [
                f'    if event_type == "{event.name}":',
                f"        {event.handler_class}(publisher).handle({event.data_class}(**data))",
                "        return",
            ]
        )
    dispatch_lines.append('    raise ValueError("unsupported event type")')

    topics: list[str] = []
    for event in consumed:
        if event.topic not in topics:
            topics.append(event.topic)
    topics_literal = "[" + ", ".join(f'"{topic}"' for topic in topics) + "]"

    lines = [
        '"""Kafka consumer entrypoint with manual commits and bounded retries."""',
        "",
        "from __future__ import annotations",
        "",
        "import time",
        "from typing import Any",
        "",
        "import structlog",
        "",
        f"from {package}.adapters.outbound.kafka import (",
        "    KafkaEventConsumer,",
        "    KafkaPublisherAdapter,",
        "    decode_event,",
        ")",
        f"from {package}.application.contracts import " + ", ".join(data_classes),
    ]
    for module, handler_class in handler_imports:
        lines.append(
            f"from {package}.application.use_cases.{module}.handler import {handler_class}"
        )
    lines.extend(
        [
            f"from {package}.infrastructure.logging import configure_logging",
            (
                f"from {package}.infrastructure.metrics import "
                "record_event_consumed, start_metrics_server"
            ),
            f"from {package}.infrastructure.settings import Settings",
            "",
            "logger = structlog.get_logger(__name__)",
            "MAX_ATTEMPTS = 3",
            f'GROUP_ID = "{package}-consumer"',
            f"CONSUMED_TOPICS = {topics_literal}",
            "",
            "",
            *dispatch_lines,
            "",
            "",
            "def main() -> int:",
            "    settings = Settings()",
            "    configure_logging(",
            f'        service_name="{service_name}-consumer",',
            "        level=settings.log_level,",
            "    )",
            "    start_metrics_server(settings.consumer_metrics_port)",
            "    publisher = KafkaPublisherAdapter(",
            "        bootstrap_servers=settings.kafka_bootstrap_servers,",
            "        security_protocol=settings.kafka_security_protocol,",
            "        sasl_mechanism=settings.kafka_sasl_mechanism,",
            "        sasl_username=settings.kafka_sasl_username,",
            "        sasl_password=settings.kafka_sasl_password,",
            "    )",
            "    consumer = KafkaEventConsumer(",
            "        bootstrap_servers=settings.kafka_bootstrap_servers,",
            "        group_id=GROUP_ID,",
            "        topics=CONSUMED_TOPICS,",
            "        security_protocol=settings.kafka_security_protocol,",
            "        sasl_mechanism=settings.kafka_sasl_mechanism,",
            "        sasl_username=settings.kafka_sasl_username,",
            "        sasl_password=settings.kafka_sasl_password,",
            "    )",
            "    consumer.start()",
            "    try:",
            "        while True:",
            "            message = consumer.poll(1.0)",
            "            if message is None:",
            "                continue",
            "            for attempt in range(1, MAX_ATTEMPTS + 1):",
            "                try:",
            "                    envelope = decode_event(message.value)",
            '                    event_type = str(envelope["event_type"])',
            '                    data = envelope["data"]',
            "                    if not isinstance(data, dict):",
            '                        raise ValueError("invalid event data")',
            "                    _dispatch(publisher, event_type, data)",
            "                    record_event_consumed(",
            "                        topic=message.topic, event=event_type",
            "                    )",
            "                    consumer.commit(message)",
            "                    break",
            "                except KeyboardInterrupt:",
            "                    raise",
            "                except Exception:",
            "                    if attempt == MAX_ATTEMPTS:",
            "                        logger.critical(",
            '                            "consumer_message_failed",',
            "                            topic=message.topic,",
            "                            partition=message.partition,",
            "                            offset=message.offset,",
            "                            attempts=attempt,",
            "                        )",
            "                        return 1",
            "                    logger.warning(",
            '                        "consumer_retry",',
            "                        topic=message.topic,",
            "                        partition=message.partition,",
            "                        offset=message.offset,",
            "                        attempt=attempt,",
            "                    )",
            "                    time.sleep(0.2 * attempt)",
            "    finally:",
            "        consumer.close()",
            "        publisher.close()",
            "",
            "",
            'if __name__ == "__main__":',
            "    raise SystemExit(main())",
            "",
        ]
    )
    return "\n".join(lines)


def openapi_source(context: dict[str, Any]) -> str:
    service_name: str = context["service_name"]
    operations: list[OperationView] = context["operations"]
    paths: dict[str, dict[str, Any]] = {}
    for operation in operations:
        responses: dict[str, Any] = {}
        for response in operation.responses:
            entry: dict[str, Any] = {"description": response.get("description") or ""}
            content_type = response.get("content_type")
            schema = response.get("body_schema")
            if isinstance(content_type, str) and isinstance(schema, dict):
                entry["content"] = {content_type: {"schema": schema}}
            responses[str(response["status_code"])] = entry
        operation_document: dict[str, Any] = {
            "operationId": operation.operation_id or operation.use_case,
            "responses": responses,
        }
        if operation.summary:
            operation_document["summary"] = operation.summary
        if operation.request_schema is not None:
            operation_document["requestBody"] = {
                "required": True,
                "content": {"application/json": {"schema": operation.request_schema}},
            }
        paths.setdefault(operation.path, {})[operation.method.lower()] = operation_document
    document = {
        "openapi": "3.1.0",
        "info": {
            "title": context.get("openapi_title") or f"{service_name} API",
            "version": context.get("openapi_version") or "0.1.0",
        },
        "paths": paths,
    }
    return "\n".join(
        [
            '"""Served OpenAPI contract generated from the normalized spec."""',
            "",
            "from __future__ import annotations",
            "",
            "import json",
            "from typing import Any",
            "",
            "OPENAPI_CONTRACT: dict[str, Any] = " + _json_literal(document),
            "",
        ]
    )


_RUNTIME_TEMPLATE = r'''"""Factory-owned runtime contract tests for generated service surfaces."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from __PACKAGE__.adapters.outbound import kafka as kafka_module
from __PACKAGE__.application.contracts import EventPublishError
from __PACKAGE__.bootstrap.app import OPENAPI_CONTRACT, create_app
from __PACKAGE__.infrastructure import metrics as metrics_module
from __PACKAGE__.infrastructure.settings import Settings

ENV_PREFIX = "__ENV_PREFIX__"
PRIMARY_EVENT_NAME = __PRIMARY_EVENT_NAME__
FIRST_OPERATION_PATH = __FIRST_OPERATION_PATH__
ALTERNATE_OPERATION_METHOD = __ALTERNATE_METHOD__
SMOKE_METHOD = __SMOKE_METHOD__
SMOKE_PATH = __SMOKE_PATH__
SMOKE_EXPECTED_STATUS = __SMOKE_EXPECTED_STATUS__
SMOKE_REQUEST_BODY = __SMOKE_REQUEST_BODY__
WORKSPACE_ROOT = Path(__file__).resolve().parents[2]


class _DeliveryRecord:
    def __init__(self, key: str, callback: Any) -> None:
        self.key = key
        self.callback = callback
        self.delivered = False


class _FakeProducer:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.records: list[_DeliveryRecord] = []
        self.flush_never: set[str] = set()
        self.queued: list[tuple[Any, Any]] = []
        self.flush_calls = 0
        self.poll_error: Exception | None = None
        self.lock = threading.Lock()

    def produce(
        self,
        topic: str,
        key: bytes | None = None,
        value: bytes | None = None,
        on_delivery: Any = None,
        **_: Any,
    ) -> None:
        del topic, value
        text = key.decode("utf-8") if isinstance(key, bytes) else ""
        with self.lock:
            self.records.append(_DeliveryRecord(text, on_delivery))

    def deliver(self, key: str, error: Any = None) -> None:
        with self.lock:
            record = next(
                (
                    candidate
                    for candidate in self.records
                    if candidate.key == key and not candidate.delivered
                ),
                None,
            )
            if record is None:
                raise AssertionError(f"no pending record for key {key}")
            record.delivered = True
            callback = record.callback
        if callback is not None:
            callback(error, None)

    def schedule(self, key: str, error: Any = None) -> None:
        with self.lock:
            record = next(
                (
                    candidate
                    for candidate in self.records
                    if candidate.key == key and not candidate.delivered
                ),
                None,
            )
            if record is None:
                raise AssertionError(f"no pending record for key {key}")
            record.delivered = True
            self.queued.append((record.callback, error))

    def poll(self, timeout: float = 0.0) -> int:
        del timeout
        if self.poll_error is not None:
            raise self.poll_error
        with self.lock:
            queued = self.queued
            self.queued = []
        for callback, error in queued:
            if callback is not None:
                callback(error, None)
        return 0

    def flush(self, timeout: float = -1.0) -> int:
        del timeout
        self.flush_calls += 1
        with self.lock:
            ready = [
                record
                for record in self.records
                if not record.delivered and record.key not in self.flush_never
            ]
            for record in ready:
                record.delivered = True
        for record in ready:
            if record.callback is not None:
                record.callback(None, None)
        with self.lock:
            return sum(1 for record in self.records if not record.delivered)


class _FakeAdminClient:
    def __init__(self, config: dict[str, Any], metadata: Any) -> None:
        self.config = config
        self.metadata = metadata

    def list_topics(self, topic: str | None = None, timeout: float = -1.0) -> Any:
        del topic, timeout
        return self.metadata


class _StubPublisher:
    def close(self) -> None:
        return None

    def ping(self) -> None:
        return None


class _RecordingPublisher:
    def __init__(self, *, block: bool = False, fail_reason: str | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self.block = block
        self.fail_reason = fail_reason
        self.started = threading.Event()
        self.release = threading.Event()

    def close(self) -> None:
        return None

    def ping(self) -> None:
        return None

    def _record(self, method: str, key: str) -> None:
        self.calls.append((method, key))
        self.started.set()
        if self.fail_reason is not None:
            raise EventPublishError("event publish failed", reason=self.fail_reason)
        if self.block and not self.release.wait(2.0):
            raise RuntimeError("test publisher was not released")

__PUBLISH_METHODS__


def _make_adapter(
    monkeypatch: pytest.MonkeyPatch,
    *,
    timeout: float = 1.0,
    metadata: Any = None,
    metrics: list[dict[str, Any]] | None = None,
) -> tuple[Any, _FakeProducer]:
    holder: dict[str, _FakeProducer] = {}

    def producer_factory(config: dict[str, Any], **_: Any) -> _FakeProducer:
        fake = _FakeProducer(config)
        holder["fake"] = fake
        return fake

    monkeypatch.setattr(kafka_module, "Producer", producer_factory)
    if metrics is not None:
        monkeypatch.setattr(
            kafka_module,
            "record_event_produced",
            lambda **kwargs: metrics.append(kwargs),
        )
    else:
        monkeypatch.setattr(kafka_module, "record_event_produced", lambda **_: None)
    if metadata is not None:
        monkeypatch.setattr(
            kafka_module,
            "AdminClient",
            lambda config, **_: _FakeAdminClient(config, metadata),
        )
    adapter = kafka_module.KafkaPublisherAdapter(
        bootstrap_servers="unused", delivery_timeout_seconds=timeout
    )
    return adapter, holder["fake"]


def _start_publish(adapter: Any, key: str) -> tuple[threading.Thread, dict[str, Any]]:
    outcome: dict[str, Any] = {}

    def run() -> None:
        try:
            adapter._publish(PRIMARY_EVENT_NAME, {}, key=key)
        except Exception as exc:
            outcome["error"] = exc
        else:
            outcome["ok"] = True

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, outcome


def _wait_for_record(fake: _FakeProducer, key: str, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with fake.lock:
            if any(record.key == key for record in fake.records):
                return
        time.sleep(0.01)
    raise AssertionError(f"record {key!r} was not produced")


def _wait_until(predicate: Any, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition was not satisfied before deadline")


def test_kafka_publish_waits_for_per_record_ack(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter, fake = _make_adapter(monkeypatch, timeout=2.0)
    try:
        thread, outcome = _start_publish(adapter, "record-a")
        _wait_for_record(fake, "record-a")
        thread.join(0.2)
        assert thread.is_alive(), "publish returned before its own record was acknowledged"
        fake.deliver("record-a")
        thread.join(2.0)
        assert not thread.is_alive()
        assert outcome.get("ok") is True, outcome.get("error")
    finally:
        adapter.close()


def test_kafka_publish_isolated_from_foreign_pending_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter, fake = _make_adapter(monkeypatch, timeout=2.0)
    try:
        fake.flush_never.add("foreign")
        foreign_thread, foreign_outcome = _start_publish(adapter, "foreign")
        _wait_for_record(fake, "foreign")
        foreign_thread.join(0.2)
        assert foreign_thread.is_alive(), "publish outcome depends on other pending records"
        local_thread, local_outcome = _start_publish(adapter, "local")
        _wait_for_record(fake, "local")
        fake.deliver("local")
        local_thread.join(2.0)
        assert local_outcome.get("ok") is True, local_outcome.get("error")
        time.sleep(0.1)
        assert foreign_thread.is_alive(), "another record's acknowledgement released this record"
        fake.deliver("foreign")
        foreign_thread.join(2.0)
        assert foreign_outcome.get("ok") is True, foreign_outcome.get("error")
    finally:
        adapter.close()


def test_kafka_publish_reports_delivery_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter, fake = _make_adapter(monkeypatch, timeout=2.0)
    try:
        fake.flush_never.add("record-fail")
        thread, outcome = _start_publish(adapter, "record-fail")
        _wait_for_record(fake, "record-fail")
        thread.join(0.2)
        assert thread.is_alive(), "publish did not wait for its delivery result"
        fake.deliver("record-fail", error=RuntimeError("broker rejected"))
        thread.join(2.0)
        assert not thread.is_alive()
        assert isinstance(outcome.get("error"), EventPublishError)
    finally:
        adapter.close()


def test_kafka_publish_times_out_with_bounded_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter, fake = _make_adapter(monkeypatch, timeout=0.2)
    try:
        fake.flush_never.add("record-timeout")
        started = time.monotonic()
        thread, outcome = _start_publish(adapter, "record-timeout")
        thread.join(2.0)
        elapsed = time.monotonic() - started
        assert not thread.is_alive()
        assert isinstance(outcome.get("error"), EventPublishError)
        assert elapsed >= 0.1
        assert elapsed < 1.5
    finally:
        adapter.close()


def test_kafka_publish_creates_exactly_one_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter, fake = _make_adapter(monkeypatch, timeout=2.0)
    try:
        thread, outcome = _start_publish(adapter, "single")
        _wait_for_record(fake, "single")
        fake.deliver("single")
        thread.join(2.0)
        assert outcome.get("ok") is True, outcome.get("error")
        with fake.lock:
            records = [record for record in fake.records if record.key == "single"]
        assert len(records) == 1
    finally:
        adapter.close()


def test_kafka_publish_services_callbacks_through_poll_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter, fake = _make_adapter(monkeypatch, timeout=1.0)
    try:
        thread, outcome = _start_publish(adapter, "polled")
        _wait_for_record(fake, "polled")
        fake.schedule("polled")
        thread.join(1.0)
        assert not thread.is_alive()
        assert outcome.get("ok") is True, outcome.get("error")
    finally:
        adapter.close()


def test_kafka_publish_close_flushes_and_stops_poller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter, fake = _make_adapter(monkeypatch, timeout=1.0)
    poller = adapter._poller
    adapter.close()
    assert fake.flush_calls >= 1
    assert not poller.is_alive()


def _metadata_for_topics(
    topics: list[str],
    *,
    missing: str | None = None,
    broken: str | None = None,
    errored: str | None = None,
) -> Any:
    return SimpleNamespace(
        topics={
            topic: SimpleNamespace(
                error=object() if topic == errored else None,
                partitions={
                    0: SimpleNamespace(
                        error=None, leader=-1 if topic == broken else 1
                    )
                },
            )
            for topic in topics
            if topic != missing
        }
    )


def test_ready_rejects_unusable_output_topic(monkeypatch: pytest.MonkeyPatch) -> None:
    topics = list(kafka_module.OUTPUT_TOPICS)
    if not topics:
        return
    for topic in topics:
        missing_adapter, _ = _make_adapter(
            monkeypatch, metadata=_metadata_for_topics(topics, missing=topic)
        )
        try:
            with pytest.raises(RuntimeError):
                missing_adapter.ping()
        finally:
            missing_adapter.close()
        broken_adapter, _ = _make_adapter(
            monkeypatch, metadata=_metadata_for_topics(topics, broken=topic)
        )
        try:
            with pytest.raises(RuntimeError):
                broken_adapter.ping()
        finally:
            broken_adapter.close()
    for topic in topics:
        errored_adapter, _ = _make_adapter(
            monkeypatch, metadata=_metadata_for_topics(topics, errored=topic)
        )
        try:
            with pytest.raises(RuntimeError):
                errored_adapter.ping()
        finally:
            errored_adapter.close()
    ready_adapter, _ = _make_adapter(
        monkeypatch, metadata=_metadata_for_topics(topics)
    )
    try:
        ready_adapter.ping()
    finally:
        ready_adapter.close()


def test_http_metric_labels_are_bounded() -> None:
    allowed_routes = set(metrics_module.HTTP_ROUTES) | {metrics_module.UNMATCHED_ROUTE}
    allowed_methods = set(metrics_module.HTTP_METHODS) | {metrics_module.UNKNOWN_METHOD}
    for index in range(25):
        metrics_module.record_http_request(
            route=f"/unmatched/{index}",
            method=f"METHOD{index}",
            status=404,
            duration_seconds=0.001,
        )
    samples = [
        sample
        for family in list(metrics_module.http_requests_total.collect())
        for sample in family.samples
        if sample.name == "http_requests_total"
    ]
    observed = {
        (sample.labels.get("route"), sample.labels.get("method")) for sample in samples
    }
    assert observed
    assert {key for sample in samples for key in sample.labels} <= {
        "service",
        "route",
        "method",
        "status",
    }
    assert all(route in allowed_routes for route, _ in observed)
    assert all(method in allowed_methods for _, method in observed)
    assert len(observed) <= len(allowed_routes) * len(allowed_methods)
    app = create_app(_test_settings(), publisher=cast(Any, _StubPublisher()))

    async def action(client: httpx.AsyncClient) -> list[httpx.Response]:
        return [
            await client.get("/health/live"),
            await client.get("/health/ready"),
            await client.get("/openapi.json"),
            await client.get("/docs"),
        ]

    responses = _run_asgi(app, action)
    assert [response.status_code for response in responses] == [200, 200, 200, 200]
    for route in ("/health/live", "/health/ready", "/openapi.json", "/docs"):
        sample = metrics_module.REGISTRY.get_sample_value(
            "http_requests_total",
            {
                "service": metrics_module.SERVICE_NAME,
                "route": route,
                "method": "GET",
                "status": "200",
            },
        )
        assert sample is not None and sample >= 1


def _run_asgi(app: Any, action: Any) -> Any:
    async def run() -> Any:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as client:
                return await action(client)

    return asyncio.run(run())


def _test_settings() -> Settings:
    return Settings(
        api_host="127.0.0.1",
        api_port=8000,
        log_level="WARNING",
        kafka_bootstrap_servers="127.0.0.1:9092",
    )


def test_http_internal_errors_are_recorded() -> None:
    app = create_app(_test_settings(), publisher=cast(Any, _StubPublisher()))

    @app.get("/_factory_boom")
    def boom() -> None:
        raise RuntimeError("boom")

    async def action(client: httpx.AsyncClient) -> int:
        response = await client.get("/_factory_boom")
        return response.status_code

    assert _run_asgi(app, action) == 500
    sample = metrics_module.REGISTRY.get_sample_value(
        "http_requests_total",
        {
            "service": metrics_module.SERVICE_NAME,
            "route": metrics_module.UNMATCHED_ROUTE,
            "method": "GET",
            "status": "500",
        },
    )
    assert sample is not None and sample >= 1


def test_http_response_waits_for_publish_and_publishes_once() -> None:
    publisher = _RecordingPublisher(block=True)
    app = create_app(_test_settings(), publisher=cast(Any, publisher))

    async def action(client: httpx.AsyncClient) -> httpx.Response:
        kwargs: dict[str, Any] = {}
        if SMOKE_REQUEST_BODY is not None:
            kwargs["json"] = SMOKE_REQUEST_BODY
        task = asyncio.create_task(
            client.request(SMOKE_METHOD, SMOKE_PATH, **kwargs)
        )
        started = await asyncio.to_thread(publisher.started.wait, 2.0)
        assert started
        await asyncio.sleep(0.1)
        assert not task.done(), "HTTP response returned before publish completed"
        publisher.release.set()
        return await task

    response = _run_asgi(app, action)
    assert response.status_code == SMOKE_EXPECTED_STATUS
    assert len(publisher.calls) == 1
    assert len(set(publisher.calls)) == 1
    sample = metrics_module.REGISTRY.get_sample_value(
        "http_requests_total",
        {
            "service": metrics_module.SERVICE_NAME,
            "route": SMOKE_PATH,
            "method": SMOKE_METHOD,
            "status": str(SMOKE_EXPECTED_STATUS),
        },
    )
    assert sample is not None and sample >= 1


def test_http_exception_headers_are_preserved() -> None:
    app = create_app(_test_settings(), publisher=cast(Any, _StubPublisher()))

    async def action(client: httpx.AsyncClient) -> httpx.Response:
        return await client.request(ALTERNATE_OPERATION_METHOD, FIRST_OPERATION_PATH)

    response = _run_asgi(app, action)
    assert response.status_code == 405
    assert "allow" in {name.lower() for name in response.headers}


def test_served_openapi_matches_generated_contract() -> None:
    app = create_app(_test_settings(), publisher=cast(Any, _StubPublisher()))

    async def action(client: httpx.AsyncClient) -> httpx.Response:
        return await client.get("/openapi.json")

    response = _run_asgi(app, action)
    assert response.status_code == 200
    assert response.json() == OPENAPI_CONTRACT


def test_kafka_poller_failure_fails_pending_readiness_and_new_publishes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter, fake = _make_adapter(monkeypatch, timeout=5.0)
    try:
        thread, outcome = _start_publish(adapter, "pending-failure")
        _wait_for_record(fake, "pending-failure")
        fake.poll_error = RuntimeError("injected poll failure")
        _wait_until(lambda: not adapter.is_healthy())
        started = time.monotonic()
        with pytest.raises(RuntimeError):
            adapter.ping()
        thread.join(1.0)
        assert not thread.is_alive()
        assert isinstance(outcome.get("error"), EventPublishError)
        assert outcome["error"].reason == "publisher_failed"
        assert time.monotonic() - started < 2.0
        with pytest.raises(EventPublishError) as raised:
            adapter._publish(PRIMARY_EVENT_NAME, {}, key="after-failure")
        assert raised.value.reason == "publisher_failed"
        assert not any(record.key == "after-failure" for record in fake.records)
    finally:
        adapter.close()


def test_ready_uses_one_bounded_metadata_call_without_topic_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str | None, float]] = []

    class SlowMissingAdmin:
        def __init__(self, config: dict[str, Any], **_: Any) -> None:
            del config

        def list_topics(self, topic: str | None = None, timeout: float = -1.0) -> Any:
            calls.append((topic, timeout))
            return SimpleNamespace(topics={})

    monkeypatch.setattr(
        kafka_module, "Producer", lambda config, **_: _FakeProducer(config)
    )
    monkeypatch.setattr(kafka_module, "record_event_produced", lambda **_: None)
    monkeypatch.setattr(kafka_module, "AdminClient", SlowMissingAdmin)
    adapter = kafka_module.KafkaPublisherAdapter(
        bootstrap_servers="unused", delivery_timeout_seconds=0.5
    )
    try:
        with pytest.raises(RuntimeError):
            adapter.ping(timeout=0.2)
        assert len(calls) == 1
        assert calls[0][0] is None
        assert 0.0 < calls[0][1] <= 0.2
    finally:
        adapter.close()


def test_kafka_publish_counts_late_acknowledgement_in_callback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    metrics: list[dict[str, Any]] = []
    adapter, fake = _make_adapter(monkeypatch, timeout=0.1, metrics=metrics)
    try:
        thread, outcome = _start_publish(adapter, "late-ack")
        thread.join(1.0)
        assert isinstance(outcome.get("error"), EventPublishError)
        assert outcome["error"].reason == "delivery_timeout"
        assert metrics == []
        fake.deliver("late-ack")
        assert len(metrics) == 1
        assert metrics[0]["event"] == PRIMARY_EVENT_NAME
    finally:
        adapter.close()


def test_http_liveness_metrics_and_overload_are_bounded_under_publish_load() -> None:
    publisher = _RecordingPublisher(block=True)
    settings = Settings(
        api_host="127.0.0.1",
        api_port=8000,
        log_level="WARNING",
        kafka_bootstrap_servers="127.0.0.1:9092",
        publish_max_concurrency=1,
        publish_admission_timeout_seconds=0.05,
        readiness_timeout_seconds=0.2,
    )
    app = create_app(settings, publisher=cast(Any, publisher))

    async def action(
        client: httpx.AsyncClient,
    ) -> tuple[httpx.Response, httpx.Response, httpx.Response]:
        kwargs: dict[str, Any] = {}
        if SMOKE_REQUEST_BODY is not None:
            kwargs["json"] = SMOKE_REQUEST_BODY
        first = asyncio.create_task(
            client.request(SMOKE_METHOD, SMOKE_PATH, **kwargs)
        )
        assert await asyncio.to_thread(publisher.started.wait, 2.0)
        started = time.monotonic()
        overloaded = await client.request(SMOKE_METHOD, SMOKE_PATH, **kwargs)
        assert time.monotonic() - started < 1.0
        live_started = time.monotonic()
        live = await asyncio.wait_for(client.get("/health/live"), timeout=0.5)
        metrics_response = await asyncio.wait_for(client.get("/metrics"), timeout=0.5)
        assert time.monotonic() - live_started < 1.0
        publisher.release.set()
        accepted = await asyncio.wait_for(first, timeout=2.0)
        assert accepted.status_code == SMOKE_EXPECTED_STATUS
        return live, metrics_response, overloaded

    live, metrics_response, overloaded = _run_asgi(app, action)
    assert live.status_code == 200
    assert metrics_response.status_code == 200
    assert overloaded.status_code == 503
    assert overloaded.headers.get("content-type", "").startswith("application/problem+json")


def test_http_request_size_enforced_before_parsing_including_chunked_and_bad_length() -> None:
    publisher = _RecordingPublisher(block=False)
    settings = Settings(
        api_host="127.0.0.1",
        api_port=8000,
        log_level="WARNING",
        kafka_bootstrap_servers="127.0.0.1:9092",
        max_request_body_bytes=256,
    )
    app = create_app(settings, publisher=cast(Any, publisher))

    async def action(client: httpx.AsyncClient) -> None:
        payload = dict(SMOKE_REQUEST_BODY or {})
        if payload:
            first_key = next(iter(payload))
            payload[first_key] = "a" * 1000
        else:
            payload = {"value": "a" * 1000}
        oversized_body = json.dumps(payload).encode("utf-8")
        oversized = await client.request(
            SMOKE_METHOD,
            SMOKE_PATH,
            content=oversized_body,
            headers={"content-type": "application/json"},
        )
        assert oversized.status_code == 413
        assert oversized.headers.get("content-type", "").startswith("application/problem+json")
        assert oversized.headers.get("connection") == "close"
        assert oversized.json().get("code") == "request_too_large"

        async def chunks():
            yield oversized_body[:12]
            yield oversized_body[12:]

        chunked = await client.request(
            SMOKE_METHOD,
            SMOKE_PATH,
            content=chunks(),
            headers={"content-type": "application/json"},
        )
        assert chunked.status_code == 413

        valid_body = json.dumps(SMOKE_REQUEST_BODY).encode("utf-8")
        invalid_length_oversized = await client.request(
            SMOKE_METHOD,
            SMOKE_PATH,
            content=oversized_body,
            headers={"content-type": "application/json", "content-length": "not-a-number"},
        )
        assert invalid_length_oversized.status_code == 413
        invalid_length_valid = await client.request(
            SMOKE_METHOD,
            SMOKE_PATH,
            content=valid_body,
            headers={"content-type": "application/json", "content-length": "not-a-number"},
        )
        assert invalid_length_valid.status_code == SMOKE_EXPECTED_STATUS

        boundary = valid_body + b" " * (256 - len(valid_body))
        accepted = await client.request(
            SMOKE_METHOD,
            SMOKE_PATH,
            content=boundary,
            headers={"content-type": "application/json"},
        )
        assert accepted.status_code == SMOKE_EXPECTED_STATUS
        over_boundary = valid_body + b" " * (257 - len(valid_body))
        rejected_boundary = await client.request(
            SMOKE_METHOD,
            SMOKE_PATH,
            content=over_boundary,
            headers={"content-type": "application/json"},
        )
        assert rejected_boundary.status_code == 413

    _run_asgi(app, action)
    default_app = create_app(_test_settings(), publisher=cast(Any, _RecordingPublisher()))

    async def escaped_action(client: httpx.AsyncClient) -> None:
        escaped_payload = dict(SMOKE_REQUEST_BODY or {})
        if escaped_payload:
            first_key = next(iter(escaped_payload))
            escaped_payload[first_key] = "\U0001f600" * 256
        else:
            escaped_payload = {"value": "\U0001f600" * 256}
        escaped_body = json.dumps(escaped_payload).encode("utf-8")
        response = await client.request(
            SMOKE_METHOD,
            SMOKE_PATH,
            content=escaped_body,
            headers={"content-type": "application/json"},
        )
        assert response.status_code == SMOKE_EXPECTED_STATUS

    _run_asgi(default_app, escaped_action)


def test_http_publish_failure_reason_metric_and_trace_id(
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = create_app(
        _test_settings(),
        publisher=cast(Any, _RecordingPublisher(fail_reason="delivery_timeout")),
    )

    async def action(client: httpx.AsyncClient) -> httpx.Response:
        kwargs: dict[str, Any] = {}
        if SMOKE_REQUEST_BODY is not None:
            kwargs["json"] = SMOKE_REQUEST_BODY
        return await client.request(SMOKE_METHOD, SMOKE_PATH, **kwargs)

    response = _run_asgi(app, action)
    assert response.status_code == 503
    body = response.json()
    assert len(body.get("trace_id", "")) == 32
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert "event_publish_failed" in output
    assert "delivery_timeout" in output
    assert body["trace_id"] in output
    sample = metrics_module.REGISTRY.get_sample_value(
        "event_publish_failures_total",
        {"service": metrics_module.SERVICE_NAME, "reason": "delivery_timeout"},
    )
    assert sample is not None and sample >= 1


def test_logging_redacts_broker_endpoints(capsys: pytest.CaptureFixture[str]) -> None:
    import logging

    from __PACKAGE__.infrastructure.logging import configure_logging, redact_endpoints

    text = (
        "bootstrap.servers=broker.service.example:19092 "
        "connect failed to peer.service.example:9092"
    )
    redacted = redact_endpoints(text)
    assert "broker.service.example:19092" not in redacted
    assert "peer.service.example:9092" not in redacted
    assert "<redacted-endpoint>" in redacted
    root = logging.getLogger()
    saved_handlers = list(root.handlers)
    for handler in saved_handlers:
        root.removeHandler(handler)
    try:
        configure_logging(service_name="redaction-test", level="INFO")
        logging.getLogger("confluent_kafka").error(
            "connect second-broker.service.example:19092 failed"
        )
        output = capsys.readouterr().out
        assert "second-broker.service.example:19092" not in output
        assert "<redacted-endpoint>" in output
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
        for handler in saved_handlers:
            root.addHandler(handler)


def test_readiness_timeout_is_bounded_and_liveness_stays_responsive() -> None:
    class BlockingPingPublisher(_RecordingPublisher):
        def __init__(self) -> None:
            super().__init__()
            self.ping_started = threading.Event()
            self.ping_release = threading.Event()

        def ping(self) -> None:
            self.ping_started.set()
            self.ping_release.wait(2.0)

    publisher = BlockingPingPublisher()
    settings = Settings(
        api_host="127.0.0.1",
        api_port=8000,
        log_level="WARNING",
        kafka_bootstrap_servers="127.0.0.1:9092",
        readiness_timeout_seconds=0.05,
    )
    app = create_app(settings, publisher=cast(Any, publisher))

    async def action(client: httpx.AsyncClient) -> tuple[httpx.Response, httpx.Response]:
        ready_task = asyncio.create_task(client.get("/health/ready"))
        assert await asyncio.to_thread(publisher.ping_started.wait, 1.0)
        started = time.monotonic()
        ready = await asyncio.wait_for(ready_task, timeout=1.0)
        live = await asyncio.wait_for(client.get("/health/live"), timeout=0.5)
        assert time.monotonic() - started < 1.0
        publisher.ping_release.set()
        return ready, live

    try:
        ready, live = _run_asgi(app, action)
        assert ready.status_code == 503
        assert live.status_code == 200
    finally:
        publisher.ping_release.set()


def test_publish_gate_cancellation_holds_permit_until_worker_finishes() -> None:
    publisher = _RecordingPublisher(block=True)
    settings = Settings(
        api_host="127.0.0.1",
        api_port=8000,
        log_level="WARNING",
        kafka_bootstrap_servers="127.0.0.1:9092",
        publish_max_concurrency=1,
        publish_admission_timeout_seconds=0.05,
    )
    app = create_app(settings, publisher=cast(Any, publisher))

    async def action(client: httpx.AsyncClient) -> httpx.Response:
        kwargs: dict[str, Any] = {}
        if SMOKE_REQUEST_BODY is not None:
            kwargs["json"] = SMOKE_REQUEST_BODY
        first = asyncio.create_task(client.request(SMOKE_METHOD, SMOKE_PATH, **kwargs))
        assert await asyncio.to_thread(publisher.started.wait, 2.0)
        first.cancel()
        try:
            await first
        except asyncio.CancelledError:
            pass
        overloaded = await client.request(SMOKE_METHOD, SMOKE_PATH, **kwargs)
        assert overloaded.status_code == 503
        publisher.release.set()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            response = await client.request(SMOKE_METHOD, SMOKE_PATH, **kwargs)
            if response.status_code == SMOKE_EXPECTED_STATUS:
                return response
            assert response.status_code == 503
            await asyncio.sleep(0.01)
        raise AssertionError("publish permit was not released after worker finished")

    response = _run_asgi(app, action)
    assert response.status_code == SMOKE_EXPECTED_STATUS


def test_env_example_loads_without_blank_validation_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for key in list(os.environ):
        if key == "KAFKA_BOOTSTRAP_SERVERS" or key.startswith(ENV_PREFIX):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        (WORKSPACE_ROOT / ".env.example").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    settings = Settings()
    assert settings.api_port == 8000
    assert settings.kafka_bootstrap_servers
    monkeypatch.setenv(f"{ENV_PREFIX}API_PORT", "")
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "")
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.chdir(empty)
    blank = Settings()
    assert blank.api_port == 8000
    assert blank.kafka_bootstrap_servers == "127.0.0.1:9092"
'''


def runtime_tests_source(context: dict[str, Any]) -> str:
    operations: list[OperationView] = context["operations"]
    produced_events: list[EventView] = context["produced_events"]
    publish_events = produced_events or list(context["events"])
    first_operation = operations[0] if operations else None
    publish_methods = "\n".join(
        f"    def {event.publish_method}(self, data: Any, *, key: str) -> None:\n"
        f"        del data\n"
        f'        self._record("{event.publish_method}", key)'
        for event in context["events"]
    )

    def resolve_template(value: Any) -> Any:
        if isinstance(value, str):
            resolved = value.replace("${run_marker}", "factory-runtime-marker")
            while "${" in resolved and "}" in resolved:
                start = resolved.index("${")
                end = resolved.index("}", start) + 1
                resolved = resolved[:start] + "factory-runtime-value" + resolved[end:]
            return resolved
        if isinstance(value, dict):
            return {key: resolve_template(item) for key, item in value.items()}
        if isinstance(value, list):
            return [resolve_template(item) for item in value]
        return value

    smoke_body = resolve_template(context["smoke_request_body"])
    return (
        _RUNTIME_TEMPLATE.replace("__PACKAGE__", context["package"])
        .replace("__ENV_PREFIX__", f"{context['service_env_prefix']}_")
        .replace(
            "__PRIMARY_EVENT_NAME__",
            json.dumps(publish_events[0].name if publish_events else ""),
        )
        .replace(
            "__FIRST_OPERATION_PATH__",
            json.dumps(first_operation.path if first_operation is not None else "/"),
        )
        .replace("__ALTERNATE_METHOD__", json.dumps("PUT"))
        .replace("__SMOKE_METHOD__", json.dumps(context["smoke_method"]))
        .replace("__SMOKE_PATH__", json.dumps(context["smoke_path"]))
        .replace("__SMOKE_EXPECTED_STATUS__", str(int(context["smoke_expect_status"])))
        .replace(
            "__SMOKE_REQUEST_BODY__",
            repr(smoke_body) if smoke_body is not None else "None",
        )
        .replace("__PUBLISH_METHODS__", publish_methods)
    )


def integration_tests_source(context: dict[str, Any], spec: NormalizedSpec) -> str:
    from service_factory.render.spec_surfaces import success_response

    package: str = context["package"]
    callbacks: list[EventView] = list(context["consumed_events"])
    events: list[EventView] = list(context["events"])
    produced: list[EventView] = list(context["produced_events"])
    smoke_method: str = context["smoke_method"]
    smoke_path: str = context["smoke_path"]
    smoke_operation = next(
        (
            operation
            for operation in spec.api
            if operation.method.upper() == smoke_method.upper() and operation.path == smoke_path
        ),
        spec.api[0] if spec.api else None,
    )
    success_status = int(context["smoke_expect_status"])
    response_schema: dict[str, Any] | None = None
    if smoke_operation is not None:
        declared_success = next(
            (
                response
                for response in smoke_operation.responses
                if response.status_code == success_status
            ),
            None,
        )
        if declared_success is not None and isinstance(declared_success.body_schema, dict):
            response_schema = declared_success.body_schema
        else:
            _, fallback_schema = success_response(smoke_operation)
            if isinstance(fallback_schema, dict):
                response_schema = fallback_schema
    error_schema: dict[str, Any] | None = None
    if smoke_operation is not None:
        declared_error = next(
            (response for response in smoke_operation.responses if response.status_code == 422),
            None,
        )
        if declared_error is not None and isinstance(declared_error.body_schema, dict):
            error_schema = declared_error.body_schema
    publish_failure_declared = False
    publish_failure_schema: dict[str, Any] | None = None
    if smoke_method.upper() == "POST" and smoke_operation is not None:
        declared_failure = next(
            (response for response in smoke_operation.responses if response.status_code == 503),
            None,
        )
        if declared_failure is not None:
            publish_failure_declared = True
            if isinstance(declared_failure.body_schema, dict):
                publish_failure_schema = declared_failure.body_schema

    events_by_name = {event.name: event for event in events}
    event_contracts = {
        event.envelope_event_type: {
            "name": event.name,
            "event_type": event.envelope_event_type,
            "topic": event.topic,
            "key": event.key,
            "schema": event.payload_schema,
        }
        for event in events
    }
    event_type_by_name = {event.name: event.envelope_event_type for event in events}
    dod_kafka_checks = [
        check
        for check in spec.dod
        if check.type == "kafka_event" and check.after == context["smoke_id"]
    ]
    checked_events = [events_by_name[check.event] for check in dod_kafka_checks]
    produced_event = next(
        (event for event in checked_events if event.role == "produced"),
        produced[0] if produced else None,
    )
    request_event = next(
        (event for event in checked_events if event.role == "consumed"),
        callbacks[0] if callbacks else None,
    )
    http_event = request_event or produced_event
    http_event_type = http_event.envelope_event_type if http_event else None
    consumer_request_event_type = request_event.envelope_event_type if request_event else None
    consumer_result_event_type = (
        produced_event.envelope_event_type if request_event and produced_event else None
    )

    contracts_imports: set[str] = set()
    if request_event and produced_event is not None:
        contracts_imports.add(request_event.data_class)
    if publish_failure_declared:
        contracts_imports.add("EventPublishError")

    lines = [
        '"""Integration tests generated from the HTTP and event contracts.',
        "",
        "Kafka correlation checks consume all matching records from controlled offsets",
        "through a bounded observation window and assert exactly one. A finite window",
        "cannot prove no future duplicate will ever be produced.",
        '"""',
        "",
        "from __future__ import annotations",
        "",
        "import asyncio",
        "import json",
        "import re",
        "import time",
        "from datetime import datetime",
        "from pathlib import Path",
        "from types import SimpleNamespace",
        "from typing import Any",
        "from uuid import uuid4",
        "",
        "import httpx",
        "from confluent_kafka import Consumer, KafkaError, TopicPartition",
        "from confluent_kafka.admin import AdminClient",
        "from jsonschema import Draft202012Validator, FormatChecker",
        "",
    ]
    if request_event and produced_event is not None:
        lines.extend(
            [
                f"from {package}.adapters.outbound.kafka import KafkaPublisherAdapter",
            ]
        )
    if contracts_imports:
        lines.append(
            f"from {package}.application.contracts import " + ", ".join(sorted(contracts_imports))
        )
    if request_event and produced_event is not None:
        lines.append(
            f"from {package}.application.use_cases.{request_event.handler_module}.handler "
            f"import {request_event.handler_class}"
        )
    dod_fixture_lines = [
        'DOD_FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "dod_checks.json"',
        "_DOD_CHECKS: list[dict[str, Any]] = json.loads("
        'DOD_FIXTURE_PATH.read_text(encoding="utf-8"))["checks"]',
    ]
    if context["smoke_id"] is not None:
        smoke_constant_lines = [
            f"SMOKE_ID = {json.dumps(context['smoke_id'])}",
            "_SMOKE_MATCHES = [",
            "    check",
            "    for check in _DOD_CHECKS",
            '    if check.get("id") == SMOKE_ID and check.get("type") == "http_smoke"',
            "]",
            'assert len(_SMOKE_MATCHES) == 1, "smoke DoD check missing"',
            "_SMOKE_CHECK = _SMOKE_MATCHES[0]",
            'SMOKE_METHOD = str(_SMOKE_CHECK["method"])',
            'SMOKE_PATH = str(_SMOKE_CHECK["path"])',
            'SMOKE_EXPECT_STATUS = int(_SMOKE_CHECK["expect_status"])',
            'SMOKE_MARKER = f"sf-integration-marker-{uuid4().hex}"',
            'SMOKE_REQUEST_TEMPLATE: Any = _SMOKE_CHECK.get("request_body")',
            'SMOKE_CAPTURES: dict[str, str] = dict(_SMOKE_CHECK.get("capture", {}))',
            "SMOKE_EXPECT_JSON_FIELDS: dict[str, Any] = dict(",
            '    _SMOKE_CHECK.get("expect_json_fields", {})',
            ")",
        ]
    else:
        smoke_constant_lines = [
            f"SMOKE_METHOD = {json.dumps(smoke_method)}",
            f"SMOKE_PATH = {json.dumps(smoke_path)}",
            f"SMOKE_ID = {json.dumps(context['smoke_id'])}",
            f"SMOKE_EXPECT_STATUS = {success_status}",
            'SMOKE_MARKER = f"sf-integration-marker-{uuid4().hex}"',
            "SMOKE_REQUEST_TEMPLATE: Any = "
            + (
                _json_literal(context["smoke_request_body"])
                if context["smoke_request_body"] is not None
                else "None"
            ),
            "SMOKE_CAPTURES: dict[str, str] = " + _json_literal(context["smoke_captures"]),
            "SMOKE_EXPECT_JSON_FIELDS: dict[str, Any] = "
            + _json_literal(context["smoke_expect_json_fields"]),
        ]
    lines.extend(
        [
            f"from {package}.bootstrap.app import create_app",
            f"from {package}.infrastructure.settings import Settings",
            "",
            *dod_fixture_lines,
            "",
            *smoke_constant_lines,
            "RESPONSE_SCHEMA: dict[str, Any] = "
            + (_json_literal(response_schema) if response_schema is not None else "{}"),
            'RESPONSE_CONTENT_TYPE = "application/json"',
            "ERROR_EXPECT_STATUS = 422",
            "ERROR_RESPONSE_SCHEMA: dict[str, Any] | None = "
            + (_json_literal(error_schema) if error_schema is not None else "None"),
            'ERROR_CONTENT_TYPE = "application/problem+json"',
            "OBSERVATION_WINDOW_SECONDS = 1.5",
        ]
    )
    if publish_failure_declared:
        lines.extend(
            [
                "PUBLISH_FAILURE_EXPECT_STATUS = 503",
                "PUBLISH_FAILURE_RESPONSE_SCHEMA: dict[str, Any] | None = "
                + (
                    _json_literal(publish_failure_schema)
                    if publish_failure_schema is not None
                    else "None"
                ),
                'PUBLISH_FAILURE_CONTENT_TYPE = "application/problem+json"',
            ]
        )
    lines.extend(
        [
            "EVENT_CONTRACTS: dict[str, dict[str, Any]] = " + _json_literal(event_contracts),
            "EVENT_TYPE_BY_NAME: dict[str, str] = " + _json_literal(event_type_by_name),
            "HTTP_EVENT_TYPE: str | None = "
            + (json.dumps(http_event_type) if http_event_type is not None else "None"),
            "CONSUMER_REQUEST_EVENT_TYPE: str | None = "
            + (
                json.dumps(consumer_request_event_type)
                if consumer_request_event_type is not None
                else "None"
            ),
            "CONSUMER_RESULT_EVENT_TYPE: str | None = "
            + (
                json.dumps(consumer_result_event_type)
                if consumer_result_event_type is not None
                else "None"
            ),
            "DOD_KAFKA_CHECKS: list[dict[str, Any]] = [",
            "    check",
            "    for check in _DOD_CHECKS",
            '    if check.get("type") == "kafka_event" and check.get("after") == SMOKE_ID',
            "]",
            "",
            "",
            "class KafkaEventConsumer:",
            "    def __init__(",
            "        self,",
            "        *,",
            "        bootstrap_servers: str,",
            "        group_id: str,",
            "        topics: list[str],",
            "        poll_timeout_seconds: float = 1.0,",
            "    ) -> None:",
            "        config: dict[str, Any] = {",
            '            "bootstrap.servers": bootstrap_servers,',
            '            "group.id": group_id,',
            '            "enable.auto.commit": False,',
            '            "enable.auto.offset.store": False,',
            '            "auto.offset.reset": "earliest",',
            '            "enable.partition.eof": False,',
            "        }",
            "        self._consumer = Consumer(config)",
            "        self._topics = list(topics)",
            "        self._poll_timeout_seconds = poll_timeout_seconds",
            "",
            "    def start(",
            "        self, start_offsets: dict[str, dict[int, int] | None] | None = None",
            "    ) -> None:",
            "        if start_offsets is None or not all(",
            "            start_offsets.get(topic) for topic in self._topics",
            "        ):",
            "            self._consumer.subscribe(self._topics)",
            "            return",
            "        self._consumer.assign([",
            "            TopicPartition(topic, partition, offset)",
            "            for topic in self._topics",
            "            for partition, offset in (start_offsets[topic] or {}).items()",
            "        ])",
            "",
            "    def poll(self, timeout: float | None = None) -> Any:",
            "        poll_timeout = (",
            "            self._poll_timeout_seconds if timeout is None else timeout",
            "        )",
            "        message = self._consumer.poll(poll_timeout)",
            "        if message is None:",
            "            return None",
            "        error = message.error()",
            "        if error is not None:",
            "            if error.code() == KafkaError.UNKNOWN_TOPIC_OR_PART:",
            "                return None",
            '            raise RuntimeError("event consume failed")',
            "        raw_key = message.key()",
            "        raw_value = message.value()",
            "        topic = message.topic()",
            "        partition = message.partition()",
            "        offset = message.offset()",
            "        if topic is None or partition is None or offset is None:",
            '            raise RuntimeError("event consume failed")',
            "        key_text = (",
            '            raw_key.decode("utf-8", errors="replace")',
            "            if raw_key is not None",
            "            else None",
            "        )",
            "        return SimpleNamespace(",
            "            topic=topic,",
            "            partition=partition,",
            "            offset=offset,",
            "            key=key_text,",
            '            value=raw_value if raw_value is not None else b"",',
            "        )",
            "",
            "    def close(self) -> None:",
            "        self._consumer.close()",
            "",
            "",
            '_TEMPLATE_REFERENCE = re.compile(r"\\$\\{([^}]+)\\}")',
            "_FORMAT_CHECKER = FormatChecker()",
            "",
            "",
            "_RFC3339_DATE_TIME = re.compile(",
            '    r"(\\d{4})-(\\d{2})-(\\d{2})[Tt](\\d{2}):(\\d{2}):(\\d{2})"',
            '    r"(?:\\.(\\d+))?(?:[Zz]|([+-])(\\d{2}):(\\d{2}))"',
            ")",
            "",
            "",
            "def _check_date_time(value: object) -> bool:",
            "    if not isinstance(value, str):",
            "        return False",
            "    match = _RFC3339_DATE_TIME.fullmatch(value)",
            "    if match is None:",
            "        return False",
            '    month = int(match.group(2) or "0")',
            '    day = int(match.group(3) or "0")',
            '    hour = int(match.group(4) or "0")',
            '    minute = int(match.group(5) or "0")',
            '    second = int(match.group(6) or "0")',
            "    if not (1 <= month <= 12 and 1 <= day <= 31):",
            "        return False",
            "    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):",
            "        return False",
            "    offset_hour = match.group(9)",
            "    if offset_hour is not None:",
            "        offset_minute = match.group(10)",
            "        if offset_minute is None:",
            "            return False",
            "        if not (0 <= int(offset_hour) <= 23 and 0 <= int(offset_minute) <= 59):",
            "            return False",
            "    normalized = value.upper()",
            '    if normalized.endswith("Z"):',
            '        normalized = normalized[:-1] + "+00:00"',
            "    try:",
            "        parsed = datetime.fromisoformat(normalized)",
            "    except ValueError:",
            "        return False",
            "    return parsed.tzinfo is not None and parsed.utcoffset() is not None",
            "",
            "",
            '_FORMAT_CHECKER.checks("date-time")(_check_date_time)',
            "",
            "",
            "def _validate_schema(value: Any, schema: dict[str, Any], label: str) -> None:",
            "    validator = Draft202012Validator(schema, format_checker=_FORMAT_CHECKER)",
            "    errors = sorted(",
            "        validator.iter_errors(value),",
            "        key=lambda error: tuple(str(part) for part in error.absolute_path),",
            "    )",
            "    if errors:",
            "        details = '; '.join(",
            "            f\"{'/'.join(str(part) for part in error.absolute_path) or '$'}: \"",
            '            f"{error.message}"',
            "            for error in errors",
            "        )",
            '        raise AssertionError(f"{label} contract violation: {details}")',
            "",
            "",
            "def _json_path(data: Any, path: str) -> Any:",
            "    current = data",
            '    raw = path[2:] if path.startswith("$.") else path',
            '    for part in raw.split("."):',
            "        if not isinstance(current, dict) or part not in current:",
            '            raise AssertionError(f"missing JSON path: {path}")',
            "        current = current[part]",
            "    return current",
            "",
            "",
            "def _capture_response(",
            "    data: dict[str, Any], captures: dict[str, str]",
            ") -> dict[str, Any]:",
            "    return {name: _json_path(data, path) for name, path in captures.items()}",
            "",
            "",
            "def _resolve_template(value: Any, captures: dict[str, Any]) -> Any:",
            "    if isinstance(value, str):",
            "        def replace(match: re.Match[str]) -> str:",
            "            name = match[1]",
            '            if name == "run_marker":',
            "                return SMOKE_MARKER",
            "            assert captures.get(name) is not None, (",
            '                f"unresolved template reference: {name}"',
            "            )",
            "            return str(captures[name])",
            "        return _TEMPLATE_REFERENCE.sub(replace, value)",
            "    if isinstance(value, dict):",
            "        return {",
            "            key: _resolve_template(item, captures)",
            "            for key, item in value.items()",
            "        }",
            "    if isinstance(value, list):",
            "        return [_resolve_template(item, captures) for item in value]",
            "    return value",
            "",
            "",
            "SMOKE_REQUEST_BODY = _resolve_template(SMOKE_REQUEST_TEMPLATE, {})",
            "",
            "",
            "def _uses_run_marker(value: Any) -> bool:",
            "    if isinstance(value, str):",
            '        return "${run_marker}" in value',
            "    if isinstance(value, dict):",
            "        return any(_uses_run_marker(item) for item in value.values())",
            "    if isinstance(value, list):",
            "        return any(_uses_run_marker(item) for item in value)",
            "    return False",
            "",
            "",
            "def _media_type(content_type: str | None) -> str:",
            '    return (content_type or "").partition(";")[0].strip().lower()',
            "",
            "",
            "def _assert_http_response_contract(",
            "    status_code: int, content_type: str | None, data: Any",
            ") -> None:",
            "    assert status_code == SMOKE_EXPECT_STATUS, (",
            '        f"http contract: expected status {SMOKE_EXPECT_STATUS}, got {status_code}"',
            "    )",
            "    assert _media_type(content_type) == RESPONSE_CONTENT_TYPE, (",
            '        f"http contract: expected content type {RESPONSE_CONTENT_TYPE}, "',
            '        f"got {content_type!r}"',
            "    )",
            "    assert isinstance(data, dict), (",
            '        f"http contract: expected JSON object, got {type(data).__name__}"',
            "    )",
            '    _validate_schema(data, RESPONSE_SCHEMA, "http response")',
            "    for field_name, expected in SMOKE_EXPECT_JSON_FIELDS.items():",
            '        assert field_name in data, f"http contract: missing field {field_name!r}"',
            "        assert data[field_name] == expected, (",
            '            f"http contract: field {field_name!r} expected {expected!r}, "',
            '            f"got {data[field_name]!r}"',
            "        )",
            "",
            "",
            "def _assert_problem_response_contract(",
            "    status_code: int,",
            "    content_type: str | None,",
            "    data: Any,",
            "    *,",
            "    expected_status: int,",
            "    expected_content_type: str,",
            "    schema: dict[str, Any] | None,",
            "    label: str,",
            ") -> None:",
            "    assert status_code == expected_status, (",
            '        f"{label}: expected status {expected_status}, got {status_code}"',
            "    )",
            "    assert _media_type(content_type) == expected_content_type, (",
            '        f"{label}: expected content type {expected_content_type}, "',
            '        f"got {content_type!r}"',
            "    )",
            "    assert isinstance(data, dict), (",
            '        f"{label}: expected JSON object, got {type(data).__name__}"',
            "    )",
            "    if schema is None:",
            '        missing = {"type", "title", "status", "detail"} - set(data)',
            '        assert not missing, f"{label}: missing problem fields {sorted(missing)}"',
            "    else:",
            "        _validate_schema(data, schema, label)",
            "    assert data.get('status') == expected_status, (",
            "        f\"{label}: problem status {data.get('status')!r} != {expected_status}\"",
            "    )",
            "",
            "",
            "def _event_dod_checks(event_type: str) -> list[dict[str, Any]]:",
            "    return [",
            "        check for check in DOD_KAFKA_CHECKS",
            "        if EVENT_TYPE_BY_NAME[check['event']] == event_type",
            "    ]",
            "",
            "",
            "def _captured_event_key(",
            "    event_type: str, captures: dict[str, Any]",
            ") -> str | None:",
            "    key = captures.get(EVENT_CONTRACTS[event_type]['key'])",
            "    return str(key) if key is not None else None",
            "",
            "",
            "def _marker_match_templates(checks: list[dict[str, Any]]) -> list[tuple[str, Any]]:",
            "    if not _uses_run_marker(SMOKE_REQUEST_TEMPLATE):",
            "        return []",
            "    return [",
            "        (path, expected)",
            "        for check in checks",
            "        for path, expected in check['match'].items()",
            "        if _uses_run_marker(expected)",
            "    ]",
            "",
            "",
            "def _event_check_groups(",
            "    event_type: str, captures: dict[str, Any]",
            ") -> list[list[dict[str, Any]]]:",
            "    checks = _event_dod_checks(event_type)",
            "    keyed: dict[str, list[dict[str, Any]]] = {}",
            "    unkeyed = []",
            "    for check in checks:",
            "        if check['key'] is None:",
            "            unkeyed.append(check)",
            "        else:",
            "            key = _resolve_template(check['key'], captures)",
            "            keyed.setdefault(key, []).append(check)",
            "    if len(keyed) <= 1:",
            "        # Single-key checks must all hold on the same record.",
            "        return [checks]",
            "    groups = list(keyed.values())",
            "    if unkeyed:",
            "        groups.append(unkeyed)",
            "    return groups",
            "",
            "",
            "def _event_correlation(",
            "    event_type: str,",
            "    captures: dict[str, Any],",
            "    checks: list[dict[str, Any]] | None = None,",
            ") -> tuple[str | None, list[tuple[str, Any]]]:",
            "    if checks is None:",
            "        checks = _event_dod_checks(event_type)",
            "    declared_keys = [check['key'] for check in checks if check['key'] is not None]",
            "    captured_key = _captured_event_key(event_type, captures)",
            "    key = captured_key",
            "    if declared_keys:",
            "        key = _resolve_template(declared_keys[0], captures)",
            "    dynamic_key = any(_TEMPLATE_REFERENCE.search(value) for value in declared_keys)",
            "    marker_matches = [",
            "        (path, _resolve_template(expected, captures))",
            "        for path, expected in _marker_match_templates(checks)",
            "    ]",
            "    assert dynamic_key or marker_matches or (",
            "        captured_key is not None and key == captured_key",
            "    ), (",
            '        f"no smoke correlation for {event_type}; isolated broker/topic state "',
            '        "is required without a propagated run marker or a correlated key"',
            "    )",
            "    return key, marker_matches",
            "",
            "",
            "_EventCorrelation = tuple[str | None, list[tuple[str, Any]], list[dict[str, Any]]]",
            "",
            "",
            "def _event_correlations(",
            "    event_type: str, captures: dict[str, Any]",
            ") -> list[_EventCorrelation]:",
            "    return [",
            "        (*_event_correlation(event_type, captures, checks), checks)",
            "        for checks in _event_check_groups(event_type, captures)",
            "    ]",
            "",
            "",
            "def _assert_kafka_dod_match(",
            "    envelope: dict[str, Any],",
            "    captures: dict[str, Any],",
            "    checks: list[dict[str, Any]] | None = None,",
            ") -> bool:",
            "    if checks is None:",
            "        checks = _event_dod_checks(str(envelope.get('event_type', '')))",
            "    for check in checks:",
            "        for path, expected in check['match'].items():",
            "            resolved = _resolve_template(expected, captures)",
            "            actual = _json_path(envelope, path)",
            "            assert actual == resolved, f'{path}: {actual!r} != {resolved!r}'",
            "    return bool(checks)",
            "",
            "",
            "def _assert_event_record_contract(",
            "    record: dict[str, Any],",
            "    expected_event_type: str,",
            "    captures: dict[str, Any],",
            "    *,",
            "    require_dod_match: bool,",
            "    dod_checks: list[dict[str, Any]] | None = None,",
            ") -> dict[str, Any]:",
            "    contract = EVENT_CONTRACTS.get(expected_event_type)",
            '    assert contract is not None, f"unknown event contract: {expected_event_type}"',
            "    assert record.get('topic') == contract['topic'], (",
            "        f\"event topic violation: {record.get('topic')!r} != {contract['topic']!r}\"",
            "    )",
            "    envelope = record.get('envelope')",
            '    assert isinstance(envelope, dict), "event record missing envelope"',
            "    assert envelope.get('event_type') == expected_event_type, (",
            "        f\"event type violation: {envelope.get('event_type')!r} != \"",
            '        f"{expected_event_type!r}"',
            "    )",
            "    _validate_schema(",
            "        envelope, contract['schema'], f'event {expected_event_type}'",
            "    )",
            "    data = envelope.get('data')",
            '    assert isinstance(data, dict), "event envelope missing data object"',
            "    key_field = str(contract['key'])",
            '    assert key_field in data, f"event data missing key field {key_field!r}"',
            "    expected_key = str(data[key_field])",
            "    assert record.get('key') == expected_key, (",
            "        f\"event key violation: {record.get('key')!r} != {expected_key!r}\"",
            "    )",
            "    if require_dod_match:",
            "        if dod_checks is None:",
            "            dod_checks = _event_dod_checks(expected_event_type)",
            "        for check in dod_checks:",
            "            if check['key'] is not None:",
            "                declared_key = _resolve_template(check['key'], captures)",
            "                assert record['key'] == declared_key, (",
            "                    f\"DoD key violation: {record['key']!r} != {declared_key!r}\"",
            "                )",
            "        matched = _assert_kafka_dod_match(envelope, captures, dod_checks)",
            '        assert matched, f"no DoD kafka_event check matched {expected_event_type}"',
            "    return envelope",
            "",
            "",
            "def _capture_end_offsets(",
            "    bootstrap: str, topics: list[str]",
            ") -> dict[str, dict[int, int] | None]:",
            '    admin = AdminClient({"bootstrap.servers": bootstrap})',
            "    metadata = admin.list_topics(timeout=10.0)",
            "    config: dict[str, Any] = {",
            '        "bootstrap.servers": bootstrap,',
            '        "group.id": f"factory-offsets-{uuid4().hex}",',
            '        "enable.auto.commit": False,',
            "    }",
            "    consumer = Consumer(config)",
            "    offsets: dict[str, dict[int, int] | None] = {}",
            "    try:",
            "        for topic in topics:",
            "            topic_metadata = metadata.topics.get(topic)",
            "            if topic_metadata is None:",
            "                offsets[topic] = None",
            "                continue",
            "            if topic_metadata.error is not None:",
            "                raise AssertionError(",
            '                    f"metadata error for topic {topic}: {topic_metadata.error}"',
            "                )",
            "            partitions = sorted(topic_metadata.partitions)",
            "            if not partitions:",
            '                raise AssertionError(f"topic {topic} has no partitions")',
            "            boundaries: dict[int, int] = {}",
            "            for partition in partitions:",
            "                partition_metadata = topic_metadata.partitions[partition]",
            "                partition_error = getattr(partition_metadata, 'error', None)",
            "                if partition_error is not None:",
            "                    raise AssertionError(",
            '                        f"metadata error for topic {topic} "',
            '                        f"partition {partition}: {partition_error}"',
            "                    )",
            "                try:",
            "                    _, high = consumer.get_watermark_offsets(",
            "                        TopicPartition(topic, partition), timeout=10.0, cached=False",
            "                    )",
            "                except Exception as exc:",
            "                    raise AssertionError(",
            '                        f"watermark lookup failed for topic {topic} "',
            '                        f"partition {partition}: {exc}"',
            "                    ) from exc",
            "                boundaries[int(partition)] = int(high)",
            "            offsets[topic] = boundaries",
            "    finally:",
            "        consumer.close()",
            "    return offsets",
            "",
            "",
            "def _matches_event_fields(",
            "    envelope: dict[str, Any], matches: list[tuple[str, Any]]",
            ") -> bool:",
            "    try:",
            "        return all(",
            "            _json_path(envelope, path) == expected for path, expected in matches",
            "        )",
            "    except AssertionError:",
            "        return False",
            "",
            "",
            "def _consume_all_matching(",
            "    bootstrap: str,",
            "    topics: list[str],",
            "    key: str | None = None,",
            "    *,",
            "    event_type: str | None = None,",
            "    exclude_event_type: str | None = None,",
            "    min_offsets: dict[str, dict[int, int] | None] | None = None,",
            "    marker_matches: list[tuple[str, Any]] | None = None,",
            "    timeout_s: float = 20.0,",
            "    observation_window_s: float | None = None,",
            ") -> list[dict[str, Any]]:",
            "    window = (",
            "        OBSERVATION_WINDOW_SECONDS",
            "        if observation_window_s is None",
            "        else observation_window_s",
            "    )",
            '    group_id = f"factory-it-{uuid4().hex}"',
            "    if min_offsets is not None:",
            "        missing_topics = [topic for topic in topics if topic not in min_offsets]",
            "        if missing_topics:",
            "            raise AssertionError(",
            '                f"missing offset boundary for topics {missing_topics}"',
            "            )",
            "    consumer = KafkaEventConsumer(",
            "        bootstrap_servers=bootstrap,",
            "        group_id=group_id,",
            "        topics=topics,",
            "    )",
            "    records: list[dict[str, Any]] = []",
            "    try:",
            "        consumer.start(start_offsets=min_offsets)",
            "        first_deadline = time.monotonic() + timeout_s",
            "        duplicate_deadline: float | None = None",
            "        while True:",
            "            now = time.monotonic()",
            "            deadline = (",
            "                duplicate_deadline\n"
            "                if duplicate_deadline is not None\n"
            "                else first_deadline",
            "            )",
            "            if now >= deadline:",
            "                break",
            "            message = consumer.poll(min(0.1, deadline - now))",
            "            if message is None:",
            "                continue",
            "            if min_offsets is not None:",
            "                if message.topic not in min_offsets:",
            "                    raise AssertionError(",
            '                        f"missing offset boundary for topic {message.topic}"',
            "                    )",
            "                topic_boundary = min_offsets[message.topic]",
            "                if topic_boundary is not None:",
            "                    required_offset = topic_boundary.get(message.partition)",
            "                    if required_offset is None:",
            "                        continue",
            "                    if message.offset < required_offset:",
            "                        continue",
            "            if key is not None and message.key != key:",
            "                continue",
            "            envelope = json.loads(message.value)",
            '            assert isinstance(envelope, dict), "event envelope must be a JSON object"',
            "            observed = envelope.get('event_type')",
            '            assert isinstance(observed, str), "event_type must be a string"',
            "            if event_type is not None and observed != event_type:",
            "                continue",
            "            if exclude_event_type is not None and observed == exclude_event_type:",
            "                continue",
            "            if marker_matches and not _matches_event_fields(",
            "                envelope, marker_matches",
            "            ):",
            "                continue",
            "            records.append(",
            "                {",
            "                    'topic': message.topic,",
            "                    'key': message.key,",
            "                    'offset': message.offset,",
            "                    'partition': message.partition,",
            "                    'envelope': envelope,",
            "                }",
            "            )",
            "            if duplicate_deadline is None:",
            "                duplicate_deadline = time.monotonic() + window",
            "    finally:",
            "        consumer.close()",
            "    if not records:",
            '        raise AssertionError(f"event not observed for key {key}")',
            "    return records",
            "",
            "",
            "def _consume_event_groups(",
            "    bootstrap: str,",
            "    event_type: str,",
            "    captures: dict[str, Any],",
            "    min_offsets: dict[str, dict[int, int] | None],",
            "    correlations: list[_EventCorrelation],",
            ") -> list[dict[str, Any]]:",
            "    contract = EVENT_CONTRACTS[event_type]",
            "    topic = contract['topic']",
            "    envelopes = []",
            "    for key, marker_matches, checks in correlations:",
            "        matches = marker_matches",
            "        if envelopes and all(check['key'] is None for check in checks):",
            "            # Prefer a validated keyed record that satisfies the unkeyed checks.",
            "            matches = [",
            "                (path, _resolve_template(expected, captures))",
            "                for check in checks",
            "                for path, expected in check['match'].items()",
            "            ]",
            "            if any(",
            "                (key is None or key == str(envelope['data'][contract['key']]))",
            "                and _matches_event_fields(envelope, matches)",
            "                for envelope in envelopes",
            "            ):",
            "                continue",
            "            # A previously validated record cannot satisfy this full filter.",
            "        timeout_s = max(",
            '            (float(check.get("timeout_s", 20.0)) for check in checks),',
            "            default=20.0,",
            "        )",
            "        records = _consume_all_matching(",
            "            bootstrap, [topic], key, event_type=event_type,",
            "            min_offsets=min_offsets, marker_matches=matches,",
            "            timeout_s=timeout_s,",
            "        )",
            "        group_envelopes = [",
            "            _assert_event_record_contract(",
            "                record, event_type, captures, require_dod_match=bool(checks),",
            "                dod_checks=checks,",
            "            )",
            "            for record in records",
            "        ]",
            "        assert len(group_envelopes) == 1, (",
            "            f'expected exactly one correlated {event_type} record for key {key!r} '",
            "            f'in the {OBSERVATION_WINDOW_SECONDS}s observation window, '",
            "            f'observed {len(group_envelopes)}'",
            "        )",
            "        envelopes.append(group_envelopes[0])",
            "    return envelopes",
            "",
            "",
            "def _run_asgi_action(app: Any, action: Any) -> Any:",
            "    async def run() -> Any:",
            "        transport = httpx.ASGITransport(app=app)",
            "        error: BaseException | None = None",
            "        result: Any = None",
            "        async with app.router.lifespan_context(app):",
            "            try:",
            "                async with httpx.AsyncClient(",
            "                    transport=transport,",
            "                    base_url='http://testserver',",
            "                    follow_redirects=True,",
            "                ) as client:",
            "                    result = await action(client)",
            "            except BaseException as exc:",
            "                error = exc",
            "        if error is not None:",
            "            raise error",
            "        return result",
            "    return asyncio.run(run())",
            "",
            "",
            "def _post_smoke(bootstrap: str) -> tuple[dict[str, Any], dict[str, Any]]:",
            "    settings = Settings(",
            '        api_host="127.0.0.1",',
            "        api_port=8000,",
            '        log_level="WARNING",',
            "        kafka_bootstrap_servers=bootstrap,",
            "    )",
            "    app = create_app(settings)",
            "    async def action(",
            "        client: httpx.AsyncClient,",
            "    ) -> tuple[dict[str, Any], dict[str, Any]]:",
            "        response = await client.request(",
            "            SMOKE_METHOD, SMOKE_PATH, json=SMOKE_REQUEST_BODY",
            "        )",
            "        data = response.json()",
            "        _assert_http_response_contract(",
            "            response.status_code, response.headers.get('content-type'), data",
            "        )",
        ]
    )
    if smoke_method.upper() == "POST":
        lines.extend(
            [
                "        invalid = await client.request(SMOKE_METHOD, SMOKE_PATH, json={})",
                "        _assert_problem_response_contract(",
                "            invalid.status_code,",
                "            invalid.headers.get('content-type'),",
                "            invalid.json(),",
                "            expected_status=ERROR_EXPECT_STATUS,",
                "            expected_content_type=ERROR_CONTENT_TYPE,",
                "            schema=ERROR_RESPONSE_SCHEMA,",
                '            label="invalid request",',
                "        )",
            ]
        )
    lines.extend(
        [
            "        captures = _capture_response(data, SMOKE_CAPTURES)",
            "        return data, captures",
            "    return _run_asgi_action(app, action)",
            "",
            "",
            "def test_http_kafka_event_contract_schema(kafka_bootstrap: str) -> None:",
            '    assert HTTP_EVENT_TYPE is not None, "no HTTP event contract configured"',
            "    contract = EVENT_CONTRACTS[HTTP_EVENT_TYPE]",
            "    min_offsets = _capture_end_offsets(kafka_bootstrap, [contract['topic']])",
            "    _, captures = _post_smoke(kafka_bootstrap)",
            "    checks = _event_dod_checks(HTTP_EVENT_TYPE)",
            "    if len(checks) <= 1:",
            "        key, marker_matches = _event_correlation(HTTP_EVENT_TYPE, captures)",
            "        correlations = [(key, marker_matches, checks)]",
            "    else:",
            "        correlations = _event_correlations(HTTP_EVENT_TYPE, captures)",
            "    _consume_event_groups(",
            "        kafka_bootstrap, HTTP_EVENT_TYPE, captures, min_offsets, correlations",
            "    )",
        ]
    )
    if request_event and produced_event is not None:
        lines.extend(
            [
                "",
                "",
                "def test_consumer_kafka_event_contract_schema(kafka_bootstrap: str) -> None:",
                "    assert CONSUMER_REQUEST_EVENT_TYPE is not None, (",
                '        "no consumer request event configured"',
                "    )",
                "    assert CONSUMER_RESULT_EVENT_TYPE is not None, (",
                '        "no consumer result event configured"',
                "    )",
                "    request_contract = EVENT_CONTRACTS[CONSUMER_REQUEST_EVENT_TYPE]",
                "    result_contract = EVENT_CONTRACTS[CONSUMER_RESULT_EVENT_TYPE]",
                "    request_min_offsets = _capture_end_offsets(",
                "        kafka_bootstrap, [request_contract['topic']]",
                "    )",
                "    _, captures = _post_smoke(kafka_bootstrap)",
                "    request_correlations = _event_correlations(",
                "        CONSUMER_REQUEST_EVENT_TYPE, captures",
                "    )",
                "    result_correlations = _event_correlations(",
                "        CONSUMER_RESULT_EVENT_TYPE, captures",
                "    )",
                "    request_envelopes = _consume_event_groups(",
                "        kafka_bootstrap, CONSUMER_REQUEST_EVENT_TYPE, captures,",
                "        request_min_offsets, request_correlations,",
                "    )",
                "    result_min_offsets = _capture_end_offsets(",
                "        kafka_bootstrap, [result_contract['topic']]",
                "    )",
                "    publisher = KafkaPublisherAdapter(bootstrap_servers=kafka_bootstrap)",
                "    try:",
                f"        handler = {request_event.handler_class}(publisher)",
                "        for envelope in request_envelopes:",
                f"            handler.handle({request_event.data_class}(**envelope['data']))",
                "    finally:",
                "        publisher.close()",
                "    _consume_event_groups(",
                "        kafka_bootstrap, CONSUMER_RESULT_EVENT_TYPE, captures,",
                "        result_min_offsets, result_correlations,",
                "    )",
            ]
        )
    if publish_failure_declared:
        lines.extend(
            [
                "",
                "",
                "class _FailingPublisher:",
                "    def close(self) -> None:",
                "        return None",
                "",
                "    def ping(self) -> None:",
                "        return None",
            ]
        )
        for event in events:
            lines.extend(
                [
                    "",
                    f"    def {event.publish_method}(",
                    "        self, data: Any, *, key: str",
                    "    ) -> None:",
                    '        raise EventPublishError("event publish failed")',
                ]
            )
        lines.extend(
            [
                "",
                "",
                "def test_http_publish_failure_returns_problem() -> None:",
                "    settings = Settings(",
                '        api_host="127.0.0.1",',
                "        api_port=8000,",
                '        log_level="WARNING",',
                '        kafka_bootstrap_servers="127.0.0.1:9092",',
                "    )",
                "    app = create_app(settings, publisher=_FailingPublisher())",
                "    async def action(client: httpx.AsyncClient) -> None:",
                "        response = await client.request(",
                "            SMOKE_METHOD, SMOKE_PATH, json=SMOKE_REQUEST_BODY",
                "        )",
                "        _assert_problem_response_contract(",
                "            response.status_code,",
                "            response.headers.get('content-type'),",
                "            response.json(),",
                "            expected_status=PUBLISH_FAILURE_EXPECT_STATUS,",
                "            expected_content_type=PUBLISH_FAILURE_CONTENT_TYPE,",
                "            schema=PUBLISH_FAILURE_RESPONSE_SCHEMA,",
                '            label="publish failure",',
                "        )",
                "    _run_asgi_action(app, action)",
            ]
        )
    lines.append("")
    return "\n".join(lines)


__all__ = [
    "consumer_source",
    "contracts_source",
    "http_source",
    "integration_tests_source",
    "kafka_source",
    "metrics_source",
    "openapi_source",
    "runtime_tests_source",
]
