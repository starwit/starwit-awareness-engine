from dataclasses import dataclass

from .cluster import K3dCluster
from .helm import Helm
from .kube import Kube


@dataclass
class Cluster:
    k3d: K3dCluster
    kube: Kube
    helm: Helm
    import_images: bool
    keep: bool


@dataclass
class Deployment:
    scenario: str
    namespace: str
    release: str
    kube: Kube
