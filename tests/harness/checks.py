"""Reusable assertions and helpers for scenarios."""
import math
from collections import Counter
from typing import Iterable, List

from visionapi.sae_pb2 import Detection

from .model import Deployment
from .streams import Collected


def assert_pods_healthy(deployment: Deployment) -> None:
    """All pods Ready and no container restarted (restart counts add up since install, so a check at the
    end of a scenario module also catches a pod that crashed and recovered during the module's tests)."""
    _check_pods(deployment)


def _check_pods(deployment: Deployment) -> None:
    pods = deployment.kube.pods(deployment.namespace)
    assert pods, f'no pods in namespace {deployment.namespace}'
    problems: List[str] = []
    for pod in pods:
        name = pod['metadata']['name']
        phase = pod['status'].get('phase')
        if phase == 'Succeeded':
            continue
        if phase != 'Running':
            problems.append(f'{name}: phase {phase}')
        for status in pod['status'].get('containerStatuses', []):
            if not status.get('ready'):
                problems.append(f'{name}/{status["name"]}: not ready ({status.get("state")})')
            if status.get('restartCount', 0) > 0:
                problems.append(f'{name}/{status["name"]}: restarted {status["restartCount"]} time(s)')
    assert not problems, 'unhealthy pods:\n  ' + '\n  '.join(problems)


def assert_streams_flow(collected: Collected, streams: Iterable[str], min_messages: int) -> None:
    counts = {s: len(collected.get(s, [])) for s in streams}
    missing = {s: c for s, c in counts.items() if c < min_messages}
    assert not missing, f'expected >= {min_messages} new messages per stream, got {counts}'


def object_id_counts(collected: Collected, stream: str) -> Counter:
    return Counter(d.object_id for msg in collected.get(stream, []) for d in msg.detections)


def detections(collected: Collected, stream: str) -> List[Detection]:
    return [d for msg in collected.get(stream, []) for d in msg.detections]


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance (haversine) in meters."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((phi2 - phi1) / 2) ** 2
         + math.cos(phi1) * math.cos(phi2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * 6_371_000 * math.asin(math.sqrt(a))
