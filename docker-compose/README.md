# Docker-Compose Version Of The Vision Pipeline
This repository aims at replicating the Helm/Kubernetes-based vision pipeline for local development as closely as possible. It might not always be up-to-date...

## Documentation
A longer explanation of the architecture and the technical setup can be found in `../doc/README.md`.

## Quickstart
1. Copy .env.template and change the name of the copy to .env. Change `VIDEO_PATH` in `.env` to a suitable video file (showing cars) on your machine
2. Run `docker compose up` (the first time may take a while, some images are quite big)
3. Install [sae-introspection](https://github.com/starwit/sae-introspection) to look into the running pipeline
  1. Install libturbojpeg on your OS (e.g. `sudo apt install libturbojpeg`)
  2. Install the tools (`pipx install git+https://github.com/starwit/sae-introspection.git`)
  3. Run `sae-watch` and choose a stream to watch

Hint: You need Python 3.11 for sae components. The introspection tools only need Python 3.10 or newer and are installed into their own environment by pipx.

If you do not get a consistent framerate or your machine gets slow, try lowering the `max_fps` value on the video-source (i.e. 5 fps) in `./video-source-py/video-source-stream1.settings.yaml`. Also, you might want to try setting up your Nvidia GPU, if you have one (see below).

### Database output
If you want to have database output, i.e. store the tracker output in a Postgres DB (which is what prod deployments do), you can replace step 3 from above to `docker compose -f docker-compose-with-db.yaml up`. You'll find a pgadmin web UI to browse the database at http://localhost:5050.

### sae-api
`docker compose up` also starts `sae-api`. It reads video source frames from Valkey and publishes events (`saeapi-event*`) and frames (`saeapi-frame*`) back into the same Valkey (see `./api/api.settings.yaml`; in prod, `backend_valkey` points to a separate backend Valkey).
With `docker compose -f docker-compose-with-backend-valkey.yml up`, two `redis-writer` instances additionally forward `geomapper:stream1` (`redis-writer`) and the sae-api output streams (`redis-writer-api`, keeps frame data) to a separate `backend-valkey` (host port 16379).

## How-To Dev
All relevant components (Valkey and Postgres) have healthchecks in place, s.t. `docker compose up` should "just work".\
In order to have more control you might want to start all components separately (e.g. in tmux panes).
For a working (basic) pipeline you need (at least) the following components running (which is what `docker compose up` will give you by default):
- valkey
- video-source-py
- object-detector
- object-tracker
- streaming-server

For the video source you either need to have a video stream readily available (and configure its uri accordingly) or you can use the streaming-server compose service, which will play a video file on demand (that you have to mount, that is what `VIDEO_PATH` in `.env` is for).\
**Caution:** Do not try to mount the video file directly into the video source container. This is currently not supported as the video source relies on the source to pace itself, the video source will read frames as fast as possible!

If you have a Nvidia or Intel GPU in your system, you can let the object-detector use it (see [How-To Use Nvidia GPU](#how-to-use-nvidia-gpu) and [How-To Use Intel GPU](#how-to-use-intel-gpu) below). The object-tracker `device` can also be changed from `cpu` to `cuda`. No guarantees whether that will work!

### Local changes
Keep machine-specific changes (GPU `deploy` blocks, custom model mounts, different settings, ...) out of the tracked files by putting them into `docker-compose.override.yml` (gitignored).
`docker compose up` loads it automatically on top of `docker-compose.yml` (but not with `-f`, unless you pass both files, and not in the `-with-*` variants, which `include` `docker-compose.yml`).
Single settings of a stage can be overridden with environment variables (nested keys joined by `__`; lists and `null` as JSON, e.g. `[2, 5]`); all other settings still come from the mounted settings file, e.g.:
```yaml
services:
  object-detector:
    image: ${IMAGE_REGISTRY}/sae-object-detector:${OBJECT_DETECTOR_VERSION}-cuda
    environment:
      MODEL__DEVICE: cuda
      MODEL__CLASSES: "null"                  # disable class filter
      MODEL__CONFIDENCE_THRESHOLD: "0.4"
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: all
              capabilities: [gpu]
```
Check the merged result with `docker compose config`.

## Visual Pipeline Introspection
The `sae-watch` tool from [sae-introspection](https://github.com/starwit/sae-introspection) can be used to visually look into the data flows within the pipeline. See more detailed description in its readme.

## How-To Use Nvidia GPU
- Install `nvidia-container-toolkit` (see https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html#installing-with-apt)
- Configure NVIDIA container toolkit (see https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html#configuring-docker)
- Test if the Nvidia runtime works (https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/sample-workload.html#running-a-sample-workload-with-docker)
- Enable GPU support for compose services, where you want it (e.g. `object-detector`)
  Add the following section to each service that needs GPU support:
  ```yaml
  deploy:
    resources:
      reservations:
        devices:
          - driver: nvidia
            count: all
            capabilities: [gpu]
  ```
- Configure application to use Nvidia CUDA
  - In the case of `object-detector` change `model.device` in its settings file (by default at `./object-detector/object-detector.settings.yaml`) from `cpu` to `cuda`
    and switch to the `cuda` image variant by setting `OBJECT_DETECTOR_VARIANT=cuda` in `.env` (the default `cpu` variant cannot use the GPU).
    The model must be a PyTorch (`.pt`) or TensorRT (`.engine`) model. The host needs Nvidia driver >= 570

## How-To Use Intel GPU
- Set `OBJECT_DETECTOR_VARIANT=openvino` in `.env`
- Pass the GPU into the `object-detector` service (if the container cannot open the device, also add the host's `render` group via `group_add`):
  ```yaml
  devices:
    - /dev/dri
  ```
- In `./object-detector/object-detector.settings.yaml` set `model.device` to `intel:gpu` and `model.weights_path` to an OpenVINO model
  (e.g. an `*_openvino_model` directory mounted into the container; `.pt` models do not work on Intel GPUs)