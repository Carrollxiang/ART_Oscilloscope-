import numpy as np
import pytest

from scope.simulation.rydberg import RydbergModel, make_rabi_plan, validate_rabi_job


@pytest.mark.parametrize("changes", [dict(policy="closed_loop"), dict(pulse_us=[0.1, 0.1]),
    dict(pulse_us=[0, float("nan")]), dict(atoms_per_point=True), dict(groups=[]), dict(seed=-1)])
def test_reject_invalid_job(changes):
    job = make_rabi_plan()
    job.update(changes)
    with pytest.raises(ValueError):
        validate_rabi_job(job)


def test_nominal_power_mapping_is_blue_only_and_job_is_copied():
    job = make_rabi_plan(dict(rabi_mhz=[2.5, 5]))
    assert [g["prepare"]["power_mw"] for g in job["groups"]] == [0.3, 1.2]
    normalized = validate_rabi_job(job)
    normalized["groups"][0]["prepare"]["power_mw"] = 8
    assert job["groups"][0]["prepare"]["power_mw"] == 0.3


def test_model_has_zero_time_limit_oscillations_and_reproducible_counting():
    model = RydbergModel()
    assert model.excitation(0, 1.2, 80e6) < 1e-12
    curves = []
    for group in make_rabi_plan()["groups"]:
        prep = group["prepare"]
        curve = [model.excitation(t, prep["power_mw"], prep["frequency_hz"]) for t in np.linspace(0, 0.8, 101)]
        assert all(0 <= p <= 1 for p in curve)
        assert max(curve)-min(curve) > 0.5
        curves.append(curve)
    assert np.max(np.abs(np.array(curves[0])-curves[-1])) > 0.3
    assert RydbergModel(8).acquire(0.1, 1.2, 80e6, 500) == RydbergModel(8).acquire(0.1, 1.2, 80e6, 500)
