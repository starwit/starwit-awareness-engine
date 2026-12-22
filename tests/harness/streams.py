import base64
import logging
import time
from collections import defaultdict
from typing import Callable, Dict, List, Optional, Sequence, Type, TypeVar

import valkey
from google.protobuf.message import Message
from visionapi.sae_pb2 import SaeMessage

logger = logging.getLogger(__name__)

Collected = Dict[str, List[Message]]  # SaeMessage unless collect() was given other message_types
M = TypeVar('M', bound=Message)


def decode(fields: Dict[bytes, bytes], message_type: Type[M] = SaeMessage) -> M:
    """Decodes a stream entry written by visionlib (raw `proto_data` or base64 `proto_data_b64`)."""
    if b'proto_data' in fields:
        payload = fields[b'proto_data']
    elif b'proto_data_b64' in fields:
        payload = base64.b64decode(fields[b'proto_data_b64'])
    else:
        raise ValueError(f'stream entry has no proto payload (fields: {list(fields)})')
    msg = message_type()
    msg.ParseFromString(payload)
    return msg


class StreamReader:
    def __init__(self, client: valkey.Valkey):
        self.client = client

    def history(self, stream: str, message_type: Type[M] = SaeMessage) -> List[M]:
        """All entries currently in the stream (also those written before the test started)."""
        return [decode(fields, message_type) for _, fields in self.client.xrange(stream)]

    def collect(self, streams: Sequence[str], timeout: float,
                until: Optional[Callable[[Collected], bool]] = None,
                message_types: Optional[Dict[str, Type[Message]]] = None) -> Collected:
        """Reads messages that are added to the given streams from now on.

        Stops when `until(collected)` is true or after `timeout` seconds, whichever comes first.
        Entries are decoded as SaeMessage unless `message_types` maps their stream to another type
        (e.g. PositionMessage for a position-source stream).
        """
        message_types = message_types or {}
        # Start after the newest existing entry, so only new messages count
        pointers = {}
        for stream in streams:
            newest = self.client.xrevrange(stream, count=1)
            pointers[stream] = newest[0][0] if newest else b'0-0'

        collected: Collected = defaultdict(list)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for stream, entries in self.client.xread(pointers, block=1000) or []:
                stream = stream.decode() if isinstance(stream, bytes) else stream
                for entry_id, fields in entries:
                    collected[stream].append(decode(fields, message_types.get(stream, SaeMessage)))
                    pointers[stream] = entry_id
            if until is not None and until(collected):
                break
        logger.info('collected messages: %s', {s: len(collected[s]) for s in streams})
        return collected
