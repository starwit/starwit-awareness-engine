"""Scenario multi-camera: three cameras share one detector, each with another geo-mapper mode, forwarded by
redis-writer (see scenarios/multi-camera.values.yaml)."""
import pytest

from harness.checks import assert_pods_healthy, assert_streams_flow, detections, distance_m

SCENARIO = 'multi-camera'

MAPPED, COPIED, PASSTHROUGH = 'CamMapped', 'CamCopied', 'CamPassthrough'
CAMERAS = [MAPPED, COPIED, PASSTHROUGH]
POSITIONS = {MAPPED: (50.0, 8.0), COPIED: (50.01, 8.01)}  # static positions of the position-sources

STAGES = ['videosource', 'objecttracker', 'geomapper', 'saeoutput']  # saeoutput: redis-writer target
ALL_STREAMS = [f'{stage}:{cam}' for stage in STAGES for cam in CAMERAS]
MIN_MESSAGES = 10
MAX_MAPPED_DISTANCE_M = 1000


@pytest.fixture(scope='module')
def pipeline(streams):
    """One sample of all streams, shared by the content tests."""
    def enough(c):
        return (all(len(c[s]) >= MIN_MESSAGES for s in ALL_STREAMS)
                and all(detections(c, f'geomapper:{cam}') for cam in CAMERAS))
    return streams.collect(ALL_STREAMS, timeout=180, until=enough)


def _pods_with_prefix(deployment, component):
    prefix = f'{deployment.release}-{component}-'
    return sorted(p['metadata']['name'] for p in deployment.kube.pods(deployment.namespace)
                  if p['metadata']['name'].startswith(prefix))


def test_pods_ready_no_restarts(deployment):
    assert_pods_healthy(deployment)
    # instance names are lower-cased by the chart
    assert _pods_with_prefix(deployment, 'video-source') == \
        sorted(f'{deployment.release}-video-source-{cam.lower()}-0' for cam in CAMERAS)
    assert _pods_with_prefix(deployment, 'position-source') == \
        sorted(f'{deployment.release}-position-source-{cam.lower()}-0' for cam in POSITIONS)


def test_streams_flow(pipeline):
    assert_streams_flow(pipeline, ALL_STREAMS, MIN_MESSAGES)


def test_streams_stay_separate(pipeline):
    for stream in ALL_STREAMS:
        camera = stream.split(':', 1)[1]
        foreign = {msg.frame.source_id for msg in pipeline[stream]} - {camera}
        assert not foreign, f'{stream} contains messages of {foreign}'


def test_geo_mode_map(pipeline):
    lat, lon = POSITIONS[MAPPED]
    mapped = [d for d in detections(pipeline, f'geomapper:{MAPPED}') if d.HasField('geo_coordinate')]
    assert mapped, f'no detection of {MAPPED} got a geo_coordinate'
    distances = [distance_m(lat, lon, d.geo_coordinate.latitude, d.geo_coordinate.longitude) for d in mapped]
    assert max(distances) <= MAX_MAPPED_DISTANCE_M, \
        f'{MAPPED}: detections mapped up to {max(distances):.0f} m from the camera (max {MAX_MAPPED_DISTANCE_M} m)'
    assert max(distances) > 0, f'{MAPPED}: all detections got the camera position, they were copied instead of mapped'


def test_geo_mode_copy(pipeline):
    found = detections(pipeline, f'geomapper:{COPIED}')
    assert found, f'no detections on geomapper:{COPIED}'
    for d in found:
        assert (d.geo_coordinate.latitude, d.geo_coordinate.longitude) == pytest.approx(POSITIONS[COPIED])


def test_geo_mode_passthrough(pipeline):
    stream = f'geomapper:{PASSTHROUGH}'
    assert not any(msg.frame.HasField('camera_location') for msg in pipeline[stream]), \
        f'{stream}: frames carry a camera_location although the camera has no position-source'
    assert not any(d.HasField('geo_coordinate') for d in detections(pipeline, stream)), \
        f'{stream}: detections got a geo_coordinate in passthrough mode'


def test_backend_output(pipeline):
    for cam in CAMERAS:
        stream = f'saeoutput:{cam}'
        messages = pipeline[stream]
        assert any(msg.detections for msg in messages), f'no detections in {len(messages)} messages on {stream}'
        assert not any(msg.frame.frame_data or msg.frame.frame_data_jpeg for msg in messages), \
            f'messages on {stream} still carry frame data'


def test_no_restarts(deployment):
    """Last test of the module: no pod restarted while the tests above ran."""
    assert_pods_healthy(deployment)
