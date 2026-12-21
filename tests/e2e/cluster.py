import json
import logging
import os
import re
import socket
import subprocess
from pathlib import Path
from typing import Iterable, Optional

from .proc import CommandError, run
from .progress import step

logger = logging.getLogger(__name__)


def _free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def own_container_id() -> Optional[str]:
    """Returns the id of the docker container we are running in, or None when running on a host.

    Detection can be forced with E2E_DOCKER_NETWORK_JOIN=1 (or disabled with =0).
    """
    forced = os.environ.get('E2E_DOCKER_NETWORK_JOIN')
    if forced == '0':
        return None
    if forced != '1' and not Path('/.dockerenv').exists():
        return None
    try:
        mountinfo = Path('/proc/self/mountinfo').read_text()
        match = re.search(r'/docker/containers/([0-9a-f]{64})/', mountinfo)
        if match:
            return match.group(1)
    except OSError:
        pass
    # Docker uses the short container id as hostname unless it was overridden
    return socket.gethostname()


def _docker_is_rootless() -> bool:
    return 'rootless' in run(['docker', 'info', '-f', '{{.SecurityOptions}}'], check=False, quiet=True)


class K3dCluster:
    """A k3d (k3s in docker) cluster, created on demand and reused if it already exists."""

    def __init__(self, name: str, k3s_image: str):
        self.name = name
        self.k3s_image = k3s_image
        self.created_by_us = False
        self._container_id = own_container_id()

    @property
    def node_container(self) -> str:
        return f'k3d-{self.name}-server-0'

    @property
    def network(self) -> str:
        return f'k3d-{self.name}'

    def exists(self) -> bool:
        return self._status() is not None

    def _status(self) -> Optional[dict]:
        clusters = json.loads(run(['k3d', 'cluster', 'list', '-o', 'json'], quiet=True) or '[]')
        return next((c for c in clusters if c.get('name') == self.name), None)

    def up(self) -> None:
        status = self._status()
        if status is None:
            self._create()
            self.created_by_us = True
        else:
            logger.info('reusing existing k3d cluster %s', self.name)
            if status.get('serversRunning', 0) < status.get('serversCount', 1):
                with step(f'start k3d cluster {self.name}'):
                    run(['k3d', 'cluster', 'start', self.name, '--wait'], stream=True)
        if self._container_id is not None:
            self._join_network()

    def _create(self) -> None:
        self._preflight()
        extra_args = []
        if _docker_is_rootless():
            # kubelet/kube-proxy run in a user namespace: tolerate missing /dev/kmsg and don't touch conntrack sysctls
            logger.info('rootless docker detected, enabling user namespace settings for kubelet and kube-proxy')
            extra_args += [
                '--k3s-arg', '--kubelet-arg=feature-gates=KubeletInUserNamespace=true@server:0',
                '--k3s-arg', '--kube-proxy-arg=conntrack-max-per-core=0@server:0',
            ]
        with step(f'create k3d cluster {self.name}'):
            self._run_create(extra_args)

    def _run_create(self, extra_args: list) -> None:
        run([
            'k3d', 'cluster', 'create', self.name,
            *extra_args,
            '--image', self.k3s_image,
            '--no-lb',
            '--api-port', f'127.0.0.1:{_free_local_port()}',
            '--k3s-arg', '--disable=traefik@server:0',
            '--k3s-arg', '--disable=metrics-server@server:0',
            # lets us reach the API server by container name when we run inside a container ourselves
            '--k3s-arg', f'--tls-san={self.node_container}@server:0',
            '--kubeconfig-update-default=false',
            '--kubeconfig-switch-context=false',
            '--wait', '--timeout', '180s',
        ], stream=True)

    @staticmethod
    def _preflight() -> None:
        """k3s needs the cpuset cgroup controller. Rootless docker only gets it if systemd delegates it."""
        info = run(['docker', 'info'], check=False, quiet=True, include_stderr=True)
        if 'No cpuset support' in info:
            raise RuntimeError(
                'The docker daemon has no access to the cpuset cgroup controller, so k3s cannot start '
                '("failed to find cpuset cgroup (v2)"). This happens with rootless docker, where systemd delegates '
                'only cpu, memory and pids to user services by default. Fix (once, as root):\n'
                '  sudo mkdir -p /etc/systemd/system/user@.service.d\n'
                '  printf "[Service]\\nDelegate=cpu cpuset io memory pids\\n" | '
                'sudo tee /etc/systemd/system/user@.service.d/delegate.conf\n'
                '  sudo systemctl daemon-reload\n'
                'then log out and in again (or reboot), and check that `docker info` no longer warns about cpuset.')

    def _join_network(self) -> None:
        logger.info('running inside container %s, connecting it to network %s', self._container_id, self.network)
        try:
            run(['docker', 'network', 'connect', self.network, self._container_id])
        except CommandError as e:
            if 'already exists' not in e.output:
                raise RuntimeError(
                    f'Could not connect this container ({self._container_id}) to docker network {self.network}. '
                    'Set E2E_DOCKER_NETWORK_JOIN=0 if the k3d API port on 127.0.0.1 is reachable from here.') from e

    def write_kubeconfig(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        kubeconfig = run(['k3d', 'kubeconfig', 'get', self.name], quiet=True)
        if self._container_id is not None:
            kubeconfig = re.sub(r'server: https://[^\s]+', f'server: https://{self.node_container}:6443', kubeconfig)
        path.write_text(kubeconfig)
        path.chmod(0o600)
        return path

    def copy_into_node(self, src: Path, dest_dir: str) -> None:
        """Copies a file into the k3d node container (works no matter where the docker daemon runs)."""
        run(['docker', 'exec', self.node_container, 'mkdir', '-p', dest_dir])
        run(['docker', 'cp', str(src), f'{self.node_container}:{dest_dir}/{src.name}'])

    def import_images(self, images: Iterable[str]) -> None:
        """Pulls images with the local docker daemon (using its credentials) and imports them into the cluster."""
        images = sorted(set(images))
        for image in images:
            if run(['docker', 'image', 'inspect', image], check=False, quiet=True).strip() in ('', '[]'):
                with step(f'pull {image}'):
                    run(['docker', 'pull', image], timeout=1800, stream=True)
        size = sum(int(run(['docker', 'image', 'inspect', '-f', '{{.Size}}', image], quiet=True).strip() or 0)
                   for image in images)
        with step(f'import {len(images)} image(s) ({size / 1e9:.1f} GB) into {self.node_container}'):
            self._import_into_node(images)

    def _import_into_node(self, images: list) -> None:
        # Stream into the node's containerd ourselves: `k3d image import` needs the docker socket at
        # /var/run/docker.sock, which rootless docker doesn't have
        save = subprocess.Popen(['docker', 'save', *images], stdout=subprocess.PIPE)
        try:
            imported = subprocess.run(
                ['docker', 'exec', '-i', self.node_container, 'ctr', '-n', 'k8s.io', 'images', 'import',
                 '--all-platforms', '-'],
                stdin=save.stdout, capture_output=True, text=True, timeout=1800)
        finally:
            save.stdout.close()
            save_rc = save.wait()
        if save_rc != 0 or imported.returncode != 0:
            raise RuntimeError(f'image import failed (docker save exit {save_rc}):\n{imported.stdout}{imported.stderr}')

    def delete(self) -> None:
        if self._container_id is not None:
            run(['docker', 'network', 'disconnect', self.network, self._container_id], check=False)
        run(['k3d', 'cluster', 'delete', self.name])
