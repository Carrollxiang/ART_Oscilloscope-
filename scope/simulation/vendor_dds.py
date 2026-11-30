"""Native lab adapter using the user's DDSControl ControlHub, no Web/LabVIEW."""

import json
import math
import threading

import rpyc
from devices.generators.adiclockevals.control_service.device_manager import FakeDeviceManager
from devices.generators.adiclockevals.control_service.hub import ControlHub
from devices.generators.adiclockevals.control_service.rpyc_service import AD9910RPyCService
from rpyc.utils.server import ThreadedServer

from .plant import OpticalPlant


class VendorDds:
    def __init__(self, *, hub=None, api=None):
        if (hub is None) != (api is None):
            raise ValueError("hub and api must be supplied together")
        self._owns_hub = hub is None
        self.hub = ControlHub(FakeDeviceManager()) if hub is None else hub
        if self._owns_hub:
            self.hub.start()
        self.api = AD9910RPyCService(self.hub) if api is None else api
        self.plant = OpticalPlant()
        self.plant.set_gate(False)
        self.lock = threading.RLock()
        owner = self

        class Service(rpyc.Service):
            def exposed_get_ad9910_service(self):
                return self

            def exposed_set_frequency(self, device, profile, value):
                with owner.lock:
                    return owner.api.set_frequency(device, profile, value)

            def exposed_set_amplitude(self, device, profile, value):
                with owner.lock:
                    return owner.api.set_amplitude(device, profile, value)

            def exposed_adjust_amplitude(self, device, profile, delta):
                with owner.lock:
                    return owner.api.adjust_amplitude(device, profile, delta)

            def exposed_set_gate(self, device, profile, opened):
                with owner.lock:
                    return owner.plant.set_gate(opened)

            def exposed_run_pulse(self, device, profile, duration):
                with owner.lock:
                    owner.sample()
                    return owner.plant.run_pulse(duration)

            def exposed_sample_json(self):
                with owner.lock:
                    return json.dumps(owner.sample())

            def exposed_state_json(self):
                return json.dumps(owner.hub.get_state_snapshot())

            def exposed_update_json(self, device, payload):
                with owner.lock:
                    return json.dumps(owner.api.update_parameters(device, json.loads(payload)))

        self.server = ThreadedServer(
            Service, hostname="127.0.0.1", port=0, protocol_config={"allow_pickle": False}
        )
        self.thread = threading.Thread(target=self.server.start, daemon=True)
        self.thread.start()
        self.port = self.server.port

    def sample(self):
        snap = self.hub.get_state_snapshot()
        p = snap["devices"]["0443"]["profiles"][0]
        # DDSControl's public frequency unit is MHz; the optical model uses Hz.
        if self.plant.frequency_hz != p["freq"] * 1e6 and 60 <= p["freq"] <= 100:
            self.plant.set_frequency(p["freq"] * 1e6)
        amp = min(p["amp"], math.sqrt(0.2))
        if self.plant.amplitude != amp:
            self.plant.set_amplitude(amp)
        data = self.plant.snapshot()
        data["peak_mw"] = self.plant.capacity() * (amp / math.sqrt(0.2)) ** 2
        data["revision"] = snap["revision"]
        return data

    def close(self):
        self.server.close()
        self.thread.join(timeout=2)
        if self._owns_hub:
            self.hub.stop()
