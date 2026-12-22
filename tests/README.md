# SAE Helm chart e2e tests

These tests install the Helm chart (`helm/sae`) in different configurations ("scenarios") into a throwaway
[k3d](https://k3d.io) cluster (k3s in Docker). Each scenario is then checked:
- all pods are Ready and none restarts
- messages flow through the expected Valkey streams
- the message contents make sense (e.g. the tracker outputs vehicle detections with stable object IDs)

Everything is driven by the [`Makefile`](Makefile), locally and in CI ([`.github/workflows/e2e-tests.yaml`](../.github/workflows/e2e-tests.yaml), manual dispatch).

## Scenarios
The scenarios are shaped like production deployments, scaled down to run on CPU with a single looped test video.
Where a deployment would forward data to a backend Valkey (redis-writer, api), the scenario's own Valkey stands in for it.
Camera positions and geometry are made up.

| Scenario | Pipeline | Checks |
| --- | --- | --- |
| `baseline` | video-source → object-detector → object-tracker | Vehicles are detected and tracked with stable object IDs |
| `counting-unit` | Roadside traffic counting unit: one camera with a static position-source, geo-mapper (`map`), redis-writer, frame-anonymizer, detection-sampler, api, object-detector restart CronJob | Camera location on frames, mapped coordinates inside the mapping area, forwarded messages without frames, anonymized frames, sampled frames, api startup event and frame forwarding |
| `multi-camera` | Three cameras sharing one detector, one per geo-mapper mode (`map`, `copy`, `passthrough`), redis-writer for all | Streams of different cameras don't mix, each geo-mapper mode behaves as configured, forwarded messages without frames |

## Requirements
- Docker. With **rootless Docker**, systemd must delegate the `cpuset` cgroup controller, otherwise k3s won't start
  (`docker info` warns `No cpuset support`). The tests check this first and print the fix:
  ```bash
  sudo mkdir -p /etc/systemd/system/user@.service.d
  printf "[Service]\nDelegate=cpu cpuset io memory pids\n" | sudo tee /etc/systemd/system/user@.service.d/delegate.conf
  sudo systemctl daemon-reload   # then log out and in again
  ```
- Python >= 3.11 and [Poetry](https://python-poetry.org) 2.x
- `k3d`, `helm` and `kubectl` are used from `PATH` if present. Otherwise pinned versions are downloaded into `tests/.bin`
  (set `E2E_PINNED_TOOLS=1` to always use the pinned ones)

## Usage
Run from `tests/` (or use `make -C tests <target>` from the repo root). `make` alone shows all targets and variables.

```bash
make test                                # all scenarios; the cluster is deleted afterwards
make test SCENARIO=baseline              # a single scenario
make test ARGS="-x -k content"           # extra pytest arguments
make test IMPORT_IMAGES=0                # let k3s pull the images itself instead of importing them (see below)
make test VERBOSE=1                      # also log commands, k3d/helm/docker output and every pod state change
make dev                                 # like test, but keeps cluster + the last scenario's deployment; reruns reuse the cluster
make shell                               # subshell with KUBECONFIG set for the cluster, e.g. `kubectl get pods -A`
make port-forward SCENARIO=baseline PORT=6380           # scenario's valkey on localhost:6380 (e.g. for sae-introspection)
make cluster-status                      # is the cluster up, which scenario pods run
make cluster-up / make cluster-down      # manage the cluster without running tests
make clean                               # delete cluster, venv, caches, kubeconfigs and artifacts (clean-all: also .bin)
```
Use `CLUSTER=<name>` to work with a cluster other than `sae-e2e` (CI uses one per run).

The first run takes a while: the k3s image, the chart dependencies and all images must be downloaded
(the CPU object-detector image is the biggest). With `make dev`, later runs only reinstall the chart.

By default the images are pulled by your docker (with its login, so no anonymous Docker Hub rate limits) and then
imported into the cluster. They stay in your docker, so a new cluster doesn't download them again; only images that are
missing there are pulled. To get a newer image under an existing tag, `docker pull` it yourself. With `IMPORT_IMAGES=0`,
k3s pulls the images itself, anonymously, into the cluster only.

Your machine is left alone: the tests use their own kubeconfig (`tests/.kube/<cluster>.yaml`, never `~/.kube/config`),
keep kubectl and Helm config/caches in `tests/.cache`, use a dedicated k3d cluster and random local ports.
Only `helm dependency build` writes to `helm/sae/charts/` (gitignored).

## Debugging
- If a test fails, pod descriptions, events and all container logs of the scenario are written to `tests/e2e-artifacts/<scenario>/`
  (uploaded as a build artifact in CI)
- Keep the deployment with `make dev`, then inspect it in `make shell` (`kubectl -n e2e-<scenario> ...`)
  or attach tools to its valkey via `make port-forward SCENARIO=<scenario>`
- Running inside a container (e.g. a containerized CI runner using the host's docker socket): the tests detect this
  (`/.dockerenv`) and connect the container to the k3d network. Force or disable that with `E2E_DOCKER_NETWORK_JOIN=1|0`

## Layout
The tests are in `e2e/`, everything they use to set up and inspect a cluster is in the `harness` package.

| Path | Content |
| --- | --- |
| `Makefile`, `bin/install-tools.sh` | Entrypoint; tool setup |
| `e2e/conftest.py` | Fixtures: cluster (per session), deployment + Valkey access (per scenario module) |
| `e2e/test_<scenario>.py` | One module per scenario |
| `harness/checks.py` | Reusable assertions and helpers (e.g. geo distance) |
| `harness/cli.py` | Cluster management used by the Makefile (same code as the test fixtures) |
| `harness/cluster.py`, `helm.py`, `kube.py` | Wrappers around k3d, Helm and kubectl |
| `harness/streams.py` | Reading the Valkey streams of a scenario (new messages, or a stream's history) |
| `harness/progress.py`, `proc.py`, `paths.py`, `model.py` | Logging and progress, running commands, paths and constants, shared types |
| `scenarios/base.values.yaml` | Overrides for every scenario (all SAE components off, no node-exporter) |
| `scenarios/<scenario>.values.yaml` | The scenario's chart values |
| `manifests/mediamtx.yaml` | RTSP server looping `data/traffic.mp4` as `rtsp://streaming-server:8554/video-stream` |
| `data/` | Test video ([license](data/LICENSE.md)) |

## Adding a scenario
1. Add `scenarios/<name>.values.yaml` and enable the components you need (all are off in `base.values.yaml`).
   Use `rtsp://streaming-server:8554/video-stream` as the video source URI
2. Add `e2e/test_<name_with_underscores>.py` with `SCENARIO = '<name>'` and tests using the `deployment` and `streams`
   fixtures plus the helpers in `harness/checks.py` (see `e2e/test_baseline.py`). Start with `assert_pods_healthy`
   and call it again in the module's last test, which catches pods that restarted while the other tests ran

Each scenario gets its own namespace `e2e-<name>` and release `sae-<name>`. Only one scenario is deployed at a time:
before a scenario is installed, every `e2e-*` namespace (and the releases in it) is removed, which keeps the memory
use of a run at that of the largest scenario. With `KEEP=1` / `make dev` the last scenario stays deployed.
