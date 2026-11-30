"""Dedicated virtual DDS process with the repository's legacy RPyC interface."""
import json
import threading

import rpyc
from rpyc.utils.server import ThreadedServer

from .plant import OpticalPlant


def serve(ready, stop):
    plant = OpticalPlant()
    lock = threading.Lock()

    class Service(rpyc.Service):
        def exposed_ping(self):
            return "virtual-dds"

        def exposed_get_ad9910_service(self):
            return self

        @staticmethod
        def check(device_id, profile):
            if device_id != 0x443 or profile != 0:
                raise ValueError("virtual device is 0x0443, profile 0")

        def exposed_set_frequency(self, device_id, profile, value):
            self.check(device_id, profile)
            with lock:
                return plant.set_frequency(value)

        def exposed_set_amplitude(self, device_id, profile, value):
            self.check(device_id, profile)
            with lock:
                return plant.set_amplitude(value)

        def exposed_adjust_amplitude(self, device_id, profile, delta):
            self.check(device_id, profile)
            with lock:
                return plant.adjust_amplitude(delta)

        def exposed_sample_json(self):
            with lock:
                return json.dumps(plant.sample())

        def exposed_set_transmission(self, value):
            with lock:
                plant.set_transmission(value)
                return True

        def exposed_set_gate(self, device_id, profile, opened):
            self.check(device_id, profile)
            with lock:
                return plant.set_gate(opened)

        def exposed_run_pulse(self, device_id, profile, pulse_us):
            self.check(device_id, profile)
            with lock:
                return plant.run_pulse(pulse_us)

    server = ThreadedServer(Service, hostname="127.0.0.1", port=0,
                            protocol_config={"allow_pickle": False})
    thread = threading.Thread(target=server.start, daemon=True)
    thread.start()
    ready.send(server.port)
    ready.close()
    try:
        stop.wait()
    finally:
        server.close()
        thread.join(timeout=2)
