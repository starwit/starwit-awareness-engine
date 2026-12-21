"""Fixtures for the SAE helm chart e2e tests.

Session: one k3d cluster (created or reused), chart dependencies built once.
Module:  one scenario per test module (module attribute SCENARIO), installed into its own
         namespace `e2e-<scenario>` as release `sae-<scenario>`.
"""
import logging
import os
import shutil
from pathlib import Path
from typing import Iterator, List

import pytest
import valkey

from .cluster import K3dCluster
from .helm import Helm
from .kube import Kube
from .model import Cluster, Deployment
from .streams import StreamReader

logger = logging.getLogger(__name__)

TESTS_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = TESTS_DIR.parent
CHART_DIR = REPO_DIR / 'helm' / 'sae'
SCENARIOS_DIR = TESTS_DIR / 'scenarios'
MEDIAMTX_MANIFEST = TESTS_DIR / 'manifests' / 'mediamtx.yaml'
TEST_VIDEO = TESTS_DIR / 'data' / 'traffic.mp4'
ARTIFACTS_DIR = TESTS_DIR / 'e2e-artifacts'
CACHE_DIR = TESTS_DIR / '.cache'

K3S_IMAGE = 'rancher/k3s:v1.34.13-k3s1'
NODE_VIDEO_DIR = '/var/lib/sae-e2e'  # hostPath used by manifests/mediamtx.yaml

_FAILED_MODULES = pytest.StashKey[set]()


def _env_flag(name: str) -> bool:
    return os.environ.get(name, '').lower() in ('1', 'true', 'yes')


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup('sae-e2e')
    group.addoption('--keep-cluster', action='store_true', default=_env_flag('E2E_KEEP_CLUSTER'),
                    help='Keep the k3d cluster and scenario namespaces after the run (env: E2E_KEEP_CLUSTER=1)')
    group.addoption('--import-images', action='store_true', default=_env_flag('E2E_IMPORT_IMAGES'),
                    help='Pull images with the local docker daemon and import them into k3d (env: E2E_IMPORT_IMAGES=1)')
    group.addoption('--cluster-name', default=os.environ.get('E2E_CLUSTER_NAME', 'sae-e2e'),
                    help='Name of the k3d cluster (env: E2E_CLUSTER_NAME)')


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(item: pytest.Item, call):
    report = yield
    if report.failed:
        item.session.stash.setdefault(_FAILED_MODULES, set()).add(item.module.__name__)
    return report


@pytest.fixture(scope='session')
def cluster(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Cluster]:
    config = request.config
    keep = config.getoption('--keep-cluster')

    k3d = K3dCluster(config.getoption('--cluster-name'), K3S_IMAGE)
    k3d.up()
    try:
        kubeconfig = k3d.write_kubeconfig(tmp_path_factory.mktemp('kube') / 'config')
        k3d.copy_into_node(TEST_VIDEO, NODE_VIDEO_DIR)

        helm = Helm(kubeconfig, CACHE_DIR / 'helm')
        helm.build_dependencies(CHART_DIR)

        yield Cluster(k3d, Kube(kubeconfig, CACHE_DIR / 'kube'), helm, config.getoption('--import-images'), keep)
    finally:
        if keep:
            logger.info('keeping cluster %s; kubeconfig: k3d kubeconfig get %s; delete: k3d cluster delete %s',
                        k3d.name, k3d.name, k3d.name)
        else:
            k3d.delete()


def _values_files(scenario: str) -> List[Path]:
    scenario_values = SCENARIOS_DIR / f'{scenario}.values.yaml'
    if not scenario_values.exists():
        raise FileNotFoundError(f'no values file for scenario {scenario!r}: {scenario_values}')
    return [SCENARIOS_DIR / 'base.values.yaml', scenario_values]


@pytest.fixture(scope='module')
def deployment(request: pytest.FixtureRequest, cluster: Cluster) -> Iterator[Deployment]:
    scenario = getattr(request.module, 'SCENARIO', None)
    if scenario is None:
        raise RuntimeError(f'{request.module.__name__} must define SCENARIO')
    namespace, release = f'e2e-{scenario}', f'sae-{scenario}'
    values_files = _values_files(scenario)
    kube, helm = cluster.kube, cluster.helm
    artifacts = ARTIFACTS_DIR / scenario
    shutil.rmtree(artifacts, ignore_errors=True)

    # Leftovers of a previous run against a kept cluster
    if helm.release_exists(release, namespace):
        helm.uninstall(release, namespace)
    kube.delete_namespace(namespace)

    if cluster.import_images:
        images = helm.images(release, CHART_DIR, values_files) + ['bluenviron/mediamtx:1.18.0-ffmpeg']
        cluster.k3d.import_images(images)

    deployment = Deployment(scenario, namespace, release, kube)
    try:
        kube.create_namespace(namespace)
        kube.apply(namespace, MEDIAMTX_MANIFEST)
        kube.rollout_status(namespace, 'deployment/streaming-server')
        helm.install(release, CHART_DIR, namespace, values_files)
    except Exception:
        kube.dump_diagnostics(namespace, artifacts)
        raise

    yield deployment

    if request.module.__name__ in request.session.stash.get(_FAILED_MODULES, set()):
        kube.dump_diagnostics(namespace, artifacts)
    if not cluster.keep:
        # uninstall first: the chart has cluster-scoped resources a namespace deletion would leave behind
        helm.uninstall(release, namespace)
        kube.delete_namespace(namespace)


@pytest.fixture(scope='module')
def streams(deployment: Deployment) -> Iterator[StreamReader]:
    with deployment.kube.port_forward(deployment.namespace, f'svc/{deployment.release}-valkey', 6379) as port:
        client = valkey.Valkey(host='127.0.0.1', port=port, socket_timeout=10)
        try:
            client.ping()
            yield StreamReader(client)
        finally:
            client.close()
