"""Deterministic source builders for spec-derived protected workspace files."""

from __future__ import annotations

import json
from typing import Any

from service_factory.render.spec_surfaces import EventView, FieldView, OperationView
from service_factory.spec.models import NormalizedSpec


def _json_literal(value: Any) -> str:
    text = json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False)
    if '"""' in text:
        raise ValueError("JSON literal contains a triple double quote")
    return f'json.loads("""{text}""")'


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
    type_names: set[str] = set()
    uses_config = False
    uses_field = False
    contracts_imports: set[str] = {"EventPublisher"}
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

    router_lines = [
        "def create_router(publisher: EventPublisher) -> APIRouter:",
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
                f"    def {operation.use_case}(body: {operation.request_model}) -> "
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
            router_lines.append(f"    def {operation.use_case}() -> {operation.response_model}:")
            router_lines.append(f"        command = {operation.command_class}()")
        router_lines.append(f"        result = {handler_var}.handle(command)")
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
    ]
    if type_names:
        lines.append("from typing import " + ", ".join(sorted(type_names)))
        lines.append("")
    lines.append("from fastapi import APIRouter")
    pydantic_imports = ["BaseModel"]
    if uses_config:
        pydantic_imports.append("ConfigDict")
    if uses_field:
        pydantic_imports.append("Field")
    lines.append("from pydantic import " + ", ".join(sorted(pydantic_imports)))
    lines.append("")
    lines.append(
        f"from {package}.application.contracts import " + ", ".join(sorted(contracts_imports))
    )
    for module, handler_class in sorted(use_case_imports):
        lines.append(
            f"from {package}.application.use_cases.{module}.handler import {handler_class}"
        )
    for chunk in chunks:
        lines.extend(["", ""])
        lines.extend(chunk)
    lines.append("")
    return "\n".join(lines)


def kafka_source(context: dict[str, Any]) -> str:
    package: str = context["package"]
    events: list[EventView] = context["events"]
    data_classes = sorted({event.data_class for event in events})
    contracts_names = sorted([*data_classes, "EventPublishError"])

    topic_lines = ["EVENT_TOPICS: dict[str, str] = {"]
    for event in events:
        topic_lines.append(f'    "{event.name}": "{event.topic}",')
    topic_lines.append("}")

    const_lines = ["_ENVELOPE_CONSTANTS: dict[str, dict[str, Any]] = {"]
    for event in events:
        const_lines.append(
            f'    "{event.name}": {{"event_type": "{event.envelope_event_type}", '
            f'"schema_version": {event.envelope_schema_version}, '
            f'"source": "{event.envelope_source}"}},'
        )
    const_lines.append("}")

    schema_map = {event.name: event.payload_schema for event in events}
    source_lines: list[str] = [
        '"""Kafka adapter generated from the event contract."""',
        "",
        "from __future__ import annotations",
        "",
        "import json",
        "from dataclasses import asdict, dataclass",
        "from datetime import UTC, datetime",
        "from typing import Any",
        "from uuid import uuid4",
        "",
        "from confluent_kafka import Consumer, KafkaError, Producer, TopicPartition",
        "from confluent_kafka.admin import AdminClient",
        "",
        f"from {package}.application.contracts import " + ", ".join(contracts_names),
        f"from {package}.infrastructure.metrics import record_event_produced",
        "",
        *topic_lines,
        "",
        *const_lines,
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
        "class KafkaPublisherAdapter:",
        "    def __init__(",
        "        self,",
        "        *,",
        "        bootstrap_servers: str,",
        "        security_protocol: str | None = None,",
        "        sasl_mechanism: str | None = None,",
        "        sasl_username: str | None = None,",
        "        sasl_password: str | None = None,",
        "    ) -> None:",
        "        config: dict[str, Any] = {",
        '            "bootstrap.servers": bootstrap_servers,',
        '            "enable.idempotence": True,',
        '            "acks": "all",',
        '            "message.timeout.ms": 10000,',
        "        }",
        "        if security_protocol:",
        '            config["security.protocol"] = security_protocol',
        "        if sasl_mechanism:",
        '            config["sasl.mechanism"] = sasl_mechanism',
        "        if sasl_username:",
        '            config["sasl.username"] = sasl_username',
        "        if sasl_password:",
        '            config["sasl.password"] = sasl_password',
        "        self._config = config",
        "        self._producer = Producer(config)",
        "",
        "    def _publish(self, event_type: str, data: dict[str, Any], *, key: str) -> None:",
        "        topic = EVENT_TOPICS[event_type]",
        "        payload = encode_envelope(build_envelope(event_type, data))",
        "        errors: list[Any] = []",
        "",
        "        def on_delivery(err: Any, _msg: Any) -> None:",
        "            if err is not None:",
        "                errors.append(err)",
        "",
        "        try:",
        "            self._producer.produce(",
        "                topic=topic,",
        '                key=key.encode("utf-8"),',
        "                value=payload,",
        "                on_delivery=on_delivery,",
        "            )",
        "            remaining = self._producer.flush(10.0)",
        "        except Exception as exc:",
        '            raise EventPublishError("event publish failed") from exc',
        "        if remaining > 0 or errors:",
        '            raise EventPublishError("event publish failed")',
        "        record_event_produced(topic=topic, event=event_type)",
        "",
        "    def ping(self, timeout: float = 2.0) -> None:",
        "        try:",
        "            AdminClient(self._config).list_topics(timeout=timeout)",
        "        except Exception as exc:",
        '            raise RuntimeError("event broker unavailable") from exc',
        "",
        "    def close(self) -> None:",
        "        self._producer.flush(5.0)",
    ]
    for event in events:
        source_lines.extend(
            [
                "",
                f"    def {event.publish_method}(self, data: {event.data_class}, *, "
                "key: str) -> None:",
                f'        self._publish("{event.name}", asdict(data), key=key)',
            ]
        )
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
    routes = "[" + ", ".join(f'"{operation.path}"' for operation in operations) + "]"
    event_names = "[" + ", ".join(f'"{event.name}"' for event in events) + "]"
    http_series = ", ".join(
        f"({operation.method.upper()!r}, {operation.path!r}, {str(operation.success_status)!r})"
        for operation in operations
    )
    event_series = ", ".join(
        f"({event.name!r}, {event.topic!r}, {event.role!r})" for event in events
    )
    return "\n".join(
        [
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
            "events_consumed_total = Counter(",
            '    "events_consumed_total",',
            '    "Events consumed total.",',
            '    ("service", "topic", "event"),',
            "    registry=REGISTRY,",
            ")",
            "",
            "",
            "def record_http_request(",
            "    *,",
            "    route: str,",
            "    method: str,",
            "    status: int,",
            "    duration_seconds: float,",
            ") -> None:",
            "    normalized_method = method.upper()",
            "    http_requests_total.labels(",
            "        service=SERVICE_NAME,",
            "        route=route,",
            "        method=normalized_method,",
            "        status=str(status),",
            "    ).inc()",
            "    http_request_duration_seconds.labels(",
            "        service=SERVICE_NAME, route=route, method=normalized_method",
            "    ).observe(max(0.0, duration_seconds))",
            "",
            "",
            "def record_event_produced(*, topic: str, event: str) -> None:",
            "    events_produced_total.labels(",
            "        service=SERVICE_NAME, topic=topic, event=event",
            "    ).inc()",
            "",
            "",
            "def record_event_consumed(*, topic: str, event: str) -> None:",
            "    events_consumed_total.labels(",
            "        service=SERVICE_NAME, topic=topic, event=event",
            "    ).inc()",
            "",
            "",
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
            "        counter = (",
            "            events_produced_total if role == 'produced' else events_consumed_total",
            "        )",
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
    if request_event:
        contracts_imports.add(request_event.data_class)
    if publish_failure_declared:
        contracts_imports.add("EventPublishError")

    lines = [
        '"""Integration tests generated from the HTTP and event contracts."""',
        "",
        "from __future__ import annotations",
        "",
        "import asyncio",
        "import json",
        "import re",
        "import time",
        "from datetime import datetime",
        "from typing import Any",
        "from uuid import uuid4",
        "",
        "import httpx",
        "from confluent_kafka import Consumer, TopicPartition",
        "from confluent_kafka.admin import AdminClient",
        "from jsonschema import Draft202012Validator, FormatChecker",
        "",
        f"from {package}.adapters.outbound.kafka import (",
        "    KafkaEventConsumer,",
        *(["    KafkaPublisherAdapter,"] if request_event else []),
        ")",
    ]
    if contracts_imports:
        lines.append(
            f"from {package}.application.contracts import " + ", ".join(sorted(contracts_imports))
        )
    if request_event:
        lines.append(
            f"from {package}.application.use_cases.{request_event.handler_module}.handler "
            f"import {request_event.handler_class}"
        )
    lines.extend(
        [
            f"from {package}.bootstrap.app import create_app",
            f"from {package}.infrastructure.settings import Settings",
            "",
            f"SMOKE_METHOD = {json.dumps(smoke_method)}",
            f"SMOKE_PATH = {json.dumps(smoke_path)}",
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
            "RESPONSE_SCHEMA: dict[str, Any] = "
            + (_json_literal(response_schema) if response_schema is not None else "{}"),
            'RESPONSE_CONTENT_TYPE = "application/json"',
            "ERROR_EXPECT_STATUS = 422",
            "ERROR_RESPONSE_SCHEMA: dict[str, Any] | None = "
            + (_json_literal(error_schema) if error_schema is not None else "None"),
            'ERROR_CONTENT_TYPE = "application/problem+json"',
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
            "DOD_KAFKA_CHECKS: list[dict[str, Any]] = "
            + _json_literal([check.model_dump(mode="json") for check in dod_kafka_checks]),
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
            "def _consume_matching(",
            "    bootstrap: str,",
            "    topics: list[str],",
            "    key: str | None = None,",
            "    *,",
            "    event_type: str | None = None,",
            "    exclude_event_type: str | None = None,",
            "    min_offsets: dict[str, dict[int, int] | None] | None = None,",
            "    marker_matches: list[tuple[str, Any]] | None = None,",
            "    timeout_s: float = 20.0,",
            ") -> dict[str, Any]:",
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
            "    try:",
            "        consumer.start(start_offsets=min_offsets)",
            "        deadline = time.monotonic() + timeout_s",
            "        while time.monotonic() < deadline:",
            "            message = consumer.poll(0.5)",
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
            "            return {",
            "                'topic': message.topic,",
            "                'key': message.key,",
            "                'envelope': envelope,",
            "            }",
            "    finally:",
            "        consumer.close()",
            '    raise AssertionError(f"event not observed for key {key}")',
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
            "        record = _consume_matching(",
            "            bootstrap, [topic], key, event_type=event_type,",
            "            min_offsets=min_offsets, marker_matches=matches,",
            "        )",
            "        envelope = _assert_event_record_contract(",
            "            record, event_type, captures, require_dod_match=bool(checks),",
            "            dod_checks=checks,",
            "        )",
            "        envelopes.append(envelope)",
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
    if request_event:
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
]
