"""Progress reporting for the slow parts of the e2e setup: timed steps and a pod watcher.

Everything is reported as plain log lines, so it works with pytest's live logging, the CLI and CI logs.
"""
import json
import logging
import re
import threading
import time
from contextlib import contextmanager
from typing import Dict, Iterator, Optional, Set, Tuple

from .kube import Kube

logger = logging.getLogger(__name__)

# Events that point to a problem are reported by default; routine ones only in verbose mode
PROBLEM_REASONS = {'Failed', 'BackOff', 'FailedScheduling', 'FailedMount'}
ROUTINE_REASONS = {'Pulling', 'Pulled', 'Unhealthy'}
# Probes failing while a container starts up are normal: report these only once per event, not on every repeat
ONCE_REASONS = {'Unhealthy'}


def configure_logging(verbose: bool) -> None:
    """Verbose mode logs the details at debug level: commands, tool output, pod state changes, routine events."""
    for name in ('harness', 'e2e'):  # helpers and the fixtures in e2e/conftest.py
        logging.getLogger(name).setLevel(logging.DEBUG if verbose else logging.INFO)


def format_duration(seconds: float) -> str:
    if seconds < 60:
        return f'{seconds:.1f}s'
    minutes, secs = divmod(int(seconds), 60)
    return f'{minutes}m{secs:02d}s'


def format_bytes(n: float) -> str:
    return f'{n / 1e9:.2f} GB' if n >= 1e9 else f'{n / 1e6:.0f} MB'


class TransferProgress:
    """Logs how far a byte stream got, every `interval` seconds, from a background thread, so it also reports
    while no data flows (before the first byte, and while the receiver works after the last one).

    `total` is an estimate: the percentage is capped below 100 % and shown with `~`. Use as a context manager;
    call `add()` for each chunk and `sent(note)` once all data is handed over.
    """

    def __init__(self, label: str, total: int, interval: float = 10.0):
        self.label = label
        self.total = total
        self.interval = interval
        self.done = 0
        self._start = time.monotonic()
        self._first_byte: Optional[float] = None
        self._sent: Optional[Tuple[float, str]] = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f'progress-{label}', daemon=True)

    def __enter__(self) -> 'TransferProgress':
        self._start = time.monotonic()
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def add(self, n: int) -> None:
        if self._first_byte is None:
            self._first_byte = time.monotonic()
        self.done += n

    def sent(self, note: str) -> None:
        """All data is handed over; from now on report `note` (e.g. what the receiver is still doing)."""
        self._sent = (time.monotonic(), note)
        logger.info('%s: sent %s, %s', self.label, format_bytes(self.done), note)

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            logger.info('%s: %s', self.label, self._status(time.monotonic()))

    def _status(self, now: float) -> str:
        if self._sent is not None:
            since, note = self._sent
            return f'{note} ({format_duration(now - since)})'
        if self._first_byte is None:
            return f'waiting for data ({format_duration(now - self._start)})'
        line = format_bytes(self.done)
        elapsed = now - self._first_byte
        rate = self.done / elapsed if elapsed > 0 else 0
        if self.total > 0:
            line += f' / ~{format_bytes(self.total)} ({min(99, int(100 * self.done / self.total))}%'
            remaining = self.total - self.done
            if elapsed >= 3 and rate > 0:
                line += f', {format_bytes(rate)}/s'
                if remaining > 0:
                    line += f', ~{format_duration(remaining / rate)} left'
            return line + ')'
        return line + (f' ({format_bytes(rate)}/s)' if elapsed >= 3 and rate > 0 else '')


@contextmanager
def step(name: str, heartbeat: Optional[float] = None) -> Iterator[None]:
    """Logs the start of a step, and its duration when it ends (or fails).

    With `heartbeat`, also logs `… name (elapsed)` every that many seconds while the step runs.
    """
    logger.info('▶ %s', name)
    start = time.monotonic()
    stop = threading.Event()
    if heartbeat:
        def beat() -> None:
            while not stop.wait(heartbeat):
                logger.info('… %s (%s)', name, format_duration(time.monotonic() - start))
        threading.Thread(target=beat, name=f'step-{name}', daemon=True).start()
    try:
        yield
    except BaseException:
        logger.error('✗ %s failed after %s', name, format_duration(time.monotonic() - start))
        raise
    finally:
        stop.set()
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


# The ReplicaSet and pod suffixes of a Deployment's pod, e.g. `-7bf9f7df84-qsqcm`
_DEPLOYMENT_POD_SUFFIX = re.compile(r'-[a-z0-9]{6,10}-[a-z0-9]{5}$')


def _pending_reason(pod: dict) -> str:
    """Why a pod is not ready yet, from its first container that isn't done or ready (init containers first)."""
    status = pod['status']
    for container in status.get('initContainerStatuses', []):
        state = container.get('state') or {}
        if 'terminated' in state and state['terminated'].get('exitCode') == 0:
            continue
        return f'init: {_short_state(container)}'
    for container in status.get('containerStatuses', []):
        if not container.get('ready'):
            return _short_state(container)
    return status.get('phase', 'Pending')


def _short_state(container: dict) -> str:
    state = container.get('state') or {}
    if 'waiting' in state:
        return state['waiting'].get('reason', 'waiting')
    if 'running' in state:
        return 'starting'
    if 'terminated' in state:
        return state['terminated'].get('reason', 'terminated')
    return 'pending'


class PodWatcher:
    """Reports on the pods of a namespace while a long wait runs, e.g. `helm install --wait`. Never raises.

    Every `heartbeat` seconds: which pods are not ready yet and why. Right away: events that point to a problem
    (image pull failures, back-off, scheduling or mount failures). At debug level (verbose mode) also every
    container state change and routine events (image pulls, failing readiness probes during startup).
    """

    def __init__(self, kube: Kube, namespace: str, interval: float = 3.0, heartbeat: float = 15.0,
                 name_prefix: str = ''):
        """`name_prefix` (e.g. the helm release name plus `-`) is left out of pod names in the summary."""
        self.kube = kube
        self.namespace = namespace
        self.name_prefix = name_prefix
        self.interval = interval
        self.heartbeat = heartbeat
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._states: Dict[str, str] = {}
        self._seen_events: Set[Tuple[str, int]] = set()
        self._start = 0.0
        self._last_heartbeat = 0.0
        self._pods: list = []

    def __enter__(self) -> 'PodWatcher':
        self._start = self._last_heartbeat = time.monotonic()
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
            now = time.monotonic()
            if now - self._last_heartbeat >= self.heartbeat:
                self._last_heartbeat = now
                self._log(logging.INFO, '%s (%s)', self._summary(), format_duration(now - self._start))
            self._stop.wait(self.interval)

    def _summary(self) -> str:
        if not self._pods:
            return 'waiting for pods to be created'
        pending = [p for p in self._pods if not _pod_is_ready(p)]
        if not pending:
            return f'all {len(self._pods)} pods ready'
        details = ', '.join(f'{self._short_name(p)} ({_pending_reason(p)})' for p in pending)
        return f'waiting for {len(pending)}/{len(self._pods)} pods: {details}'

    def _short_name(self, pod: dict) -> str:
        name = pod['metadata']['name']
        if self.name_prefix and name.startswith(self.name_prefix):
            name = name[len(self.name_prefix):]
        return _DEPLOYMENT_POD_SUFFIX.sub('', name)

    def _log(self, level: int, msg: str, *args) -> None:
        logger.log(level, '[%s] ' + msg, self.namespace, *args)

    def _poll(self) -> None:
        self._poll_pods()
        self._poll_events()

    def _poll_pods(self) -> None:
        output = self.kube.kubectl('get', 'pods', '-n', self.namespace, '-o', 'json', check=False, quiet=True)
        if not output.strip():
            return
        self._pods = json.loads(output)['items']
        if not logger.isEnabledFor(logging.DEBUG):
            return
        for pod in self._pods:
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
            self._log(logging.DEBUG, '%s: %s', key, state if previous is None else f'{previous} → {state}')

    def _poll_events(self) -> None:
        output = self.kube.kubectl('get', 'events', '-n', self.namespace, '-o', 'json', check=False, quiet=True)
        if not output.strip():
            return
        for event in json.loads(output)['items']:
            reason = event.get('reason')
            if reason not in PROBLEM_REASONS and reason not in ROUTINE_REASONS:
                continue
            count = event.get('count') or 1
            key = (event['metadata']['uid'], 1 if reason in ONCE_REASONS else count)
            if key in self._seen_events:
                continue
            self._seen_events.add(key)
            obj = event.get('involvedObject', {}).get('name', '?')
            repeats = f' (x{count})' if count > 1 else ''
            level = logging.WARNING if reason in PROBLEM_REASONS else logging.DEBUG
            self._log(level, '%s %s: %s%s', reason, obj, event.get('message', '').strip(), repeats)
