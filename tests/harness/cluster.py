import json
import logging
import os
import re
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Iterable, Optional

from .proc import CommandError, run
from .progress import TransferProgress, format_bytes, step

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


def _normalize_image_ref(image: str) -> str:
    """The reference as containerd stores it, e.g. valkey/valkey:9 -> docker.io/valkey/valkey:9."""
    name, sep, digest = image.partition('@')
    first, _, rest = name.partition('/')
    if not rest or ('.' not in first and ':' not in first and first != 'localhost'):
        name = f'docker.io/{name if rest else "library/" + name}'
    if not sep and ':' not in name.rsplit('/', 1)[-1]:
        name += ':latest'
    return name + sep + digest


def _docker_image_id(image: str) -> str:
    # The config digest, like crictl's image id. With docker's containerd image store it is the manifest digest
    # instead: then nothing matches and every image is imported again (as without the check)
    return run(['docker', 'image', 'inspect', '-f', '{{.Id}}', image], quiet=True).strip()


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
                with step(f'start k3d cluster {self.name}', heartbeat=15):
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
        with step(f'create k3d cluster {self.name}', heartbeat=15):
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
                with step(f'pull {image}', heartbeat=15):
                    run(['docker', 'pull', image], timeout=1800, stream=True)
        present = self._node_image_ids()
        missing = [image for image in images if present.get(_normalize_image_ref(image)) != _docker_image_id(image)]
        if len(missing) < len(images):
            logger.info('%d image(s) already in %s', len(images) - len(missing), self.node_container)
        if not missing:
            return
        size = sum(int(run(['docker', 'image', 'inspect', '-f', '{{.Size}}', image], quiet=True).strip() or 0)
                   for image in missing)
        with step(f'import {len(missing)} image(s) (~{format_bytes(size)}) into {self.node_container}'):
            self._import_into_node(missing, size)

    def _node_image_ids(self) -> dict:
        """Image id (config digest) by normalized reference, for all images in the node's containerd."""
        listing = run(['docker', 'exec', self.node_container, 'crictl', 'images', '-o', 'json'],
                      check=False, quiet=True)
        try:
            images = json.loads(listing or '{}').get('images') or []
        except json.JSONDecodeError:
            return {}
        return {tag: image.get('id') for image in images for tag in image.get('repoTags') or []}

    def _import_into_node(self, images: list, expected_size: int, timeout: float = 1800) -> None:
        """Pipes `docker save` into the node's containerd and logs the progress.

        We stream it ourselves: `k3d image import` needs the docker socket at /var/run/docker.sock, which rootless
        docker doesn't have. The data goes through Python so we can count it; `expected_size` (the images'
        uncompressed size) is close to what `docker save` writes.
        """
        deadline = time.monotonic() + timeout
        save = subprocess.Popen(['docker', 'save', *images], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        ctr = subprocess.Popen(
            ['docker', 'exec', '-i', self.node_container, 'ctr', '-n', 'k8s.io', 'images', 'import',
             '--all-platforms', '-'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        ctr_output = []
        # ctr's output is a progress table for terminals, flushed only at the end: keep it for error messages only
        reader = threading.Thread(target=lambda: ctr_output.append(ctr.stdout.read()), daemon=True)
        reader.start()
        try:
            with TransferProgress('import', expected_size) as progress:
                self._pump(save, ctr, progress, deadline, timeout)
                ctr.wait(timeout=max(1.0, deadline - time.monotonic()))
            save_rc = save.wait(timeout=30)
        except BaseException:
            for proc in (save, ctr):
                proc.kill()
                proc.wait()
            raise
        finally:
            save.stdout.close()
        reader.join(timeout=5)
        save_err = save.stderr.read().decode(errors='replace').strip()
        save.stderr.close()
        if save_rc != 0 or ctr.returncode != 0:
            ctr_err = b''.join(ctr_output).decode(errors='replace').strip()[-4000:]
            raise RuntimeError(f'image import failed (docker save exit {save_rc}, ctr exit {ctr.returncode}):\n'
                               + '\n'.join(filter(None, [save_err, ctr_err])))

    @staticmethod
    def _pump(save: subprocess.Popen, ctr: subprocess.Popen, progress: TransferProgress, deadline: float,
              timeout: float) -> None:
        """Copies `docker save` output into ctr's stdin, counting the bytes."""
        while chunk := save.stdout.read1(1 << 20):
            if time.monotonic() > deadline:
                raise TimeoutError(f'image import took longer than {timeout:.0f}s')
            try:
                ctr.stdin.write(chunk)
            except BrokenPipeError:
                break  # ctr exited early; its exit code and output tell why
            progress.add(len(chunk))
        try:
            ctr.stdin.close()
        except BrokenPipeError:
            pass
        progress.sent('containerd is unpacking the images')

    def delete(self) -> None:
        if self._container_id is not None:
            run(['docker', 'network', 'disconnect', self.network, self._container_id], check=False)
        run(['k3d', 'cluster', 'delete', self.name])
