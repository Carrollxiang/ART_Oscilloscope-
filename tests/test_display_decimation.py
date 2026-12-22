"""显示抽取的独立手工算例：极值保留、非有限 None、长度上限与输入不变。"""

import math

import numpy as np
import pytest

from scope.web import decimate_extrema


def test_manual_narrow_spikes_and_global_extrema_are_preserved_in_position_order():
    n = 1000
    values = [0.0] * n
    values[137] = 9.5   # 窄正尖峰
    values[512] = -8.5  # 窄负尖峰
    values[700] = 4.0
    values[701] = -3.0
    original = list(values)

    indices, samples = decimate_extrema(values, 60)

    assert 0 < len(indices) <= 60
    assert len(indices) == len(samples)
    assert indices == sorted(set(indices))
    assert all(type(i) is int and 0 <= i < n for i in indices)
    assert values == original
    assert max(samples) == 9.5 and min(samples) == -8.5
    assert 137 in indices and samples[indices.index(137)] == 9.5
    assert 512 in indices and samples[indices.index(512)] == -8.5
    # 位置顺序保持：索引升序即原时间顺序，不重排数据。
    assert samples == [values[i] for i in indices]


def test_full_retention_marks_every_nonfinite_sample_as_none():
    values = [1.0, float("nan"), 2.0, float("inf"), -float("inf"), 3.0]
    original = list(values)

    indices, samples = decimate_extrema(values, 10)

    assert indices == list(range(6))
    assert samples == [1.0, None, 2.0, None, None, 3.0]
    assert all(value is None or math.isfinite(value) for value in samples)
    assert values == original


def test_large_input_keeps_nonfinite_buckets_as_none_and_never_zero_fills():
    n = 600
    values = [0.0] * n
    for index in range(200, 225):
        values[index] = float("nan")
    values[350] = float("inf")
    values[420] = -float("inf")

    indices, samples = decimate_extrema(values, 30)

    assert 0 < len(indices) <= 30
    assert len(indices) == len(samples)
    assert indices == sorted(set(indices))
    assert any(value is None for value in samples)
    assert all(value is None or math.isfinite(value) for value in samples)
    for index, value in zip(indices, samples):
        source = values[index]
        if not math.isfinite(source):
            assert value is None
        else:
            assert value == source
    assert values[0] == 0.0 and values[199] == 0.0  # 输入未被改写


@pytest.mark.parametrize("length,cap,expected_len", [
    (7, 50, 7), (7, 7, 7), (1000, 50, None), (1000, 3, None),
    (5000, 100, None), (4321, 51, None),
])
def test_output_is_bounded_by_budget_and_keeps_order(length, cap, expected_len):
    values = [float(i % 17) - 8.0 for i in range(length)]
    indices, samples = decimate_extrema(values, cap)

    assert len(indices) == len(samples)
    assert len(indices) <= cap
    assert indices == sorted(set(indices))
    if expected_len is not None:
        assert len(indices) == expected_len
    if length <= cap:
        assert indices == list(range(length))
    assert samples == [values[i] for i in indices]


def test_numpy_input_is_supported_and_not_mutated():
    values = np.linspace(-3.0, 5.0, 800, dtype=np.float64)
    values[333] = 42.0
    values[444] = -42.0
    before = values.copy()

    indices, samples = decimate_extrema(values, 48)

    assert len(indices) <= 48 and len(indices) == len(samples)
    assert any(sample == 42.0 for sample in samples)
    assert any(sample == -42.0 for sample in samples)
    assert np.array_equal(values, before)


@pytest.mark.parametrize("values,cap", [
    ([], 10), ([], 0), ([1.0, 2.0, 3.0], 0), ([1.0, 2.0, 3.0], -5),
])
def test_empty_input_or_nonpositive_budget_returns_empty_pair(values, cap):
    assert decimate_extrema(values, cap) == ([], [])
