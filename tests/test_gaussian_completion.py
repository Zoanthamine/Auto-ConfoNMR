"""Gaussian optimization-completion regressions; no quantum jobs are run."""
import pytest

import nmrflow as nf
from test_nmrflow import gaussian


GEOMETRY = [['C', 0.0, 0.0, 0.0], ['H', 0.0, 0.0, 1.0]]
NEGLIGIBLE_COMPLETION = 'Optimization completed on the basis of negligible forces.'


def _log(tmp_path, completion='Optimization completed.', normal=True, error=False):
    text = gaussian(GEOMETRY, stage='opt', energy=-40.0)
    text = text.replace('Optimization completed.', completion)
    if not normal:
        text = text.replace('Normal termination of Gaussian 16', 'Gaussian stopped')
    if error:
        text += 'Error termination via Lnk1e'
    path = tmp_path / 'optimization.log'
    path.write_text(text)
    return path


def test_negligible_force_completion_is_accepted(tmp_path):
    result = nf.gaussian_read(_log(tmp_path, NEGLIGIBLE_COMPLETION), 'opt')
    assert result['energy'] == -40.0
    assert result['geometry'] == GEOMETRY


def test_standard_completion_is_accepted(tmp_path):
    result = nf.gaussian_read(_log(tmp_path), 'opt')
    assert result['energy'] == -40.0
    assert result['geometry'] == GEOMETRY


def test_normal_termination_without_convergence_is_rejected(tmp_path):
    with pytest.raises(ValueError, match='optimization not converged'):
        nf.gaussian_read(_log(tmp_path, 'Optimization stopped.'), 'opt')


@pytest.mark.parametrize('completion', ['Optimization completed.', NEGLIGIBLE_COMPLETION])
def test_error_termination_is_rejected_even_with_completion(tmp_path, completion):
    with pytest.raises(ValueError, match='did not terminate normally'):
        nf.gaussian_read(_log(tmp_path, completion, error=True), 'opt')


@pytest.mark.parametrize('completion', ['Optimization completed.', NEGLIGIBLE_COMPLETION])
def test_completion_without_normal_termination_is_rejected(tmp_path, completion):
    with pytest.raises(ValueError, match='did not terminate normally'):
        nf.gaussian_read(_log(tmp_path, completion, normal=False), 'opt')


def test_completion_does_not_bypass_energy_validation(tmp_path):
    path = _log(tmp_path, NEGLIGIBLE_COMPLETION)
    path.write_text(path.read_text().replace('SCF Done:', 'No SCF result:'))
    with pytest.raises(ValueError, match='missing SCF energy'):
        nf.gaussian_read(path, 'opt')


def test_completion_does_not_bypass_geometry_validation(tmp_path):
    path = _log(tmp_path, NEGLIGIBLE_COMPLETION)
    path.write_text(path.read_text().replace('Standard orientation:', 'No orientation:'))
    with pytest.raises(ValueError, match='missing atomic geometry'):
        nf.gaussian_read(path, 'opt')
