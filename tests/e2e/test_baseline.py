"""Scenario baseline: video-source -> object-detector (CPU) -> object-tracker on a looped traffic video."""
from harness.checks import assert_pods_healthy, assert_streams_flow, object_id_counts

SCENARIO = 'baseline'

VIDEO_STREAM = 'videosource:stream1'
DETECTOR_STREAM = 'objectdetector:stream1'
TRACKER_STREAM = 'objecttracker:stream1'
ALL_STREAMS = [VIDEO_STREAM, DETECTOR_STREAM, TRACKER_STREAM]

VEHICLE_CLASSES = {2, 5, 7}  # COCO car, bus, truck
MIN_MESSAGES = 10
MIN_TRACK_LENGTH = 10  # messages; the test clip yields tracks of ~50 messages at 5 fps
MIN_TRACKER_SAMPLE = 20  # messages


def test_pods_ready_no_restarts(deployment):
    assert_pods_healthy(deployment)


def test_streams_flow(streams):
    collected = streams.collect(
        ALL_STREAMS, timeout=120,
        until=lambda c: all(len(c[s]) >= MIN_MESSAGES for s in ALL_STREAMS))
    assert_streams_flow(collected, ALL_STREAMS, MIN_MESSAGES)


def test_tracker_content(streams):
    def enough_evidence(c):
        counts = object_id_counts(c, TRACKER_STREAM)
        has_vehicle = any(d.class_id in VEHICLE_CLASSES for msg in c[TRACKER_STREAM] for d in msg.detections)
        return (len(c[TRACKER_STREAM]) >= MIN_TRACKER_SAMPLE and has_vehicle
                and bool(counts) and counts.most_common(1)[0][1] >= MIN_TRACK_LENGTH)

    collected = streams.collect([TRACKER_STREAM], timeout=60, until=enough_evidence)
    messages = collected[TRACKER_STREAM]
    assert len(messages) >= MIN_TRACKER_SAMPLE, \
        f'expected >= {MIN_TRACKER_SAMPLE} messages on {TRACKER_STREAM} within 60 s, got {len(messages)}'

    detections = [d for msg in messages for d in msg.detections]
    assert any(d.class_id in VEHICLE_CLASSES for d in detections), \
        f'no vehicle detections in {len(messages)} tracker messages (classes seen: {sorted({d.class_id for d in detections})})'
    assert all(d.object_id for d in detections), 'tracker output contains detections without object_id'

    counts = object_id_counts(collected, TRACKER_STREAM)
    longest = counts.most_common(1)[0][1] if counts else 0
    assert longest >= MIN_TRACK_LENGTH, \
        f'no object was tracked across >= {MIN_TRACK_LENGTH} messages (longest track: {longest})'


def test_no_restarts(deployment):
    """Last test of the module: no pod restarted while the tests above ran."""
    assert_pods_healthy(deployment)
