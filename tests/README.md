# SAE Helm chart e2e tests

These tests install the Helm chart (`helm/sae`) in different configurations ("scenarios") into a throwaway
[k3d](https://k3d.io) cluster (k3s in Docker). Each scenario is then checked:
- all pods are Ready and none restarts
- messages flow through the expected Valkey streams
- the message contents make sense (e.g. the tracker outputs vehicle detections with stable object IDs)

The same entrypoint runs locally and in CI ([`.github/workflows/e2e-tests.yaml`](../.github/workflows/e2e-tests.yaml), manual dispatch).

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

## Running
```bash
tests/run-e2e.sh -v                          # all scenarios, cluster is deleted afterwards
tests/run-e2e.sh -v -k detector_tracker      # a single scenario (or test)
tests/run-e2e.sh -v --keep-cluster           # keep cluster + deployments for inspection; next run reuses the cluster
tests/run-e2e.sh -v --import-images          # pull images with your docker (and its login), then import them into k3d
```
All arguments go to pytest. Options can also be set via env vars: `E2E_KEEP_CLUSTER=1`, `E2E_IMPORT_IMAGES=1`, `E2E_CLUSTER_NAME=...`

The first run takes a while: the k3s image, the chart dependencies and all images must be downloaded
(the CPU object-detector image is the biggest). Later runs with `--keep-cluster` only reinstall the chart.

Your machine is left alone: the tests use their own kubeconfig (never `~/.kube/config`), keep kubectl and Helm
config/caches in `tests/.cache`, a dedicated k3d cluster (default name `sae-e2e`) and random local ports.
Only `helm dependency build` writes to `helm/sae/charts/` (gitignored).

## Debugging
- If a test fails, pod descriptions, events and all container logs of the scenario are written to `tests/e2e-artifacts/<scenario>/`
  (uploaded as a build artifact in CI)
- With `--keep-cluster`:
  ```bash
  export KUBECONFIG=$(mktemp) && k3d kubeconfig get sae-e2e > $KUBECONFIG
  kubectl -n e2e-detector-tracker get pods
  kubectl -n e2e-detector-tracker port-forward svc/sae-detector-tracker-valkey 6379   # e.g. for sae-introspection
  k3d cluster delete sae-e2e                                                         # when done
  ```
- Running inside a container (e.g. a containerized CI runner using the host's docker socket): the tests detect this
  (`/.dockerenv`) and connect the container to the k3d network. Force or disable that with `E2E_DOCKER_NETWORK_JOIN=1|0`

## Layout
| Path | Content |
| --- | --- |
| `run-e2e.sh`, `bin/install-tools.sh` | Entrypoint; tool setup |
| `scenarios/base.values.yaml` | Overrides for every scenario (all SAE components off, no node-exporter) |
| `scenarios/<scenario>.values.yaml` | The scenario's chart values |
| `manifests/mediamtx.yaml` | RTSP server looping `data/traffic.mp4` as `rtsp://streaming-server:8554/video-stream` |
| `e2e/conftest.py` | Fixtures: cluster (per session), deployment + Valkey access (per scenario module) |
| `e2e/checks.py` | Reusable assertions |
| `e2e/test_<scenario>.py` | One module per scenario |
| `data/` | Test video ([license](data/LICENSE.md)) |

## Adding a scenario
1. Add `scenarios/<name>.values.yaml` and enable the components you need (all are off in `base.values.yaml`).
   Use `rtsp://streaming-server:8554/video-stream` as the video source URI
2. Add `e2e/test_<name_with_underscores>.py` with `SCENARIO = '<name>'` and tests using the `deployment` and `streams`
   fixtures plus the helpers in `e2e/checks.py` (see `e2e/test_detector_tracker.py`)

Each scenario gets its own namespace `e2e-<name>` and release `sae-<name>`.
