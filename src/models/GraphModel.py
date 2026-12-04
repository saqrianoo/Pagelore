from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy import delete, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from .BaseDataModel import BaseDataModel
from .DocumentModel import visible_to
from .db_schemes import (DataChunk, Document, GraphChunk, GraphEntity, GraphMention,
                         GraphRelation)
from .enums import DocumentStatusEnum
from stores.graph.extraction import MAX_NAME_VARIANTS, Extraction, name_runs, variant_keys


def _visible(principals: Optional[Sequence[str]]) -> list:
    """Conditions on ``Document``: indexed, and visible to ``principals``
    (None: unrestricted)."""
    conditions = [Document.status == DocumentStatusEnum.INDEXED.value]
    condition = visible_to(principals)
    if condition is not None:
        conditions.append(condition)
    return conditions


class GraphModel(BaseDataModel):
    """The project knowledge graph tables (``graph_*``). Every read for API
    callers goes through the documents a caller may see: an entity exists
    for it only through a mention in a visible, indexed document.
    Synchronous; controllers call it from the threadpool."""

    def __init__(self, db_client: object):
        super().__init__(db_client=db_client)
        self.db_client = db_client

    @classmethod
    def create_instance(cls, db_client: object):
        return cls(db_client)

    # ------------------------- building -------------------------

    def pending_chunks(self, project_id: int, limit: int, after_chunk_id: int = 0
                       ) -> List[Tuple[DataChunk, str]]:
        """Chunks of indexed documents not extracted yet (by chunk_id,
        after ``after_chunk_id``), with their document's file name."""
        with self.db_client() as session:
            rows = session.execute(
                select(DataChunk, Document.file_name)
                .join(Document, Document.document_id == DataChunk.document_id)
                .where(DataChunk.project_id == project_id,
                       DataChunk.chunk_id > after_chunk_id,
                       Document.status == DocumentStatusEnum.INDEXED.value,
                       ~exists().where(GraphChunk.chunk_id == DataChunk.chunk_id))
                .order_by(DataChunk.chunk_id).limit(limit)
            ).all()
        return [(chunk, file_name) for chunk, file_name in rows]

    def count_pending(self, project_id: int,
                      principals: Optional[Sequence[str]] = None) -> int:
        """Chunks of indexed documents (those ``principals`` may see) not
        extracted yet."""
        with self.db_client() as session:
            return session.execute(
                select(func.count()).select_from(DataChunk)
                .join(Document, Document.document_id == DataChunk.document_id)
                .where(DataChunk.project_id == project_id, *_visible(principals),
                       ~exists().where(GraphChunk.chunk_id == DataChunk.chunk_id))
            ).scalar_one()

    def save(self, project_id: int, extractor: str,
             items: Sequence[Tuple[DataChunk, Extraction]]) -> int:
        """Store each chunk's extraction, in one transaction with a
        savepoint per chunk: a chunk deleted meanwhile (re-processed, its
        document deleted) or already extracted (another build) is skipped.
        Returns how many chunks were stored."""
        stored = 0
        with self.db_client() as session:
            with session.begin():
                for chunk, extraction in items:
                    try:
                        with session.begin_nested():
                            if self._save_chunk(session, project_id, extractor, chunk,
                                                extraction):
                                stored += 1
                    except IntegrityError:
                        continue
        return stored

    def _save_chunk(self, session, project_id: int, extractor: str, chunk: DataChunk,
                    extraction: Extraction) -> bool:
        claimed = session.execute(
            insert(GraphChunk).values(
                chunk_id=chunk.chunk_id, project_id=project_id, document_id=chunk.document_id,
                extractor=extractor, entity_count=len(extraction.entities),
                relation_count=len(extraction.relations))
            .on_conflict_do_nothing(index_elements=[GraphChunk.chunk_id])
            .returning(GraphChunk.chunk_id)
        ).first()
        if claimed is None:
            return False
        if not extraction.entities:
            return True
        # Sorted, so concurrent builds lock entity rows in the same order.
        entities = sorted(extraction.entities, key=lambda e: e.key)
        statement = insert(GraphEntity).values([
            {"project_id": project_id, "name": self.strip_nul(e.name),
             "normalized_name": self.strip_nul(e.key), "entity_type": e.entity_type,
             "name_runs": name_runs(self.strip_nul(e.key))}
            for e in entities])
        statement = statement.on_conflict_do_update(
            constraint="uq_graph_entities_name",
            set_={"entity_type": func.coalesce(GraphEntity.entity_type,
                                               statement.excluded.entity_type)},
        ).returning(GraphEntity.entity_id, GraphEntity.normalized_name)
        ids = {key: entity_id for entity_id, key in session.execute(statement).all()}
        session.execute(insert(GraphMention).values([
            {"entity_id": ids[e.key], "chunk_id": chunk.chunk_id,
             "document_id": chunk.document_id, "project_id": project_id,
             "description": self.strip_nul(e.description)}
            for e in entities if e.key in ids]).on_conflict_do_nothing())
        relations = [r for r in extraction.relations if r.source in ids and r.target in ids]
        if relations:
            session.execute(insert(GraphRelation).values([
                {"project_id": project_id, "chunk_id": chunk.chunk_id,
                 "document_id": chunk.document_id, "source_entity_id": ids[r.source],
                 "target_entity_id": ids[r.target], "relation": self.strip_nul(r.relation),
                 "description": self.strip_nul(r.description), "weight": r.weight}
                for r in relations]))
        return True

    def delete_orphans(self, project_id: int) -> int:
        """Delete the project's entities no chunk mentions any more."""
        with self.db_client() as session:
            with session.begin():
                result = session.execute(
                    delete(GraphEntity).where(
                        GraphEntity.project_id == project_id,
                        ~exists().where(GraphMention.entity_id == GraphEntity.entity_id)))
        return result.rowcount or 0

    def clear(self, project_id: int) -> None:
        """Delete the project's graph (mentions and relations go with the
        entities)."""
        with self.db_client() as session:
            with session.begin():
                session.execute(delete(GraphChunk).where(GraphChunk.project_id == project_id))
                session.execute(delete(GraphEntity).where(GraphEntity.project_id == project_id))

    def counts(self, project_id: int,
               principals: Optional[Sequence[str]] = None) -> Dict[str, int]:
        """Totals over the project, or over the documents ``principals``
        may see (an entity counts when a visible chunk names it)."""
        with self.db_client() as session:
            if principals is None:
                def count(model, column):
                    return session.execute(select(func.count()).select_from(model)
                                           .where(column == project_id)).scalar_one()
                return {"entities": count(GraphEntity, GraphEntity.project_id),
                        "relations": count(GraphRelation, GraphRelation.project_id),
                        "mentions": count(GraphMention, GraphMention.project_id),
                        "extracted_chunks": count(GraphChunk, GraphChunk.project_id)}

            def visible(model, what):
                return session.execute(
                    select(what).select_from(model)
                    .join(Document, Document.document_id == model.document_id)
                    .where(model.project_id == project_id, *_visible(principals))
                ).scalar_one()
            return {"entities": visible(GraphMention,
                                        func.count(func.distinct(GraphMention.entity_id))),
                    "relations": visible(GraphRelation, func.count()),
                    "mentions": visible(GraphMention, func.count()),
                    "extracted_chunks": visible(GraphChunk, func.count())}

    def projects_with_graph(self, project_ids: Sequence[int]) -> List[int]:
        """Those of the projects that have extracted chunks."""
        with self.db_client() as session:
            return sorted(session.execute(
                select(GraphChunk.project_id).where(GraphChunk.project_id.in_(list(project_ids)))
                .distinct()).scalars().all())

    # ------------------------- browsing -------------------------

    def _visible_mentions(self, principals: Optional[Sequence[str]]):
        """``graph_mentions`` joined with the documents callers may see."""
        return (select(GraphMention)
                .join(Document, Document.document_id == GraphMention.document_id)
                .where(*_visible(principals)))

    def list_entities(self, project_id: int, principals: Optional[Sequence[str]] = None,
                      search: Optional[str] = None, entity_type: Optional[str] = None,
                      page: int = 1, page_size: int = 50) -> Tuple[List[dict], int]:
        """Entities with a visible mention, most mentioned first, with
        their visible mention and document counts."""
        mentions = func.count(GraphMention.chunk_id).label("mentions")
        documents = func.count(func.distinct(GraphMention.document_id)).label("documents")
        query = (select(GraphEntity.entity_id, GraphEntity.name, GraphEntity.entity_type,
                        mentions, documents)
                 .join(GraphMention, GraphMention.entity_id == GraphEntity.entity_id)
                 .join(Document, Document.document_id == GraphMention.document_id)
                 .where(GraphEntity.project_id == project_id, *_visible(principals))
                 .group_by(GraphEntity.entity_id))
        if search:
            pattern = "%" + search.replace("\\", "\\\\").replace("%", "\\%") \
                .replace("_", "\\_") + "%"
            query = query.where(GraphEntity.normalized_name.like(pattern, escape="\\"))
        if entity_type:
            query = query.where(GraphEntity.entity_type == entity_type)
        with self.db_client() as session:
            total = session.execute(select(func.count()).select_from(query.subquery())
                                    ).scalar_one()
            rows = session.execute(
                query.order_by(mentions.desc(), GraphEntity.name, GraphEntity.entity_id)
                .offset((page - 1) * page_size).limit(page_size)).all()
        return [{"entity_id": r.entity_id, "name": r.name, "type": r.entity_type,
                 "mentions": r.mentions, "documents": r.documents} for r in rows], total

    def get_entity(self, project_id: int, entity_id: int,
                   principals: Optional[Sequence[str]] = None, limit: int = 50
                   ) -> Optional[dict]:
        """The entity, its visible mentions (with what each chunk says
        about it) and the entities related to it in visible chunks; None
        when it has no visible mention."""
        with self.db_client() as session:
            entity = session.execute(
                select(GraphEntity).where(GraphEntity.project_id == project_id,
                                          GraphEntity.entity_id == entity_id)
            ).scalar_one_or_none()
            if entity is None:
                return None
            visible = _visible(principals)
            mention_rows = session.execute(
                select(GraphMention.chunk_id, GraphMention.document_id,
                       GraphMention.description, Document.file_name, DataChunk.chunk_index)
                .join(Document, Document.document_id == GraphMention.document_id)
                .join(DataChunk, DataChunk.chunk_id == GraphMention.chunk_id)
                .where(GraphMention.entity_id == entity_id, *visible)
                .order_by(GraphMention.document_id, DataChunk.chunk_index).limit(limit + 1)
            ).all()
            if not mention_rows:
                return None
            counts = session.execute(
                select(func.count(), func.count(func.distinct(GraphMention.document_id)))
                .select_from(GraphMention)
                .join(Document, Document.document_id == GraphMention.document_id)
                .where(GraphMention.entity_id == entity_id, *visible)).one()
            related = self._related(session, entity_id, principals, limit)
        return {
            "entity_id": entity.entity_id, "name": entity.name, "type": entity.entity_type,
            "mentions": counts[0], "documents": counts[1],
            "mentioned_in": [{"chunk_id": r.chunk_id, "document_id": r.document_id,
                              "file_name": r.file_name, "chunk_index": r.chunk_index,
                              "description": r.description} for r in mention_rows[:limit]],
            "related": related,
        }

    def _related(self, session, entity_id: int, principals: Optional[Sequence[str]],
                 limit: int) -> List[dict]:
        other = func.coalesce(
            func.nullif(GraphRelation.source_entity_id, entity_id),
            GraphRelation.target_entity_id).label("other")
        rows = session.execute(
            select(other, func.sum(GraphRelation.weight).label("weight"),
                   func.count().label("count"),
                   func.array_agg(func.distinct(GraphRelation.relation)).label("relations"))
            .join(Document, Document.document_id == GraphRelation.document_id)
            .where(or_(GraphRelation.source_entity_id == entity_id,
                       GraphRelation.target_entity_id == entity_id), *_visible(principals))
            .group_by(other).order_by(func.sum(GraphRelation.weight).desc(), other)
            .limit(limit)
        ).all()
        names = {e.entity_id: e for e in session.execute(
            select(GraphEntity).where(GraphEntity.entity_id.in_([r.other for r in rows]))
        ).scalars().all()}
        return [{"entity_id": r.other, "name": names[r.other].name,
                 "type": names[r.other].entity_type, "weight": float(r.weight),
                 "count": r.count, "relations": sorted(x for x in r.relations if x)}
                for r in rows if r.other in names]

    def related_entities(self, entity_id: int, principals: Optional[Sequence[str]],
                         limit: int = 50) -> List[dict]:
        """The entities related to this one in visible chunks, the most
        strongly first."""
        with self.db_client() as session:
            return self._related(session, entity_id, principals, limit)

    def list_relations(self, project_id: int, principals: Optional[Sequence[str]] = None,
                       entity_id: Optional[int] = None, document_id: Optional[int] = None,
                       page: int = 1, page_size: int = 50) -> Tuple[List[dict], int]:
        """Relations stated in visible chunks, newest chunk first."""
        conditions = [GraphRelation.project_id == project_id, *_visible(principals)]
        if entity_id is not None:
            conditions.append(or_(GraphRelation.source_entity_id == entity_id,
                                  GraphRelation.target_entity_id == entity_id))
        if document_id is not None:
            conditions.append(GraphRelation.document_id == document_id)
        query = (select(GraphRelation)
                 .join(Document, Document.document_id == GraphRelation.document_id)
                 .where(*conditions))
        with self.db_client() as session:
            total = session.execute(select(func.count()).select_from(query.subquery())
                                    ).scalar_one()
            relations = session.execute(
                query.order_by(GraphRelation.relation_id.desc())
                .offset((page - 1) * page_size).limit(page_size)).scalars().all()
            names = self._entities(session, {r.source_entity_id for r in relations} |
                                   {r.target_entity_id for r in relations})
        return [{"relation_id": r.relation_id,
                 "source": names.get(r.source_entity_id), "target": names.get(r.target_entity_id),
                 "relation": r.relation, "description": r.description, "weight": r.weight,
                 "chunk_id": r.chunk_id, "document_id": r.document_id}
                for r in relations], total

    @staticmethod
    def _entities(session, entity_ids: Iterable[int]) -> Dict[int, dict]:
        ids = list(entity_ids)
        if not ids:
            return {}
        return {e.entity_id: {"entity_id": e.entity_id, "name": e.name, "type": e.entity_type}
                for e in session.execute(
                    select(GraphEntity).where(GraphEntity.entity_id.in_(ids))).scalars().all()}

    def entity_info(self, entity_ids: Iterable[int]) -> Dict[int, dict]:
        with self.db_client() as session:
            return self._entities(session, entity_ids)

    # ------------------------- retrieval -------------------------

    def match_entities(self, project_ids: Sequence[int], keys: Sequence[str]) -> List[dict]:
        """The projects' entities whose normalized name is one of ``keys``."""
        if not keys:
            return []
        with self.db_client() as session:
            rows = session.execute(
                select(GraphEntity.entity_id, GraphEntity.project_id, GraphEntity.name,
                       GraphEntity.normalized_name, GraphEntity.entity_type)
                .where(GraphEntity.project_id.in_(list(project_ids)),
                       GraphEntity.normalized_name.in_(list(keys)))
            ).all()
        return [{"entity_id": r.entity_id, "project_id": r.project_id, "name": r.name,
                 "key": r.normalized_name, "type": r.entity_type} for r in rows]

    @staticmethod
    def _containers(session, project_ids: Sequence[int], keys: Sequence[str]
                    ) -> Dict[Tuple[int, str], List[int]]:
        """``(project_id, key) -> entities`` whose name contains the key
        (as a run of words), for the keys contained in at most
        ``MAX_NAME_VARIANTS`` names of the project (more: a common word)."""
        if not keys or not project_ids:
            return {}
        runs = (
            select(GraphEntity.entity_id, GraphEntity.project_id,
                   func.unnest(GraphEntity.name_runs).label("run"))
            .where(GraphEntity.project_id.in_(list(project_ids)),
                   GraphEntity.name_runs.overlap(list(keys)))
        ).subquery()
        counted = (
            select(runs.c.entity_id, runs.c.project_id, runs.c.run,
                   func.count().over(partition_by=(runs.c.project_id, runs.c.run)).label("n"))
            .where(runs.c.run.in_(list(keys)))
        ).subquery()
        found: Dict[Tuple[int, str], List[int]] = {}
        for entity_id, project_id, run in session.execute(
                select(counted.c.entity_id, counted.c.project_id, counted.c.run)
                .where(counted.c.n <= MAX_NAME_VARIANTS)).all():
            found.setdefault((project_id, run), []).append(entity_id)
        return found

    def match_partial(self, project_ids: Sequence[int], keys: Sequence[str]) -> List[dict]:
        """The projects' entities whose longer name contains one of
        ``keys`` ("vera 2 trial" for "vera 2"), ``key`` being the one it
        contains; keys found in many names are skipped."""
        with self.db_client() as session:
            found = self._containers(session, project_ids, keys)
            info = self._entities(session, {e for ids in found.values() for e in ids})
        return [{"entity_id": e, "project_id": project_id, "name": info[e]["name"],
                 "key": key, "type": info[e]["type"]}
                for (project_id, key), ids in found.items() for e in ids if e in info]

    def name_variants(self, entity_ids: Sequence[int]) -> List[Tuple[int, int]]:
        """``(entity, variant)`` pairs linking each entity to the other
        names of its project that contain it or that it contains
        ("colossus" and "colossus computer"), when the shorter name is not
        a common word (found in many names)."""
        if not entity_ids:
            return []
        with self.db_client() as session:
            rows = session.execute(
                select(GraphEntity.entity_id, GraphEntity.project_id,
                       GraphEntity.normalized_name)
                .where(GraphEntity.entity_id.in_(list(entity_ids)))).all()
            shorter = {r.entity_id: variant_keys(r.normalized_name) for r in rows}
            project_ids = sorted({r.project_id for r in rows})
            keys = sorted({r.normalized_name for r in rows} |
                          {k for runs in shorter.values() for k in runs})
            containers = self._containers(session, project_ids, keys)
            wanted = sorted({k for (_, k) in containers if any(
                k in runs for runs in shorter.values())})
            by_name = {(r.project_id, r.normalized_name): r.entity_id for r in session.execute(
                select(GraphEntity.entity_id, GraphEntity.project_id,
                       GraphEntity.normalized_name)
                .where(GraphEntity.project_id.in_(project_ids),
                       GraphEntity.normalized_name.in_(wanted))).all()} if wanted else {}
        pairs: Dict[Tuple[int, int], None] = {}
        for row in rows:
            for longer in containers.get((row.project_id, row.normalized_name), ()):
                pairs[(row.entity_id, longer)] = None
            for key in shorter[row.entity_id]:
                variant = by_name.get((row.project_id, key))
                if variant is not None and (row.project_id, key) in containers:
                    pairs[(row.entity_id, variant)] = None
        return [pair for pair in pairs if pair[0] != pair[1]]

    def mentions_of_entities(self, entity_ids: Sequence[int],
                             principals: Optional[Sequence[str]],
                             document_ids: Optional[Sequence[int]] = None,
                             per_entity: int = 100) -> List[Tuple[int, int, int, int]]:
        """``(entity_id, chunk_id, document_id, mentions)`` for at most
        ``per_entity`` visible chunks of each entity (``mentions``: its
        visible chunks in all)."""
        if not entity_ids:
            return []
        conditions = [GraphMention.entity_id.in_(list(entity_ids)), *_visible(principals)]
        if document_ids is not None:
            conditions.append(GraphMention.document_id.in_(list(document_ids)))
        numbered = (
            select(GraphMention.entity_id, GraphMention.chunk_id, GraphMention.document_id,
                   func.row_number().over(partition_by=GraphMention.entity_id,
                                          order_by=GraphMention.chunk_id).label("n"),
                   func.count().over(partition_by=GraphMention.entity_id).label("total"))
            .join(Document, Document.document_id == GraphMention.document_id)
            .where(*conditions)
        ).subquery()
        with self.db_client() as session:
            return [tuple(r) for r in session.execute(
                select(numbered.c.entity_id, numbered.c.chunk_id, numbered.c.document_id,
                       numbered.c.total).where(numbered.c.n <= per_entity)).all()]

    def mentions_of_chunks(self, chunk_ids: Sequence[int]) -> List[Tuple[int, int]]:
        """``(entity_id, chunk_id)`` for the chunks (callers pass chunks
        they may see)."""
        if not chunk_ids:
            return []
        with self.db_client() as session:
            return [tuple(r) for r in session.execute(
                select(GraphMention.entity_id, GraphMention.chunk_id)
                .where(GraphMention.chunk_id.in_(list(chunk_ids)))).all()]

    def relations_among(self, entity_ids: Sequence[int], principals: Optional[Sequence[str]],
                        document_ids: Optional[Sequence[int]] = None
                        ) -> List[Tuple[int, int, float]]:
        """``(source, target, total weight)`` of relations between the
        entities stated in visible chunks."""
        if len(entity_ids) < 2:
            return []
        ids = list(entity_ids)
        conditions = [GraphRelation.source_entity_id.in_(ids),
                      GraphRelation.target_entity_id.in_(ids), *_visible(principals)]
        if document_ids is not None:
            conditions.append(GraphRelation.document_id.in_(list(document_ids)))
        with self.db_client() as session:
            return [(r[0], r[1], float(r[2])) for r in session.execute(
                select(GraphRelation.source_entity_id, GraphRelation.target_entity_id,
                       func.sum(GraphRelation.weight))
                .join(Document, Document.document_id == GraphRelation.document_id)
                .where(*conditions)
                .group_by(GraphRelation.source_entity_id, GraphRelation.target_entity_id)
            ).all()]

    def visible_entity_ids(self, entity_ids: Sequence[int],
                           principals: Optional[Sequence[str]]) -> List[int]:
        """Those of the entities with a visible mention."""
        if not entity_ids:
            return []
        with self.db_client() as session:
            return list(session.execute(
                select(GraphMention.entity_id)
                .join(Document, Document.document_id == GraphMention.document_id)
                .where(GraphMention.entity_id.in_(list(entity_ids)), *_visible(principals))
                .distinct()).scalars().all())
