import json
from pathlib import Path

from itops_agent.models import KnowledgeDocument

MAPPING = Path(__file__).resolve().parents[1] / "infra" / "opensearch" / "index-mapping.json"


def test_model_and_index_mapping_have_the_same_fields():
    props = set(json.loads(MAPPING.read_text())["mappings"]["properties"])
    assert props == set(KnowledgeDocument.model_fields)


def test_embedding_dimension_matches_default_settings():
    from itops_agent.config import Settings

    dims = json.loads(MAPPING.read_text())["mappings"]["properties"]["embedding"]["dimension"]
    assert dims == Settings(_env_file=None).embedding_dimensions
