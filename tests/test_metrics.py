import select
import socket
import unittest

from metrics import ToolMetrics


class MetricsTest(unittest.TestCase):
    def setUp(self):
        self.receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(self.receiver.close)
        self.receiver.bind(('127.0.0.1', 0))
        self.metrics = ToolMetrics(self.receiver, '01:23:45:67:89:AB')
        self.sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(self.sender.close)
        self.sender.connect(self.receiver.getsockname())

    def receive(self, now):
        # Delivery can be asynchronous even on the loopback interface.
        ready, _, _ = select.select([self.receiver], [], [], 1)
        self.assertTrue(ready, 'UDP fixture packet did not arrive')
        return self.metrics.current(now)

    def send(self, body, mac='01:23:45:67:89:ab'):
        self.sender.send(f'<14>1 - {mac} buddy - - - msg=87,tm=101000,v=4 {body}\n'.encode())

    def test_indx_zero_based_tool_changes_and_park(self):
        self.assertIsNone(self.metrics.current(0))
        self.send('active_extruder v=0i 0')
        self.assertEqual(self.receive(1), 1)
        self.send('is_printing v=1i 0\nactive_extruder v=7i -12')
        self.assertEqual(self.receive(2), 8)
        self.send('active_extruder v=8i 0')
        self.assertIsNone(self.receive(3))

    def test_unrelated_packets_do_not_extend_lifetime(self):
        self.send('active_extruder v=3i 200')
        self.assertEqual(self.receive(0), 4)
        self.send('active_extruder v=1i 250', 'aa:bb:cc:dd:ee:ff')
        self.assertEqual(self.receive(5), 4)
        self.send('active_extruder v=99i 230')
        self.assertEqual(self.receive(5), 4)
        self.send('other_active_extruder v=0i 230')
        self.assertEqual(self.receive(5), 4)
        self.sender.send(b'active_extruder v=6i 0\n')
        self.assertEqual(self.receive(5), 4)
        self.assertIsNone(self.metrics.current(6))
