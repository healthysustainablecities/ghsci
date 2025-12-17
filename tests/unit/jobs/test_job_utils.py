from ghsci.api.models import LayerSource
from ghsci.api.utils.job_utils import compute_job_param_hash


def _basic_layers():
    return {
        "population": LayerSource(
            source_type="service",
            service_url="ghspop",
            config={"resolution": "3ss"},
        )
    }


def test_compute_job_param_hash_includes_context_when_provided():
    indicator_id = "population_per_sqkm"
    parameters = {"behavior": "success"}
    layers = _basic_layers()

    no_context_hash = compute_job_param_hash(indicator_id, parameters, layers)
    context = {"region": {"name": "test", "bounds": [0, 0, 1, 1]}, "crs": "EPSG:4326"}
    context_hash = compute_job_param_hash(
        indicator_id, parameters, layers, context=context
    )

    assert context_hash != no_context_hash

    same_context_hash = compute_job_param_hash(
        indicator_id, parameters, layers, context=context
    )
    assert same_context_hash == context_hash
