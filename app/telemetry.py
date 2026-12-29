from collections import defaultdict, deque
from math import ceil
from time import monotonic, process_time


class DashboardDiagnostics:
    def __init__(self):
        self.started = monotonic()
        self.cpu = process_time()
        self.spans = {"a": [], "b": []}

    def observe(self, events):
        for event in events:
            if not event["error"]:
                self.spans[event["target"]].append(
                    (event["start_ms"], event["finish_ms"], event["dispatch_ms"])
                )

    def snapshot(self):
        elapsed = monotonic() - self.started
        result = {"worker_cpu_cores": (process_time() - self.cpu) / elapsed if elapsed else None}
        for target, spans in self.spans.items():
            changes = [(start, 1) for start, end, _ in spans if end > start]
            changes.extend((end, -1) for start, end, _ in spans if end > start)
            current = peak = 0
            for _, change in sorted(changes):
                current += change
                peak = max(peak, current)
            delays = sorted(start - dispatch for start, _, dispatch in spans)
            result[target] = {
                "peak_fetches": peak,
                "dispatch_p95_ms": delays[ceil(len(delays) * 0.95) - 1]
                if len(delays) >= 20
                else None,
            }
        return result


class Bucket:
    def __init__(self):
        self.success = self.failed = 0
        self.timings = deque(maxlen=4096)
        self.cached = None

    def record(self, event):
        if event["error"]:
            self.failed += 1
        else:
            self.success += 1
            self.timings.append(event["duration_ms"])
        self.cached = None

    def snapshot(self):
        if self.cached is None:
            p95 = None
            if self.success >= 20:
                p95 = sorted(self.timings)[ceil(0.95 * len(self.timings)) - 1]
            self.cached = {"success": self.success, "failed": self.failed, "p95_ms": p95}
        return self.cached


class Timeline:
    def __init__(self):
        self.buckets = defaultdict(Bucket)

    def record(self, event):
        elapsed = event.get("finish_ms")
        if elapsed is None:
            elapsed = event["start_ms"] + event["duration_ms"]
        key = (int(elapsed // 1000), event["stage"], event["target"])
        self.buckets[key].record(event)

    def snapshot(self):
        return [
            {"second": second, "stage": stage, "target": target, **bucket.snapshot()}
            for (second, stage, target), bucket in sorted(self.buckets.items())
        ]
