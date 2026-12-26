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
            "    def start(self) -> None:",
            "        self._consumer.subscribe(self._topics)",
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
    package: str = context["package"]
    callbacks: list[EventView] = list(context["consumed_events"])
    handler_imports = sorted(
        (event.handler_module, event.handler_class)
        for event in callbacks
        if event.handler_module and event.handler_class
    )
    key_capture: str | None = context.get("smoke_key_capture")
    smoke_method: str = context["smoke_method"]
    response_schema: dict[str, Any] | None = None
    if spec.api:
        from service_factory.render.spec_surfaces import success_response

        _, candidate_schema = success_response(spec.api[0])
        if isinstance(candidate_schema, dict):
            response_schema = candidate_schema
    dod_checks = {
        "schema_version": "1",
        "service_name": context["service_name"],
        "checks": [check.model_dump(mode="json") for check in spec.dod],
    }
    lines = [
        '"""Integration tests generated from the HTTP and event contracts."""',
        "",
        "from __future__ import annotations",
        "",
        "import json",
        "import time",
        "from typing import Any",
        "from uuid import uuid4",
        "",
        "from fastapi.testclient import TestClient",
        "from jsonschema import Draft202012Validator",
        "",
        f"from {package}.adapters.outbound.kafka import (",
        "    EVENT_SCHEMAS,",
        "    EVENT_TOPICS,",
        "    KafkaEventConsumer,",
        *(["    KafkaPublisherAdapter,"] if callbacks else []),
        "    decode_event,",
        ")",
    ]
    if callbacks:
        data_classes = sorted({event.data_class for event in callbacks})
        lines.append(f"from {package}.application.contracts import " + ", ".join(data_classes))
        for module, handler_class in handler_imports:
            lines.append(
                f"from {package}.application.use_cases.{module}.handler import {handler_class}"
            )
    lines.extend(
        [
            f"from {package}.bootstrap.app import create_app",
            f"from {package}.infrastructure.settings import Settings",
            "",
            "EVENT_KEY_CAPTURE: str | None = "
            + (json.dumps(key_capture) if key_capture else "None"),
            f"SMOKE_METHOD = {json.dumps(smoke_method)}",
            f"SMOKE_PATH = {json.dumps(context['smoke_path'])}",
            f"SMOKE_EXPECT_STATUS = {int(context['smoke_expect_status'])}",
            f"SMOKE_MARKER = {json.dumps(context['smoke_marker'])}",
            "SMOKE_REQUEST_BODY: Any = "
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
            "DOD_CHECKS: dict[str, Any] = " + _json_literal(dod_checks),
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
            "def _event_key(captures: dict[str, Any]) -> str | None:",
            "    if EVENT_KEY_CAPTURE is None:",
            "        return None",
            "    value = captures.get(EVENT_KEY_CAPTURE)",
            "    return str(value) if value is not None else None",
            "",
            "",
            "def _resolve_template(value: Any, captures: dict[str, Any]) -> Any:",
            "    if isinstance(value, str):",
            '        text = value.replace("${run_marker}", SMOKE_MARKER)',
            "        for name, captured in captures.items():",
            '            text = text.replace("${" + name + "}", str(captured))',
            "        return text",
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
            "def _assert_kafka_dod_match(",
            "    envelope: dict[str, Any], captures: dict[str, Any]",
            ") -> None:",
            "    event_type = str(envelope['event_type'])",
            "    for check in DOD_CHECKS['checks']:",
            "        if check.get('type') != 'kafka_event' or check.get('event') != event_type:",
            "            continue",
            "        for path, expected in check.get('match', {}).items():",
            "            resolved = _resolve_template(expected, captures)",
            "            actual = _json_path(envelope, path)",
            "            assert actual == resolved, f'{path}: {actual!r} != {resolved!r}'",
            "",
            "",
            "def _consume_matching(",
            "    bootstrap: str,",
            "    topics: list[str],",
            "    key: str | None = None,",
            "    *,",
            "    event_type: str | None = None,",
            "    exclude_event_type: str | None = None,",
            "    timeout_s: float = 20.0,",
            ") -> dict[str, Any]:",
            '    group_id = f"factory-it-{uuid4().hex}"',
            "    consumer = KafkaEventConsumer(",
            "        bootstrap_servers=bootstrap,",
            "        group_id=group_id,",
            "        topics=topics,",
            "    )",
            "    consumer.start()",
            "    deadline = time.monotonic() + timeout_s",
            "    try:",
            "        while time.monotonic() < deadline:",
            "            message = consumer.poll(0.5)",
            "            if message is None:",
            "                continue",
            "            if key is not None and message.key != key:",
            "                continue",
            "            envelope = decode_event(message.value)",
            '            observed = str(envelope["event_type"])',
            "            if event_type is not None and observed != event_type:",
            "                continue",
            "            if exclude_event_type is not None and observed == exclude_event_type:",
            "                continue",
            "            return envelope",
            "    finally:",
            "        consumer.close()",
            '    raise AssertionError(f"event not observed for key {key}")',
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
            "    with TestClient(app) as client:",
            "        response = client.request(",
            "            SMOKE_METHOD, SMOKE_PATH, json=SMOKE_REQUEST_BODY",
            "        )",
            "        assert response.status_code == SMOKE_EXPECT_STATUS",
            "        data = response.json()",
            "        Draft202012Validator(RESPONSE_SCHEMA).validate(data)",
            "        for field_name, expected in SMOKE_EXPECT_JSON_FIELDS.items():",
            "            assert data[field_name] == expected",
        ]
    )
    if smoke_method == "POST":
        lines.extend(
            [
                "        invalid = client.request(SMOKE_METHOD, SMOKE_PATH, json={})",
                "        assert invalid.status_code == 422",
                "        content_type = invalid.headers['content-type']",
                "        assert content_type.startswith('application/problem+json')",
                "        invalid_body = invalid.json()",
                "        assert {'type', 'title', 'status', 'detail', 'code'} <= set(invalid_body)",
            ]
        )
    lines.extend(
        [
            "        captures = _capture_response(data, SMOKE_CAPTURES)",
            "    return data, captures",
            "",
            "",
            "def test_http_kafka_event_contract_schema(kafka_bootstrap: str) -> None:",
            "    _, captures = _post_smoke(kafka_bootstrap)",
            "    key = _event_key(captures)",
            "    envelope = _consume_matching(",
            "        kafka_bootstrap, list(EVENT_TOPICS.values()), key",
            "    )",
            '    event_type = str(envelope["event_type"])',
            "    Draft202012Validator(EVENT_SCHEMAS[event_type]).validate(envelope)",
            "    _assert_kafka_dod_match(envelope, captures)",
        ]
    )
    if callbacks:
        first = callbacks[0]
        lines.extend(
            [
                "",
                "",
                "def test_consumer_kafka_event_contract_schema(kafka_bootstrap: str) -> None:",
                "    _, captures = _post_smoke(kafka_bootstrap)",
                "    key = _event_key(captures)",
                f"    consumed_name = {json.dumps(first.name)}",
                "    request_envelope = _consume_matching(",
                "        kafka_bootstrap,",
                "        [EVENT_TOPICS[consumed_name]],",
                "        key,",
                "        event_type=consumed_name,",
                "    )",
                "    Draft202012Validator(EVENT_SCHEMAS[consumed_name]).validate(request_envelope)",
                "    request_data = request_envelope['data']",
                "    if not isinstance(request_data, dict):",
                "        raise AssertionError('invalid request event data')",
                "    publisher = KafkaPublisherAdapter(bootstrap_servers=kafka_bootstrap)",
                "    try:",
                f"        {first.handler_class}(publisher).handle(",
                f"            {first.data_class}(**request_data)",
                "        )",
                "    finally:",
                "        publisher.close()",
                "    result_envelope = _consume_matching(",
                "        kafka_bootstrap,",
                "        list(EVENT_TOPICS.values()),",
                "        key,",
                "        exclude_event_type=consumed_name,",
                "    )",
                '    result_type = str(result_envelope["event_type"])',
                "    Draft202012Validator(EVENT_SCHEMAS[result_type]).validate(result_envelope)",
                "    _assert_kafka_dod_match(result_envelope, captures)",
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
