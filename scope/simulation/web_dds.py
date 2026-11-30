"""Bridge ART's virtual optical plant to a local DDSControl fake service.

This adapter does not add or change methods in DDSControl. The web service must
be started separately in fake mode and must not be replaced by a hardware service.
"""

import json
from urllib.request import urlopen

import rpyc

from .vendor_dds import VendorDds


class WebSnapshot:
    def __init__(self, port):
        self.url = f"http://127.0.0.1:{port}/api/state"

    def get_state_snapshot(self):
        with urlopen(self.url, timeout=2) as response:
            return json.load(response)


class RemoteApi:
    def __init__(self, port):
        self.port = port

    def _call(self, method, *args):
        with rpyc.connect("127.0.0.1", self.port, config={"sync_request_timeout": 2}) as conn:
            return getattr(conn.root.get_ad9910_service(), method)(*args)

    def set_frequency(self, device, profile, value):
        return self._call("set_frequency", device, profile, value)

    def set_amplitude(self, device, profile, value):
        return self._call("set_amplitude", device, profile, value)

    def adjust_amplitude(self, device, profile, value):
        return self._call("adjust_amplitude", device, profile, value)

    def update_parameters(self, device, updates):
        from rpyc.utils.classic import obtain

        with rpyc.connect("127.0.0.1", self.port, config={"sync_request_timeout": 2}) as conn:
            return obtain(conn.root.get_ad9910_service().update_parameters(device, updates))


def connect_fake_web_dds(web_port, rpyc_port):
    """Use only a known local fake service launched for this simulation."""
    hub = WebSnapshot(web_port)
    state = hub.get_state_snapshot()
    if state.get("status") != "ready" or "0443" not in state.get("devices", {}):
        raise RuntimeError("DDS 模拟服务未就绪或缺少设备 0443")
    return VendorDds(hub=hub, api=RemoteApi(rpyc_port))
