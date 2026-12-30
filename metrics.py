"""Optional CORE One INDX tool selection from Buddy's v4 UDP metrics."""

import re
import socket


HEADER = re.compile(rb'<14>1 - ([0-9a-fA-F:]{17}) buddy - - - msg=\d+,tm=\d+,v=4 ')
EXTRUDER = re.compile(rb'^active_extruder v=([0-8])i -?\d+$', re.MULTILINE)


class ToolMetrics:
    def __init__(self, receiver: socket.socket, mac: str = ''):
        self.receiver = receiver
        self.receiver.setblocking(False)
        self.mac = mac.lower().encode()
        self.updated = 0
        self.tool = None

    def current(self, now: float) -> int | None:
        # Bound each batch so unrelated traffic cannot delay the video supervisor.
        for _ in range(64):
            try:
                packet = self.receiver.recv(2048)
            except BlockingIOError:
                break

            header = HEADER.match(packet)
            if not header or (self.mac and header[1].lower() != self.mac):
                continue
            for match in EXTRUDER.finditer(packet[header.end():]):
                index = int(match[1])
                self.tool = index + 1 if index < 8 else None  # 8 parks all INDX tools.
                self.updated = now

        return self.tool if now - self.updated < 6 else None
