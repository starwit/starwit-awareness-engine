"""Progress reporting for the slow parts of the e2e setup: timed steps and a pod watcher.

Everything is reported as plain log lines, so it works with pytest's live logging, the CLI and CI logs.
"""
import json
import logging
import threading
import time
from contextlib import contextmanager
from typing import Dict, Iterator, Optional, Set, Tuple

from .kube import Kube

logger = logging.getLogger(__name__)

EVENT_REASONS = {'Pulling', 'Pulled', 'Failed', 'BackOff', 'FailedScheduling', 'FailedMount', 'Unhealthy'}
# Probes failing while a container starts up are normal: report these only once per event, not on every repeat
ONCE_REASONS = {'Unhealthy'}


def format_duration(seconds: float) -> str:
    if seconds < 60:
        return f'{seconds:.1f}s'
    minutes, secs = divmod(int(seconds), 60)
    return f'{minutes}m{secs:02d}s'


@contextmanager
def step(name: str) -> Iterator[None]:
    """Logs the start of a step, and its duration when it ends (or fails)."""
    logger.info('▶ %s', name)
    start = time.monotonic()
    try:
        yield
    except BaseException:
        logger.error('✗ %s failed after %s', name, format_duration(time.monotonic() - start))
        raise
    logger.info('✓ %s (%s)', name, format_duration(time.monotonic() - start))


def _container_state(status: dict) -> str:
    state = status.get('state') or {}
    if 'running' in state:
        return 'Running (ready)' if status.get('ready') else 'Running (not ready)'
    if 'waiting' in state:
        return f'Waiting: {state["waiting"].get("reason", "?")}'
    if 'terminated' in state:
        return f'Terminated: {state["terminated"].get("reason", "?")}'
    return 'Unknown'


def _pod_is_ready(pod: dict) -> bool:
    if pod['status'].get('phase') == 'Succeeded':
        return True
    return any(c.get('type') == 'Ready' and c.get('status') == 'True' for c in pod['status'].get('conditions', []))


class PodWatcher:
    """Logs pod/container state changes and relevant events of a namespace while a long wait runs.

    Use as a context manager around e.g. `helm install --wait`. Never raises.
    """

    def __init__(self, kube: Kube, namespace: str, interval: float = 3.0, heartbeat: float = 30.0):
        self.kube = kube
        self.namespace = namespace
        self.interval = interval
        self.heartbeat = heartbeat
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._states: Dict[str, str] = {}
        self._seen_events: Set[Tuple[str, int]] = set()
        self._start = 0.0
        self._last_output = 0.0
        self._ready = (0, 0)

    def __enter__(self) -> 'PodWatcher':
        self._start = self._last_output = time.monotonic()
        self._thread = threading.Thread(target=self._run, name=f'pod-watcher-{self.namespace}', daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self.interval + 15)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._poll()
            except Exception as e:  # the namespace may not exist yet, the API may hiccup
                logger.debug('pod watcher poll failed: %s', e)
            if time.monotonic() - self._last_output >= self.heartbeat:
                ready, total = self._ready
                self._log('still waiting: %d/%d pods ready (%s)', ready, total,
                          format_duration(time.monotonic() - self._start))
            self._stop.wait(self.interval)

    def _log(self, msg: str, *args) -> None:
        logger.info('[%s] ' + msg, self.namespace, *args)
        self._last_output = time.monotonic()

    def _poll(self) -> None:
        self._poll_pods()
        self._poll_events()

    def _poll_pods(self) -> None:
        output = self.kube.kubectl('get', 'pods', '-n', self.namespace, '-o', 'json', check=False, quiet=True)
        if not output.strip():
            return
        pods = json.loads(output)['items']
        self._ready = (sum(_pod_is_ready(p) for p in pods), len(pods))
        for pod in pods:
            name = pod['metadata']['name']
            statuses = pod['status'].get('initContainerStatuses', []) + pod['status'].get('containerStatuses', [])
            if not statuses:
                self._update(name, pod['status'].get('phase', 'Unknown'))
            for status in statuses:
                self._update(f'{name}/{status["name"]}', _container_state(status))

    def _update(self, key: str, state: str) -> None:
        previous = self._states.get(key)
        if previous != state:
            self._states[key] = state
            self._log('%s: %s', key, state if previous is None else f'{previous} → {state}')

    def _poll_events(self) -> None:
        output = self.kube.kubectl('get', 'events', '-n', self.namespace, '-o', 'json', check=False, quiet=True)
        if not output.strip():
            return
        for event in json.loads(output)['items']:
            if event.get('reason') not in EVENT_REASONS:
                continue
            count = event.get('count') or 1
            key = (event['metadata']['uid'], 1 if event['reason'] in ONCE_REASONS else count)
            if key in self._seen_events:
                continue
            self._seen_events.add(key)
            obj = event.get('involvedObject', {}).get('name', '?')
            repeats = f' (x{count})' if count > 1 else ''
            self._log('%s %s: %s%s', event['reason'], obj, event.get('message', '').strip(), repeats)
