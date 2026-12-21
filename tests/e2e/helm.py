import logging
import re
from pathlib import Path
from typing import List, Sequence

from .proc import run
from .progress import step

logger = logging.getLogger(__name__)

# Same repositories as in .github/workflows/create-sae-release.yaml (grafana comes from an OCI registry)
CHART_REPOS = {
    'valkey': 'https://valkey.io/valkey-helm/',
    'prometheus-community': 'https://prometheus-community.github.io/helm-charts',
}


class Helm:
    """Thin helm wrapper. Repository config and cache live in a private directory,
    so the user's helm setup is neither needed nor modified."""

    def __init__(self, kubeconfig: Path, cache_dir: Path):
        cache_dir.mkdir(parents=True, exist_ok=True)
        self.env = {
            'KUBECONFIG': str(kubeconfig),
            'KUBECACHEDIR': str(cache_dir / 'kube'),
            'HELM_CONFIG_HOME': str(cache_dir / 'config'),
            'HELM_CACHE_HOME': str(cache_dir / 'cache'),
            'HELM_DATA_HOME': str(cache_dir / 'data'),
            'HELM_REPOSITORY_CONFIG': str(cache_dir / 'repositories.yaml'),
            'HELM_REPOSITORY_CACHE': str(cache_dir / 'repository'),
        }

    def helm(self, *args: str, check: bool = True, quiet: bool = False, timeout: float = 1200,
             stream: bool = False) -> str:
        return run(['helm', *args], env=self.env, check=check, quiet=quiet, timeout=timeout, stream=stream)

    def build_dependencies(self, chart: Path) -> None:
        with step('build helm chart dependencies', heartbeat=15):
            for name, url in CHART_REPOS.items():
                self.helm('repo', 'add', name, url, '--force-update')
            self.helm('dependency', 'build', str(chart), stream=True)

    def release_exists(self, release: str, namespace: str) -> bool:
        return self.helm('status', release, '-n', namespace, check=False, quiet=True).strip() != ''

    def uninstall(self, release: str, namespace: str) -> None:
        self.helm('uninstall', release, '-n', namespace, '--wait', '--ignore-not-found')

    def install(self, release: str, chart: Path, namespace: str, values_files: Sequence[Path],
                timeout: str = '10m', stream: bool = False) -> None:
        args = ['install', release, str(chart), '-n', namespace, '--wait', f'--timeout={timeout}']
        for values_file in values_files:
            args += ['-f', str(values_file)]
        self.helm(*args, stream=stream)

    def images(self, release: str, chart: Path, values_files: Sequence[Path]) -> List[str]:
        """All container images the chart renders with the given values."""
        args = ['template', release, str(chart)]
        for values_file in values_files:
            args += ['-f', str(values_file)]
        rendered = self.helm(*args, quiet=True)
        return sorted({m.group(1) for m in re.finditer(r'^\s*image:\s*"?([^"\s]+)"?\s*$', rendered, re.MULTILINE)})
