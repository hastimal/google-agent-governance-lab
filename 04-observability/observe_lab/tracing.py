"""In-memory OpenTelemetry tracer provider for deterministic span capture."""

from __future__ import annotations

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


class InMemoryTracer:
    """Self-contained OpenTelemetry TracerProvider + exporter for each run."""

    def __init__(self, service_name: str = "google-agent-governance-lab-observe") -> None:
        self.exporter = InMemorySpanExporter()
        self.provider = TracerProvider()
        self.provider.add_span_processor(SimpleSpanProcessor(self.exporter))
        self.tracer = self.provider.get_tracer(service_name)

    def get_finished_spans(self) -> list:
        return list(self.exporter.get_finished_spans())

    def clear(self) -> None:
        self.exporter.clear()
