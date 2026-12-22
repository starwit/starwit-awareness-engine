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

from harness.cluster import K3dCluster
from harness.helm import Helm
from harness.kube import Kube
from harness.model import Cluster, Deployment
from harness.progress import PodWatcher, configure_logging, step
from harness.paths import (ARTIFACTS_DIR, CACHE_DIR, CHART_DIR, DEFAULT_CLUSTER_NAME, K3S_IMAGE,
                    MEDIAMTX_MANIFEST, NODE_VIDEO_DIR, SCENARIOS_DIR, TEST_VIDEO, kubeconfig_path,
                    remove_cluster_files)
from harness.streams import StreamReader

logger = logging.getLogger(__name__)

_FAILED_MODULES = pytest.StashKey[set]()
SCENARIO_NAMESPACE_PREFIX = 'e2e-'


def _env_flag(name: str) -> bool:
    return os.environ.get(name, '').lower() in ('1', 'true', 'yes')


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup('sae-e2e')
    group.addoption('--keep-cluster', action='store_true', default=_env_flag('E2E_KEEP_CLUSTER'),
                    help='Keep the k3d cluster and scenario namespaces after the run (env: E2E_KEEP_CLUSTER=1)')
    group.addoption('--import-images', action='store_true', default=_env_flag('E2E_IMPORT_IMAGES'),
                    help='Pull images with the local docker daemon and import them into k3d (env: E2E_IMPORT_IMAGES=1)')
    group.addoption('--verbose-log', action='store_true', default=_env_flag('E2E_VERBOSE'),
                    help='Also log commands, tool output, pod state changes and routine events (env: E2E_VERBOSE=1)')
    group.addoption('--cluster-name', default=os.environ.get('E2E_CLUSTER_NAME', DEFAULT_CLUSTER_NAME),
                    help='Name of the k3d cluster (env: E2E_CLUSTER_NAME)')


def pytest_configure(config: pytest.Config) -> None:
    verbose = config.getoption('--verbose-log')
    if verbose:
        # the live log handler must let the debug records of harness.* and e2e.* through
        config.option.log_cli_level = 'DEBUG'
    configure_logging(verbose)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(item: pytest.Item, call):
    report = yield
    if report.failed:
        item.session.stash.setdefault(_FAILED_MODULES, set()).add(item.module.__name__)
    return report


@pytest.fixture(scope='session')
def cluster(request: pytest.FixtureRequest) -> Iterator[Cluster]:
    config = request.config
    keep = config.getoption('--keep-cluster')

    k3d = K3dCluster(config.getoption('--cluster-name'), K3S_IMAGE)
    k3d.up()
    try:
        kubeconfig = k3d.write_kubeconfig(kubeconfig_path(k3d.name))
        with step('copy test video into the node'):
            k3d.copy_into_node(TEST_VIDEO, NODE_VIDEO_DIR)

        helm = Helm(kubeconfig, CACHE_DIR / 'helm')
        helm.build_dependencies(CHART_DIR)

        yield Cluster(k3d, Kube(kubeconfig, CACHE_DIR / 'kube'), helm, config.getoption('--import-images'), keep)
    finally:
        if keep:
            logger.info('keeping cluster %s; inspect with `make shell CLUSTER=%s`, delete with `make cluster-down CLUSTER=%s`',
                        k3d.name, k3d.name, k3d.name)
        else:
            k3d.delete()
            remove_cluster_files(k3d.name)


def _values_files(scenario: str) -> List[Path]:
    scenario_values = SCENARIOS_DIR / f'{scenario}.values.yaml'
    if not scenario_values.exists():
        raise FileNotFoundError(f'no values file for scenario {scenario!r}: {scenario_values}')
    return [SCENARIOS_DIR / 'base.values.yaml', scenario_values]


def _remove_all_scenarios(kube: Kube, helm: Helm) -> None:
    for namespace in kube.namespaces(SCENARIO_NAMESPACE_PREFIX):
        with step(f'remove deployed scenario in namespace {namespace}', heartbeat=15):
            # uninstall first: the chart has cluster-scoped resources a namespace deletion would leave behind
            for release in helm.releases(namespace):
                helm.uninstall(release, namespace)
            kube.delete_namespace(namespace)


@pytest.fixture(scope='module')
def deployment(request: pytest.FixtureRequest, cluster: Cluster) -> Iterator[Deployment]:
    scenario = getattr(request.module, 'SCENARIO', None)
    if scenario is None:
        raise RuntimeError(f'{request.module.__name__} must define SCENARIO')
    namespace, release = f'{SCENARIO_NAMESPACE_PREFIX}{scenario}', f'sae-{scenario}'
    values_files = _values_files(scenario)
    kube, helm = cluster.kube, cluster.helm
    artifacts = ARTIFACTS_DIR / scenario
    shutil.rmtree(artifacts, ignore_errors=True)

    with step(f'scenario {scenario} ready'):
        # Only one scenario runs at a time (memory on build agents): remove every scenario still deployed,
        # e.g. the previous module's with --keep-cluster or leftovers of an earlier run against a kept cluster
        _remove_all_scenarios(kube, helm)

        if cluster.import_images:
            images = helm.images(release, CHART_DIR, values_files) + ['bluenviron/mediamtx:1.18.0-ffmpeg']
            cluster.k3d.import_images(images)

        deployment = Deployment(scenario, namespace, release, kube)
        try:
            kube.create_namespace(namespace)
            with PodWatcher(kube, namespace, name_prefix=f'{release}-'):
                with step('deploy streaming server'):
                    kube.apply(namespace, MEDIAMTX_MANIFEST)
                    kube.rollout_status(namespace, 'deployment/streaming-server')
                with step(f'install helm release {release} (waits for all pods)'):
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
