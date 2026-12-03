from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field


class GraphBuildRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    background: bool = Field(
        True, description="Run as a job (job_id; GET /api/v1/projects/{id}/jobs/{job_id}). "
                          "false: extract before answering (small projects).")
    rebuild: bool = Field(
        False, description="Clear the graph first and extract every chunk again (after "
                           "changing the extractor or entity types). Default: only the chunks "
                           "not extracted yet (new or re-processed documents).")


class GraphBuildResponse(BaseModel):
    project_id: int
    processing: str = Field(description="background (job_id) or inline (result).")
    job_id: Optional[int] = None
    result: Optional[Dict[str, Any]] = None


class GraphStatusResponse(BaseModel):
    project_id: int
    settings: Dict[str, Any]
    entities: int
    relations: int
    mentions: int
    extracted_chunks: int
    pending_chunks: int = Field(description="Chunks of indexed documents not extracted yet.")


class EntityRef(BaseModel):
    entity_id: int
    name: str
    type: Optional[str] = None


class EntitySummary(EntityRef):
    mentions: int = Field(description="Chunks naming it (that the caller may see).")
    documents: int


class EntityListResponse(BaseModel):
    entities: List[EntitySummary]
    total: int
    page: int
    page_size: int


class EntityMention(BaseModel):
    chunk_id: int
    document_id: int
    file_name: str
    chunk_index: int
    description: Optional[str] = Field(None, description="What the chunk says about it.")


class RelatedEntity(EntityRef):
    weight: float
    count: int = Field(description="Relations stated between the two.")
    relations: List[str]


class EntityResponse(EntitySummary):
    mentioned_in: List[EntityMention]
    related: List[RelatedEntity]


class RelationResponse(BaseModel):
    relation_id: int
    source: Optional[EntityRef] = None
    target: Optional[EntityRef] = None
    relation: Optional[str] = Field(None, description="None for co-occurrence (rules).")
    description: Optional[str] = None
    weight: float
    chunk_id: int
    document_id: int


class RelationListResponse(BaseModel):
    relations: List[RelationResponse]
    total: int
    page: int
    page_size: int


class SubgraphNode(EntityRef):
    hop: int


class SubgraphEdge(BaseModel):
    source: int
    target: int
    weight: float


class SubgraphResponse(BaseModel):
    entity_id: int
    nodes: List[SubgraphNode]
    edges: List[SubgraphEdge]
