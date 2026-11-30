"""Run the original ART window against a local simulated DDS, without a DDS UI."""

import json
import logging
import sys
from pathlib import Path

from PyQt6.QtWidgets import QApplication

from scope.main import ScopeApp
from scope.simulation.vendor_dds import VendorDds
from scope.simulation.web_dds import connect_fake_web_dds


def main():
    logging.getLogger().setLevel(logging.WARNING)
    use_web_dds = "--web-dds" in sys.argv
    app = QApplication([arg for arg in sys.argv if arg != "--web-dds"])
    # Only use this option with a DDSControl service explicitly launched in fake mode.
    vendor = connect_fake_web_dds(18867, 18868) if use_web_dds else VendorDds()
    scope = None
    try:
        scope = ScopeApp(mock=True, simulation_dds_port=vendor.port)
        scope.start()
        if use_web_dds:
            scope.main_win.setWindowTitle("Digital Oscilloscope — ART / DDS 网页联动仿真")
        Path('.venv/art-only-session.json').write_text(
            json.dumps({'mode': 'web-dds-simulation' if use_web_dds else 'art-only-simulation', 'art_port': scope._power_runtime.port,
                        'dds_port': vendor.port}), encoding='utf-8'
        )
        app.exec()
    finally:
        if scope is not None:
            scope.stop()
        vendor.close()


if __name__ == '__main__':
    main()
