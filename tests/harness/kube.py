import json
import logging
import os
import re
import select
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, List, Optional

from .proc import run

logger = logging.getLogger(__name__)


class Kube:
    """Thin kubectl wrapper bound to one kubeconfig (never the user's default one)."""

    def __init__(self, kubeconfig: Path, cache_dir: Path):
        self.kubeconfig = kubeconfig
        # KUBECACHEDIR keeps kubectl's discovery/http cache out of ~/.kube/cache
        self.env = {'KUBECONFIG': str(kubeconfig), 'KUBECACHEDIR': str(cache_dir)}

    def kubectl(self, *args: str, check: bool = True, quiet: bool = False, timeout: float = 600) -> str:
        return run(['kubectl', *args], env=self.env, check=check, quiet=quiet, timeout=timeout)

    def namespace_exists(self, namespace: str) -> bool:
        return self.kubectl('get', 'namespace', namespace, check=False, quiet=True).strip() != ''

    def namespaces(self, prefix: str = '') -> List[str]:
        names = self.kubectl('get', 'namespaces', '-o', 'jsonpath={.items[*].metadata.name}', quiet=True).split()
        return [name for name in names if name.startswith(prefix)]

    def create_namespace(self, namespace: str) -> None:
        self.kubectl('create', 'namespace', namespace)

    def delete_namespace(self, namespace: str) -> None:
        self.kubectl('delete', 'namespace', namespace, '--ignore-not-found', '--wait=true', '--timeout=300s')

    def apply(self, namespace: str, manifest: Path) -> None:
        self.kubectl('apply', '-n', namespace, '-f', str(manifest))

    def rollout_status(self, namespace: str, resource: str, timeout: str = '300s') -> None:
        self.kubectl('rollout', 'status', '-n', namespace, resource, f'--timeout={timeout}')

    def pods(self, namespace: str) -> List[dict]:
        return json.loads(self.kubectl('get', 'pods', '-n', namespace, '-o', 'json', quiet=True))['items']

    def get(self, namespace: str, kind: str, name: str) -> Optional[dict]:
        """The resource as a dict, or None if it doesn't exist."""
        out = self.kubectl('get', kind, name, '-n', namespace, '-o', 'json', '--ignore-not-found',
                           check=False, quiet=True)
        return json.loads(out) if out.strip() else None

    def dump_diagnostics(self, namespace: str, target_dir: Path) -> None:
        """Writes pod state, events and all container logs of a namespace into target_dir."""
        target_dir.mkdir(parents=True, exist_ok=True)
        dumps = {
            'resources.txt': ['get', 'all,configmaps', '-n', namespace, '-o', 'wide'],
            'events.txt': ['get', 'events', '-n', namespace, '--sort-by=.lastTimestamp'],
            'describe-pods.txt': ['describe', 'pods', '-n', namespace],
        }
        for file_name, args in dumps.items():
            (target_dir / file_name).write_text(self.kubectl(*args, check=False, quiet=True))
        for pod in self.pods(namespace):
            name = pod['metadata']['name']
            logs = self.kubectl('logs', '-n', namespace, name, '--all-containers', '--prefix', '--timestamps',
                                check=False, quiet=True)
            previous = self.kubectl('logs', '-n', namespace, name, '--all-containers', '--prefix', '--timestamps',
                                    '--previous', check=False, quiet=True)
            (target_dir / f'{name}.log').write_text(logs)
            if previous.strip():
                (target_dir / f'{name}.previous.log').write_text(previous)
        logger.info('wrote diagnostics for namespace %s to %s', namespace, target_dir)

    @contextmanager
    def port_forward(self, namespace: str, target: str, remote_port: int, timeout: float = 30) -> Iterator[int]:
        """Forwards a random local port to target (e.g. svc/foo) and yields the local port."""
        cmd = ['kubectl', 'port-forward', '-n', namespace, '--address', '127.0.0.1', target, f':{remote_port}']
        logger.debug('$ %s', ' '.join(cmd))
        proc = subprocess.Popen(cmd, env={**os.environ, **self.env}, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        try:
            yield self._await_forwarding(proc, timeout)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()

    @staticmethod
    def _await_forwarding(proc: subprocess.Popen, timeout: float) -> int:
        deadline = time.monotonic() + timeout
        output = []
        while time.monotonic() < deadline:
            ready, _, _ = select.select([proc.stdout], [], [], 0.5)
            if ready:
                line = proc.stdout.readline()
                if line == '' and proc.poll() is not None:
                    break
                output.append(line)
                match = re.search(r'Forwarding from 127\.0\.0\.1:(\d+)', line)
                if match:
                    return int(match.group(1))
            elif proc.poll() is not None:
                break
        raise RuntimeError('kubectl port-forward did not come up:\n' + ''.join(output))

