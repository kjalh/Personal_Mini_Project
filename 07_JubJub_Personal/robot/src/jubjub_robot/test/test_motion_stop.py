import unittest
from jubjub_robot.motion_stop import StopMonitor


class StopTest(unittest.TestCase):
    def samples(self, speed=0., drift=0.):
        monitor = StopMonitor()
        for i in range(7):
            monitor.update(i+1, 10+i*.1, i*drift, 0., 0., speed, 0., 0.)
        return monitor

    def test_requires_sustained_fresh_stationary_samples(self):
        monitor = self.samples()
        self.assertTrue(monitor.stopped(10., 10.61))
        self.assertFalse(monitor.stopped(10.3, 10.61))
        self.assertFalse(monitor.stopped(10., 11.))

    def test_velocity_or_displacement_prevents_stop_confirmation(self):
        self.assertFalse(self.samples(speed=.04).stopped(10., 10.61))
        self.assertFalse(self.samples(drift=.003).stopped(10., 10.61))

    def test_duplicate_stamps_cannot_extend_stationary_window(self):
        monitor = StopMonitor()
        for i in range(7):
            monitor.update(1, 10+i*.1, 0., 0., 0., 0., 0., 0.)
        self.assertFalse(monitor.stopped(10., 10.61))

    def test_gap_and_nonfinite_feedback_are_not_stop_proof(self):
        monitor = StopMonitor()
        for i,t in enumerate((10.,10.1,10.6)):
            monitor.update(i+1,t,0.,0.,0.,0.,0.,0.)
        self.assertFalse(monitor.stopped(10.,10.61))
        monitor = self.samples()
        monitor.update(8,10.61,0.,0.,0.,float('nan'),0.,0.)
        self.assertFalse(monitor.stopped(10.,10.62))

    def test_recent_braking_sample_cannot_clear_view_precheck_early(self):
        monitor = StopMonitor()
        monitor.update(1,9.98,0.,0.,0.,.05,0.,0.)
        for i in range(31):
            monitor.update(i+2,10+i/50,0.,0.,0.,0.,0.,0.)
        self.assertFalse(monitor.stopped(0.,10.60))
        self.assertFalse(monitor.stopped(10.,10.60))
        for i in range(31,35):
            monitor.update(i+2,10+i/50,0.,0.,0.,0.,0.,0.)
        self.assertTrue(monitor.stopped(10.,10.68))
        self.assertTrue(monitor.stopped(0.,10.68))

    def test_history_does_not_replace_fresh_evidence_after_request(self):
        monitor = self.samples()
        self.assertTrue(monitor.stopped(0.,10.61))
        self.assertFalse(monitor.stopped(10.25,10.61))
        monitor.command(10.59,.02,0.,0.)
        self.assertFalse(monitor.stopped(10.,10.61))

    def test_request_window_still_rejects_drift_inside_history_envelope(self):
        monitor = StopMonitor()
        for i,x in enumerate([0.,-.009,0.,0.,0.,0.,.009]):
            monitor.update(i+1,10+i*.1,x,0.,0.,0.,0.,0.)
        self.assertTrue(monitor.stopped(0.,10.61))
        self.assertFalse(monitor.stopped(10.1,10.61))
