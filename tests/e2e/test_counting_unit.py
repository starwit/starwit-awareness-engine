"""Scenario counting-unit: a roadside traffic counting unit with one camera, position-source, geo-mapping,
redis-writer, frame-anonymizer, detection-sampler and api (see scenarios/counting-unit.values.yaml)."""
import pytest
from visionapi.sae_pb2 import EventMessage, PositionMessage

from harness.checks import assert_pods_healthy, assert_streams_flow, detections

SCENARIO = 'counting-unit'

CAMERA = 'roadside-cam'
LAT, LON = 50.0, 8.0  # static position of the position-source
MAPPING_BOX = (49.9955, 50.0045, 7.993, 8.007)  # min_lat, max_lat, min_lon, max_lon (mapping_area in the values)

POSITION_STREAM = 'positionsource:self'
VIDEO_STREAM = f'videosource:{CAMERA}'
DETECTOR_STREAM = f'objectdetector:{CAMERA}'
TRACKER_STREAM = f'objecttracker:{CAMERA}'
GEOMAPPER_STREAM = f'geomapper:{CAMERA}'
ANONYMIZER_STREAM = f'frameanonymizer:{CAMERA}'
BACKEND_STREAM = f'backend-geomapper:{CAMERA}'  # redis-writer target
SAMPLER_STREAM = f'detectionselector:{CAMERA}'
API_EVENT_STREAM = f'saeapi-event:{CAMERA}'
API_FRAME_STREAM = f'saeapi-frame:{CAMERA}'
API_POLL_INTERVAL_S = 5

PIPELINE_STREAMS = [POSITION_STREAM, VIDEO_STREAM, DETECTOR_STREAM, TRACKER_STREAM, GEOMAPPER_STREAM,
                    ANONYMIZER_STREAM, BACKEND_STREAM]
MIN_MESSAGES = 10


@pytest.fixture(scope='module')
def pipeline(streams):
    """One sample of all pipeline streams, shared by the content tests."""
    return streams.collect(
        PIPELINE_STREAMS, timeout=120, message_types={POSITION_STREAM: PositionMessage},
        until=lambda c: all(len(c[s]) >= MIN_MESSAGES for s in PIPELINE_STREAMS)
                        and any(d.HasField('geo_coordinate') for d in detections(c, GEOMAPPER_STREAM)))


def test_pods_ready_no_restarts(deployment):
    assert_pods_healthy(deployment)
    cronjob = deployment.kube.get(deployment.namespace, 'cronjob', f'{deployment.release}-object-detector-restarter')
    assert cronjob is not None, 'object-detector restart CronJob is missing'


def test_streams_flow(pipeline):
    assert_streams_flow(pipeline, PIPELINE_STREAMS, MIN_MESSAGES)


def test_position_source(pipeline):
    for msg in pipeline[POSITION_STREAM]:
        assert (msg.geo_coordinate.latitude, msg.geo_coordinate.longitude) == pytest.approx((LAT, LON))


def test_video_has_camera_location(pipeline):
    for msg in pipeline[VIDEO_STREAM]:
        assert msg.frame.HasField('camera_location'), 'video frame without camera_location'
        location = msg.frame.camera_location
        assert (location.latitude, location.longitude) == pytest.approx((LAT, LON))


def test_geo_mapping(pipeline):
    all_detections = detections(pipeline, GEOMAPPER_STREAM)
    mapped = [d for d in all_detections if d.HasField('geo_coordinate')]
    assert mapped, f'none of {len(all_detections)} geo-mapper detections got a geo_coordinate'
    min_lat, max_lat, min_lon, max_lon = MAPPING_BOX
    outside = [(d.geo_coordinate.latitude, d.geo_coordinate.longitude) for d in mapped
               if not (min_lat <= d.geo_coordinate.latitude <= max_lat
                       and min_lon <= d.geo_coordinate.longitude <= max_lon)]
    assert not outside, f'{len(outside)} mapped detections lie outside the mapping area, e.g. {outside[:3]}'


def test_backend_output(pipeline):
    messages = pipeline[BACKEND_STREAM]
    assert any(msg.detections for msg in messages), f'no detections in {len(messages)} messages on {BACKEND_STREAM}'
    with_frame = [msg for msg in messages if msg.frame.frame_data or msg.frame.frame_data_jpeg]
    assert not with_frame, f'{len(with_frame)} messages on {BACKEND_STREAM} still carry frame data'


def test_frame_anonymizer_output(pipeline):
    for msg in pipeline[ANONYMIZER_STREAM]:
        assert msg.frame.frame_data or msg.frame.frame_data_jpeg, f'message on {ANONYMIZER_STREAM} without frame'


def test_detection_sampler_output(streams):
    collected = streams.collect([SAMPLER_STREAM], timeout=90, until=lambda c: len(c[SAMPLER_STREAM]) >= 1)
    messages = collected[SAMPLER_STREAM]
    assert messages, f'no message on {SAMPLER_STREAM} within 90 s'
    for msg in messages:  # the any_car filter matched: a full frame with at least one car
        assert msg.frame.frame_data or msg.frame.frame_data_jpeg, f'message on {SAMPLER_STREAM} without frame'
        assert any(d.class_id == 2 for d in msg.detections), 'sampled message without a car detection'


def test_api_startup_event(streams):
    events = streams.history(API_EVENT_STREAM, EventMessage)
    assert any(e.event_type == EventMessage.EventType.STARTUP and e.instance_id == CAMERA for e in events), \
        f'no STARTUP event of instance {CAMERA} on {API_EVENT_STREAM} (events: {events})'


def test_api_frame_forwarding(streams):
    timeout = 3 * API_POLL_INTERVAL_S
    collected = streams.collect([API_FRAME_STREAM], timeout=timeout, until=lambda c: len(c[API_FRAME_STREAM]) >= 1)
    messages = collected[API_FRAME_STREAM]
    assert messages, f'no message on {API_FRAME_STREAM} within {timeout} s'
    assert all(msg.frame.frame_data or msg.frame.frame_data_jpeg for msg in messages), 'forwarded message without frame'


def test_no_restarts(deployment):
    """Last test of the module: no pod restarted while the tests above ran."""
    assert_pods_healthy(deployment)
