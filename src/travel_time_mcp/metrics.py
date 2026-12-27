"""Prometheus metrics. Each app has its own registry, so several can live in one process (tests)."""

from prometheus_client import CollectorRegistry, Counter, Histogram


class Metrics:
    """What the server reports at ``/metrics``."""

    def __init__(self) -> None:
        """Register all metrics."""
        self.registry = CollectorRegistry()
        self.questions = Counter(
            "travel_time_questions",
            "Questions by answer: hit (cache only), miss (new requests), fallback (routing unavailable)",
            ["mode", "result"],
            registry=self.registry,
        )
        self.question_seconds = Histogram(
            "travel_time_question_seconds",
            "Time to answer a question",
            ["mode", "result"],
            buckets=(0.01, 0.025, 0.05, 0.1, 0.2, 0.5, 1, 2.5, 5, 10, 20, 40),
            registry=self.registry,
        )
        self.requests = Counter(
            "travel_time_transitous_requests",
            "Requests sent to Transitous by outcome: ok or error",
            ["endpoint", "outcome"],
            registry=self.registry,
        )
        self.request_seconds = Histogram(
            "travel_time_transitous_request_seconds",
            "Response time of Transitous",
            ["endpoint"],
            buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20),
            registry=self.registry,
        )
