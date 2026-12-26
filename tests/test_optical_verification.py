"""Boundary cases for independent optical checks, using small synthetic datasets."""

import math

import pytest

from conjecture_solver import zemax_oracles as optics


@pytest.mark.parametrize("field", ["sequential_rt", "mueller_matrices", "stokes_vectors"])
def test_empty_optical_measurement_does_not_verify(field):
    result = optics.verify_zemax_job_results({"energy_polarization_verification": {field: []}})
    assert result["passed"] is False
    assert result["checks"] == {"energy_and_polarization": False}


def test_missing_readback_pair_cannot_establish_a_match():
    assert not optics.check_parameter_readback([])["passed"]
    record = {"surface": 1, "field": "thickness"}
    for incomplete in [
        record,
        dict(record, requested=None, actual=None),
        dict(record, requested=0),
    ]:
        result = optics.verify_zemax_job_results({"parameter_readback": [incomplete]})
        assert not result["passed"]
        assert result["reports"]["parameter_readback"]["mismatches"]
    assert optics.check_parameter_readback([dict(record, requested=0, actual=0)])["passed"]


def test_mtf_checks_all_dc_values_and_both_finite_reference_curves():
    def curve(freqs, samples, **reference):
        return optics.check_mtf_diffraction_bounds(
            freqs, samples, samples, f_number=4, wavelength_um=0.55, **reference
        )

    for samples in ([1, 0.25, 0.3], [0.25, 1, 0.3]):
        outcome = curve([0, 0, 20], samples)
        assert outcome["dc_error"] == 0.75
        assert not outcome["passed"] and not outcome["checks"]["dc_unity"]
    assert curve([0, 0, 20], [1, 1, 0.3])["passed"]
    for channel, other in (("tangential", "sagittal"), ("sagittal", "tangential")):
        for value in (None, [1, math.nan], [1, math.inf]):
            result = curve(
                [0, 20],
                [1, 0.3],
                **{f"huygens_{channel}": value, f"huygens_{other}": [1, 0.3]},
            )
            assert result["max_huygens_diff"] is None
            assert not result["passed"] and not result["checks"]["huygens_consistent"]


def test_shot_noise_includes_largest_sample_independent_of_order():
    def check(samples):
        return optics.check_energy_and_polarization(
            nsc_flux={"source_flux": 10, "detector_flux": 9, "samples": samples}
        )

    first = {"n_rays": 10000, "std": 0.04}
    second = {"n_rays": 40000, "std": 0.02}
    last = {"n_rays": 160000, "std": 0.01}
    assert check([last, first, second])["passed"]
    bad = dict(last, std=0.2)
    for samples in ([first, second, bad], [bad, second, first]):
        report = check(samples)
        assert not report["passed"]
        assert report["details"]["nsc_flux"]["shot_noise"]["relative_scaling"] == 20.0
    assert not check([first])["passed"]
    assert not check([first, {"n_rays": -1, "std": 0.001}])["passed"]


@pytest.mark.parametrize("pol", ["s", "p"])
def test_finite_film_transfer_at_substrate_and_internal_critical_angle(pol):
    critical = math.asin(1 / 1.5)

    def film(layers, substrate, shift=0.0):
        return optics.abeles_thin_film_rt(
            layers, 1.5, substrate, 550, theta_i_rad=critical + shift, polarization=pol
        )

    rs, rp, ts, tp = optics.fresnel_coefficients(1.5, 1.0, critical)
    r, t = (rs, ts) if pol == "s" else (rp, tp)
    boundary = film([], 1.0)
    assert boundary["r"] == pytest.approx(r)
    assert boundary["t"] == pytest.approx(t)
    assert boundary["R"] == pytest.approx(1)
    assert boundary["T"] == pytest.approx(0)
    # At a grazing internal layer the field matrix has a finite, nontrivial limit.
    layers = [(1.0, 110.0)]
    internal = film(layers, 1.4)
    assert 0 < internal["R"] < 1
    assert internal["R"] + internal["T"] == pytest.approx(1, abs=1e-12)
    for shift in (-1e-9, 1e-9):
        neighbor = film(layers, 1.4, shift)
        assert neighbor["r"] == pytest.approx(internal["r"], abs=1e-7)
        assert neighbor["t"] == pytest.approx(internal["t"], abs=1e-7)
