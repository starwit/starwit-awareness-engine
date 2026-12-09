# How-To Install
`helm install sae oci://registry-1.docker.io/starwitorg/sae`

# How-To Edit Grafana Dashboards
- Open SAE-Grafana -> _Sign In_ (admin:admin, klick _Skip_)
- Open Dashboard you want to edit
- Save editable copy (click _Save_ -> _Save as copy_)
- Enter edit mode (click _Edit_)
- Apply your changes
- Export (click _Export_ -> _Export as code_ and check _Share dashboard with another instance_)
- Replace content of corresponding file in `sae/grafana-dashboards` with exported JSON
- Replace name in JSON with original name (i.e. remove `copy` suffix)
- Commit

# Acknowledgements
- `node_exporter_full.json` was sourced from [`rfmoz/grafana-dashboards`](https://github.com/rfmoz/grafana-dashboards/blob/fa9f41fa3efed31d5c2de73cd332a340797c0ec7/prometheus/node-exporter-full.json)

# Image Provisioning
In case you need to pre-download images onto your target machine, you need a list of images to pull (e.g. with `sudo k3s ctr images pull` in the K3s case)
Toggle the components you need in the heredoc, then run the command below (all other values are the chart defaults).
```bash
helm template sae oci://registry-1.docker.io/starwitorg/sae \
  $(sed -E '/^\s*(#|$)/d; s/^\s*(\S+)\s+(\S+).*/--set \1.enabled=\2/' <<'EOF'
# component            enabled
positionSource         true
videoSource            true
axisAdapter            false
objectDetector         true
objectTracker          true
frameAnonymizer        true
geoMapper              true
detectionAggregator    false
detectionSampler       true
cleaningStatusFilter   false
redisWriter            true
databaseWriter         false
api                    true
EOF
) | grep 'image:' \
  | sed -E 's/^.*image: *"?([^"]+)"?.*$/\1/; /^[^/]+$/s|^|docker.io/library/|; /^(localhost|[^/]*[.:][^/]*)\//!s|^|docker.io/|' \
  | sort -u
```
**Note:** The `object-detector` image comes in one variant per hardware (`<version>-cuda`, `<version>-openvino`, `<version>-cpu`), chosen by `objectDetector.settingsYaml.model.device` (or `objectDetector.image.variant`). With chart defaults the list contains the `-cpu` variant; append e.g. `--set objectDetector.image.variant=cuda` (Nvidia) or `--set objectDetector.image.variant=openvino` (Intel GPU) to the `helm template` command to list the image you actually deploy.

**Note:** If you use custom model weights for `object-detector` (`objectDetector.customWeights.enabled`), you also need to pull the weights image `docker.io/starwitorg/sae-object-detector-weights:<objectDetector.customWeights.imageTag>`, which is not part of the list above.

# Changelog
**Breaking changes (esp. with regard to config format) should only happen on major version bumps (i.e. you should be fine with just upgrading in all other cases)**
## 15.0.0
- **Breaking:** Update `object-detector` from 4.3.0 to 5.0.0 (see its [changelog](https://github.com/starwit/object-detector#changelog), incl. the changes of 4.3.1)
  - The image is published per hardware variant only (`<version>-cuda`, `<version>-openvino`, `<version>-cpu`; no plain `<version>` tag anymore). The chart appends the variant to `objectDetector.image.tag`:
    it is derived from `settingsYaml.model.device` (`cuda*` -> `cuda`, `intel*` -> `openvino`, otherwise `cpu`) or can be set explicitly with the new value `objectDetector.image.variant`.
    Rendering fails if the variant does not fit the device (e.g. device `cuda` with variant `cpu`)
  - Only `yolov8n.pt` and `yolov8m.pt` are bundled with the image (no longer `yolov8s/l/x.pt`)
  - `max_batch_interval` is removed (ignored if still set); `max_batch_size` is optional and defaults to the TensorRT engine's maximum, 1 on device `cpu` or 8 otherwise. New settings `decode_workers` and `model.cpu_threads`
  - Nvidia: requires driver >= 570 (GPUs older than Turing are no longer supported); TensorRT engines built for another GPU must be rebuilt
  - New metrics `object_detector_decode_duration`, `_preprocess_duration`, `_inference_duration` and `_postprocess_duration`; `object_detector_get_duration` now covers the full processing time per frame
  - Migration:
    - If you override `objectDetector.image.tag`, set it to the plain version (e.g. `5.0.0`, not `5.0.0-cuda`) and let the device select the variant (or set `objectDetector.image.variant`). Tags before 5.0.0 have no variant suffix and therefore do not work with this chart version
    - TensorRT weights images (`customWeights.imageTag` `*-trrt-*` / `*-tensorrt`) need device `cuda` (-> `cuda` variant); OpenVINO weights images need device `intel:gpu` (-> `openvino` variant) or `intel:cpu` / `cpu` (`openvino` or `cpu` variant)
    - If you used `yolov8s.pt`, `yolov8l.pt` or `yolov8x.pt`, switch to `yolov8n.pt` / `yolov8m.pt` or provide the weights via `customWeights`
- SAE Overview dashboard: the object-detector panel now shows the end-to-end frame latency (`object_detector_get_duration`); a new panel shows the per-step durations (decode, preprocess, inference, postprocess, publish) and the batch size

## 14.1.0
- Update `redis-writer` to 2.2.0 (update `vision-lib` to 1.4.0; add config option `target_redis.b64_encode` (default `true`); if set to `false`, raw protobuf bytes are written to field `proto_data` instead of base64 into `proto_data_b64`)

## 14.0.0
- Remove `cronist-source` (will be deployed via its own Helm chart from the [cronist-source](https://github.com/starwit/sae-cronist-source) repository)
  - **Breaking:** The `cronistSource` values section has been removed

## 13.2.2
- Make chart render successfully with default values and all components enabled

## 13.2.1
- Update `cronist-source` to 0.2.1 (improve http error logging)

## 13.2.0
- Add `cronist-source` (disabled by default; single instance; plays videos assigned by [cronist](https://github.com/starwit/cronist) into the pipeline)
  - Downstream stages need to read from its output prefix (default `cronistsource`) and should enable input backpressure (e.g. `objectDetector.settingsYaml.redis.input_backpressure.enabled`)

## 13.1.0
- Add redis-writer Grafana dashboard

## 13.0.0
- `video-source` supports optional frame masking now
  - Set `maskConfigMap` on an instance to mount an externally managed configmap (containing the mask image) at `/code/mask` and point `settingsYaml.mask_path` to the mask file (e.g. `/code/mask/mask.png`)
- Breaking config change: `videoSource` values section now also follows the `instances` pattern (a list of instances; each entry with a unique `name` and its own `settingsYaml`)
  - Migration: move each former `settingsYamls` entry into `settingsYaml` of a new instance; use the former `id` as `name` to keep resource names unchanged

## 12.4.0
- Update `detection-sampler` to 1.1.0 (adds filter predicate `is_edge`)

## 12.3.0
- Add `frame-anonymizer` (disabled by default; blurs the bounding boxes of privacy sensitive detections within the frame)

## 12.2.0
- Update `object-detector` to 4.3.0 (adds options `redis.input_backpressure` and `redis.output_backpressure`; both disabled by default)

## 12.1.0
- Update `geo-mapper` to 1.1.0 (adds option `ignore_edge_detections`; default `false`)

## 12.0.0
- Rename `ai-control` to `detection-sampler` and update it to 1.0.0
  - Breaking config change: `aiControl` is now `detectionSampler`
  - Breaking config change: the filter options `min_confidence`, `min_width`, `min_height`, `max_detections`, `time_past` and `cooldown_seconds` are replaced by a list of independent `filters` (a message is forwarded if any of them matches) plus a top level `heartbeat_interval`. Refer to the updated values template and the detection-sampler [changelog](https://github.com/starwit/sae-detection-sampler?tab=readme-ov-file#changelog) for the migration
  - The default stream prefixes now match the component defaults (input `objecttracker`, output `detectionsampler`); adapt downstream stages accordingly
- `detection-sampler` supports multiple instances now
  - Breaking config change: `settingsYaml` is now a list `instances` (each entry with a unique `name` and its own `settingsYaml`, analogous to `axisAdapter` and `redisWriter`)

## 11.5.0
- Update `ai-control` to 0.2.0 (adds option `cooldown_seconds`)

## 11.4.0
- Add `axis-adapter` (disabled by default; bridges "AXIS Scene Metadata" from MQTT into SAE messages; supports multiple instances)
- Add `enabled` flag to `video-source` and `object-detector` (both default `true`), i.e. every component can now be switched on and off individually

## 11.3.0
- Add support for the Intel `xe` kernel driver (needed for Intel Panther Lake GPU)

## 11.2.0
- Add `api` (disabled by default; reports lifecycle events and forwards frames to a remote backend Valkey)

## 11.1.0
- Add optional scheduled restart for `object-detector`

## 11.0.2
- Update `position-source` to 3.0.1 (fix no GPS data on `3D DGPS FIX`)

## 11.0.1
- Update `redis-writer` to 2.1.3 (add metric `redis_writer_output_buffer_size`)

## 11.0.0
- Update `position-source` to 3.0.0 (remove spike rejection from gps filter; fixes filter getting stuck)

## 10.0.0
- Update `position-source` to 2.0.0 (add GPS filter; remove serial reader support)

## 9.0.1
- Update `object-tracker` to 4.0.1 (no changes, except image build process)
- Update `redis-writer` to 2.1.1 (improve metrics, no functional changes)

## 9.0.0
**Helm Chart needs to be reinstalled when updating to 9.0.0 (due to migration from Bitnami to official charts)!**
- Update `video-source` to 2.3.3 (fix 100% CPU load on cam fail, decrease timeouts, improve frame pacing)
- Update `object-tracker` to 4.0.0 (significantly reduce docker image size, narrow tracking support to OCSort only)
  - Remove `needsGPU` from values
- Grafana
  - Provision SAE overview and node exporter dashboards
  - Enable unauthenticated dashboard access
- Migrate Grafana, Valkey and Prometheus from Bitnami to official helm charts
  - `.Values.redis` is now `.Values.valkey`
  - If your existing values contain that section please refer to the [Valkey chart](https://github.com/valkey-io/valkey-helm/tree/main/valkey) documentation and adapt your config

## 8.1.3
- Update `redis-writer` to 2.1.1 (fix bug where frame data removal would quietly fail)

## 8.1.2
- Update `object-detector` to 4.2.1 (updates Intel dependencies)

## 8.1.1
- Update `video-source` to 2.3.2 (fixes >10fps framerates being impossible)

## 8.1.0
- Add `cleaning-status-filter`
- Update `object-detector` to 4.2.0 (no functional changes, improves docker build)
- Update `redis-writer` to 2.1.0 (updates deps and switches to `valkey-py` and `vision-lib==1.0.0`)
- Update `ai-control` to 0.1.3

## 8.0.0
- Update `geo-mapper` to 1.0.0
- Breaking config change, refer to geo-mapper [changelog](https://github.com/starwit/sae-geo-mapper?tab=readme-ov-file#changelog) to see details (TL;DR: use the updated values template to recreate geo-mapper config)

## 7.1.2
- Update `redis-writer` to 2.0.3 (fix discarding all messages bug)

## 7.1.1
- Fix Bitnami charts, uses bitnamilegacy now; Long-term solution is needed

## 7.1.0
- Update components
  - `position-source` to 1.2.0
  
## 7.0.0
- Add `position-source`
- Add `detection-aggregator`
- Remove `geo-merger`
- Update components
  - `video-source` to 2.3.1 (supports setting camera position from position-source stream; supports NVIDIA hardware video decoder)
  - `object-detector` to 4.1.0 (supports Intel GPUs through openvino)
  - `object-tracker` to 3.3.0
  - `geo-mapper` to 0.10.0 (supports dynamic position mode)
  - `redis-writer` to 2.0.2 (support more flexible mapping; supports more message types)
- Config changes
  - All component configs now closer resemble actual individual config files -> all components now have a `settingsYaml` key in some way, which contains the settings.yaml contents and is used more consistently throughout the values, please refer to `customvalues.template.yaml` for details
  - Log levels are not set by helm anymore and need to be configured within the `settingsYaml` sections
  - `object-detector` had config changes (`inference_size` and `classes` now in `model`)
  - `redis-writer` had a major config update

## 6.3.0
- Update `geo-mapper` to 0.7.0 (update `vision-api` to 3.1.0), which now adds the configured camera location to the output message (`frame.camera_location`); in the case of `passthrough==True` a configured location is still honoured, i.e. added to the message

## 6.2.0
- Update `geo-mapper` to 0.6.0 (adds `remove_unmapped_detections` feature extending geo-filtering)

## 6.1.0
- Update `geo-mapper` to 0.5.0 (adds geo-filtering feature)

## 6.0.2
- Update `sae-redis-writer` to 1.2.2, which fixed a memory leak (would occur when connection was down and writer started buffering messages)

## 6.0.1
- `object-tracker`: Change default Kalman parameters (`Q_xy_scaling`, `Q_s_scaling`) to values we have empirically found to perform better in typical traffic observation use cases

## 6.0.0
- `object-detector`: Do not filter classes by default (i.e. if `classes` was unset before, only cars were detected, now the filter is off when unset) -> if your config didn't include a `classes` filter and you were only interested in cars, you have to explicitly add that now, otherwise no config change needed

## 5.0.2
- Increase default Valkey CPU limit (to 500mCPU)

## 5.0.1
- Increase default Valkey memory limit (from 192MiB to 512MiB) to help with high-throughput scenarios

## 5.0.0
- Add capability to run multiple instances of `redis-writer`, i.e. multiple data targets -> `config` key is now `configs` and holds a list; each config is as before with the exception of a unique `name` that must be added

## 4.0.0
- Separate model weights from `object-detector` image. It is now possible to feed custom weights for the YOLO model via a Docker image, check `tools/sae-object-detector-weights` for how to build such an image -> **you HAVE to change the config here**, check values template for the correct format (in the simplest case, you have to set `weights_path` to e.g. `yolov8m.pt` if you use default weights)

## 3.0.0
- `object-detector` is fully configurable now (i.e. everything below key `config` is passed to the object-detector as content in `settings.yaml`) -> the config format must now match `settings.yaml` of the component (see `values.template.yaml` or `object-detector` repo for details)
- No functionality changes

## 2.13.0
- Update `object-detector` to 2.4.0 (adds `drop_edge_detections` feature)

## 2.12.0
- Update `geo-mapper` to 0.4.0 (additional mapping options)

## 2.11.0
- Update `object-tracker` to 3.1.0

## 2.10.2
- Complete Valkey migration (init containers)

## 2.10.1
- Switch from Redis to Valkey

## 2.10.0
- Add `geo-merger` (disabled by default)
- Update `video-source` to 1.0.1

## 2.9.1
- Add message counter metric to `redis-writer`

## 2.9.0
- Update `redis-writer` to 1.2.0 (improve performance on high RTT links by using pipelined redis client, effectively batching messages)
