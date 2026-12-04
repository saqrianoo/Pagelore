"""The project knowledge graph: settings live on the project (PATCH
``/projects/{id}`` ``graph``); these build it and browse it. Browsing shows
only what the caller may see: an entity exists for it through the chunks of
documents it may see."""
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, Path, Query, Response, status
from starlette.concurrency import run_in_threadpool

from controllers import AccessController, GraphController, JobController
from stores.graph.extraction import normalize_name
from .auth import Authorize, CurrentPrincipal, deny_user_keys
from .dependencies import get_access_controller, get_graph_controller, get_job_controller
from .errors import ingestion_http_errors
from .projects import AsGroups, AsUser, Page, PageSize, READ_AS
from .schemas.graph import (EntityListResponse, EntityResponse, GraphBuildRequest,
                            GraphBuildResponse, GraphStatusResponse, RelationListResponse,
                            SubgraphResponse)

graph_router = APIRouter(
    prefix="/api/v1/projects/{project_id}/graph",
    tags=["api_v1", "graph"],
    dependencies=[Depends(Authorize())],
)

Graph = Annotated[GraphController, Depends(get_graph_controller)]
Jobs = Annotated[JobController, Depends(get_job_controller)]
Permissions = Annotated[AccessController, Depends(get_access_controller)]
ProjectId = Annotated[int, Path(ge=1)]
EntityId = Annotated[int, Path(ge=1)]

PROJECT_NOT_FOUND = {404: {"description": "Project not found."}}
ENTITY_NOT_FOUND = {404: {"description": "Project or entity not found (or not visible)."}}
USER_KEY = {403: {"description": "A key bound to a user can't use this endpoint."}}


@graph_router.get("", response_model=GraphStatusResponse,
                  responses={**PROJECT_NOT_FOUND, **READ_AS})
async def graph_status(project_id: ProjectId, graph: Graph, permissions: Permissions,
                       principal: CurrentPrincipal,
                       as_user: AsUser = None, as_groups: AsGroups = None):
    """The graph settings, its size and the chunks not extracted yet,
    counted over the documents the caller (or ``user``) may see."""
    with ingestion_http_errors("Graph status"):
        viewer = await permissions.viewer(principal, as_user, as_groups)
        return await run_in_threadpool(graph.status, project_id,
                                       viewer.principals if viewer else None)


@graph_router.post("/build", response_model=GraphBuildResponse,
                   status_code=status.HTTP_202_ACCEPTED,
                   dependencies=[Depends(deny_user_keys)],
                   responses={**PROJECT_NOT_FOUND, **USER_KEY,
                              409: {"description": "The graph is not enabled, the llm extractor "
                                                   "has no LLM, or a build is queued or "
                                                   "running."}})
async def build_graph(project_id: ProjectId, request: GraphBuildRequest, graph: Graph,
                      jobs: Jobs, response: Response):
    """Extract the entities and relations of the chunks not extracted yet
    (all of them with ``rebuild``). Run it after adding documents, unless
    the graph's ``auto_build`` queues it. Re-processed or deleted documents
    drop their part of the graph at once."""
    with ingestion_http_errors("Build graph"):
        await run_in_threadpool(graph.check_build, project_id, not request.background)
        if request.background:
            job = await run_in_threadpool(jobs.enqueue_graph_build, project_id,
                                          request.rebuild)
            return {"project_id": project_id, "processing": "background",
                    "job_id": job.job_id}
        result = await run_in_threadpool(graph.build, project_id, request.rebuild)
    result.pop("stopped", None)
    response.status_code = status.HTTP_200_OK
    return {"project_id": project_id, "processing": "inline", "result": result}


@graph_router.delete("", status_code=status.HTTP_204_NO_CONTENT,
                     dependencies=[Depends(deny_user_keys)],
                     responses={**PROJECT_NOT_FOUND, **USER_KEY})
async def delete_graph(project_id: ProjectId, graph: Graph):
    """Delete the project's graph (the settings stay; build to extract it
    again)."""
    with ingestion_http_errors("Delete graph"):
        await run_in_threadpool(graph.clear, project_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@graph_router.get("/entities", response_model=EntityListResponse,
                  responses={**PROJECT_NOT_FOUND, **READ_AS})
async def list_entities(
    project_id: ProjectId, graph: Graph, permissions: Permissions,
    principal: CurrentPrincipal,
    q: Annotated[Optional[str], Query(max_length=256,
                                      description="Part of the name (any case).")] = None,
    type: Annotated[Optional[str], Query(max_length=64)] = None,
    page: Page = 1, page_size: PageSize = 50,
    as_user: AsUser = None, as_groups: AsGroups = None,
):
    """The entities, most mentioned first."""
    with ingestion_http_errors("List entities"):
        viewer = await permissions.viewer(principal, as_user, as_groups)
        items, total = await run_in_threadpool(
            graph.list_entities, project_id, viewer.principals if viewer else None,
            search=normalize_name(q) if q else None, entity_type=type,
            page=page, page_size=page_size)
    return {"entities": items, "total": total, "page": page, "page_size": page_size}


@graph_router.get("/entities/{entity_id}", response_model=EntityResponse,
                  responses={**ENTITY_NOT_FOUND, **READ_AS})
async def get_entity(project_id: ProjectId, entity_id: EntityId, graph: Graph,
                     permissions: Permissions, principal: CurrentPrincipal,
                     limit: Annotated[int, Query(ge=1, le=200)] = 50,
                     as_user: AsUser = None, as_groups: AsGroups = None):
    """An entity: the chunks naming it (what each says about it) and the
    entities related to it, strongest first."""
    with ingestion_http_errors("Get entity"):
        viewer = await permissions.viewer(principal, as_user, as_groups)
        return await run_in_threadpool(graph.get_entity, project_id, entity_id,
                                       viewer.principals if viewer else None, limit)


@graph_router.get("/entities/{entity_id}/subgraph", response_model=SubgraphResponse,
                  responses={**ENTITY_NOT_FOUND, **READ_AS})
async def get_subgraph(project_id: ProjectId, entity_id: EntityId, graph: Graph,
                       permissions: Permissions, principal: CurrentPrincipal,
                       hops: Annotated[int, Query(ge=1, le=2)] = 1,
                       limit: Annotated[int, Query(ge=2, le=200)] = 50,
                       as_user: AsUser = None, as_groups: AsGroups = None):
    """The entity's neighbourhood (to draw it): the entities up to
    ``hops`` relations away (at most ``limit``) and the relations among
    them."""
    with ingestion_http_errors("Get subgraph"):
        viewer = await permissions.viewer(principal, as_user, as_groups)
        return await run_in_threadpool(graph.subgraph, project_id, entity_id,
                                       viewer.principals if viewer else None, hops, limit)


@graph_router.get("/relations", response_model=RelationListResponse,
                  responses={**PROJECT_NOT_FOUND, **READ_AS})
async def list_relations(
    project_id: ProjectId, graph: Graph, permissions: Permissions,
    principal: CurrentPrincipal,
    entity_id: Annotated[Optional[int], Query(ge=1)] = None,
    document_id: Annotated[Optional[int], Query(ge=1)] = None,
    page: Page = 1, page_size: PageSize = 50,
    as_user: AsUser = None, as_groups: AsGroups = None,
):
    """The relations the chunks state, newest first; of one entity or one
    document."""
    with ingestion_http_errors("List relations"):
        viewer = await permissions.viewer(principal, as_user, as_groups)
        items, total = await run_in_threadpool(
            graph.list_relations, project_id, viewer.principals if viewer else None,
            entity_id=entity_id, document_id=document_id, page=page, page_size=page_size)
    return {"relations": items, "total": total, "page": page, "page_size": page_size}
