"""The reclaim drops only an index with an Onyx index name."""

import pytest

from onyx.document_index.interfaces import TenantState
from onyx.document_index.opensearch import index_reclaim
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA

_SINGLE_TENANT = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)


@pytest.mark.parametrize(
    "index_name",
    [
        "danswer_chunk_*",
        "danswer_chunk_a,other",
        "danswer_chunk_",
        "_all",
        "*",
        "other_index",
        "Danswer_chunk_upper",
        "danswer_chunk_a/../other",
    ],
)
def test_reclaim_refuses_other_names(
    index_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_client(*_a: object, **_k: object) -> None:
        raise AssertionError("the reclaim reached OpenSearch")

    monkeypatch.setattr(index_reclaim, "OpenSearchIndexClient", no_client)
    with pytest.raises(ValueError, match="not the name of an Onyx index"):
        index_reclaim.reclaim_index_data(index_name, _SINGLE_TENANT)


@pytest.mark.parametrize(
    "index_name",
    [
        "danswer_chunk_nomic_ai_nomic_embed_text_v1",
        "danswer_chunk_nomic_ai_nomic_embed_text_v1__danswer_alt_index",
    ],
)
def test_reclaim_takes_onyx_names(
    index_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    class GoneIndex:
        def __init__(self, index_name: str) -> None:
            self.index_name = index_name

        def __enter__(self) -> "GoneIndex":
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def index_exists(self) -> bool:
            return False

    monkeypatch.setattr(index_reclaim, "OpenSearchIndexClient", GoneIndex)
    outcome = index_reclaim.reclaim_index_data(index_name, _SINGLE_TENANT)
    assert outcome == index_reclaim.ReclaimOutcome.COMPLETE
