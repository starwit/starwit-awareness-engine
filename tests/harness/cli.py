"""Cluster management for the Makefile (shares the cluster logic with the pytest fixtures).

    python -m harness.cli up|down|status|kubeconfig [--cluster NAME]
"""
import argparse
import logging
import os
import sys

from .cluster import K3dCluster
from .kube import Kube
from .progress import configure_logging
from .paths import CACHE_DIR, DEFAULT_CLUSTER_NAME, K3S_IMAGE, kubeconfig_path, remove_cluster_files


def _up(k3d: K3dCluster) -> None:
    k3d.up()
    print(k3d.write_kubeconfig(kubeconfig_path(k3d.name)))


def _down(k3d: K3dCluster) -> None:
    if k3d.exists():
        k3d.delete()
    else:
        logging.info('cluster %s does not exist', k3d.name)
    remove_cluster_files(k3d.name)


def _status(k3d: K3dCluster) -> None:
    if not k3d.exists():
        print(f'cluster {k3d.name}: not running')
        return
    kubeconfig = k3d.write_kubeconfig(kubeconfig_path(k3d.name))
    kube = Kube(kubeconfig, CACHE_DIR / 'kube')
    print(f'cluster {k3d.name}: up (kubeconfig: {kubeconfig})')
    lines = kube.kubectl('get', 'pods', '-A', quiet=True, check=False).splitlines()
    scenario_lines = [line for line in lines[1:] if line.startswith('e2e-')]
    print('\n'.join(lines[:1] + scenario_lines) if scenario_lines else 'no scenario deployed')


def _kubeconfig(k3d: K3dCluster) -> None:
    if not k3d.exists():
        sys.exit(f'cluster {k3d.name} does not exist (start it with `make cluster-up` or `make dev`)')
    print(k3d.write_kubeconfig(kubeconfig_path(k3d.name)))


COMMANDS = {'up': _up, 'down': _down, 'status': _status, 'kubeconfig': _kubeconfig}


def main() -> None:
    parser = argparse.ArgumentParser(prog='python -m harness.cli', description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=COMMANDS)
    parser.add_argument('--cluster', default=os.environ.get('E2E_CLUSTER_NAME', DEFAULT_CLUSTER_NAME))
    parser.add_argument('--verbose', action='store_true',
                        default=os.environ.get('E2E_VERBOSE', '').lower() in ('1', 'true', 'yes'),
                        help='Also log commands and tool output (env: E2E_VERBOSE=1)')
    args = parser.parse_args()
    # Progress goes to stderr, so stdout only carries results (e.g. the kubeconfig path)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format='%(message)s')
    configure_logging(args.verbose)
    COMMANDS[args.command](K3dCluster(args.cluster, K3S_IMAGE))


if __name__ == '__main__':
    main()
