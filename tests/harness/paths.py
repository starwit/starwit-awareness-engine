"""Paths and constants shared by the pytest fixtures and the CLI (harness/cli.py)."""
import shutil
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = TESTS_DIR.parent
CHART_DIR = REPO_DIR / 'helm' / 'sae'
SCENARIOS_DIR = TESTS_DIR / 'scenarios'
MEDIAMTX_MANIFEST = TESTS_DIR / 'manifests' / 'mediamtx.yaml'
TEST_VIDEO = TESTS_DIR / 'data' / 'traffic.mp4'
ARTIFACTS_DIR = TESTS_DIR / 'e2e-artifacts'
CACHE_DIR = TESTS_DIR / '.cache'
KUBE_DIR = TESTS_DIR / '.kube'

DEFAULT_CLUSTER_NAME = 'sae-e2e'
K3S_IMAGE = 'rancher/k3s:v1.34.13-k3s1'
NODE_VIDEO_DIR = '/var/lib/sae-e2e'  # hostPath used by manifests/mediamtx.yaml


def kubeconfig_path(cluster_name: str) -> Path:
    return KUBE_DIR / f'{cluster_name}.yaml'


def remove_cluster_files(cluster_name: str) -> None:
    """Removes the kubeconfig and the `make shell` rc files of a deleted cluster."""
    kubeconfig_path(cluster_name).unlink(missing_ok=True)
    shutil.rmtree(KUBE_DIR / f'shell-{cluster_name}', ignore_errors=True)
