import faiss
import numpy as np
from ..VectorDBInterface import VectorDBInterface, Filters
from ..VectorDBEnums import DistanceMethodEnums
from typing import List, Optional
import json
import os
import re
import shutil
import threading


class FaissDBProvider(VectorDBInterface):
    """FAISS: in-process exact search, persisted to disk.

    Each collection is a folder under ``db_path`` holding ``index.faiss``
    (an ``IndexIDMap2`` over an inner-product flat index) and ``meta.json``
    (record ids, payloads, settings). Cosine similarity is implemented by
    L2-normalizing vectors before indexing and querying.

    Best for local development and small-to-medium datasets: metadata is held
    in memory and rewritten on every write, filters scan every record's
    payload, and it is single-process only.
    """

    INDEX_FILE = "index.faiss"
    META_FILE = "meta.json"
    NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")

    def __init__(self, distance_method: str, db_path: str):
        super().__init__(distance_method)

        if not db_path:
            raise ValueError("FAISS needs a db_path.")

        self.db_path = db_path
        self._cache = {}
        self._lock = threading.RLock()

    def connect(self):
        os.makedirs(self.db_path, exist_ok=True)

    def disconnect(self):
        with self._lock:
            self._cache.clear()

    # ------------------------- storage helpers -------------------------

    def _dir(self, collection_name: str) -> str:
        if not self.NAME_PATTERN.match(collection_name):
            raise ValueError(f"Invalid collection name: {collection_name!r}")
        return os.path.join(self.db_path, collection_name)

    def _load(self, collection_name: str):
        if collection_name not in self._cache:
            folder = self._dir(collection_name)
            index = faiss.read_index(os.path.join(folder, self.INDEX_FILE))
            with open(os.path.join(folder, self.META_FILE), "r", encoding="utf-8") as f:
                meta = json.load(f)
            self._cache[collection_name] = (index, meta)
        return self._cache[collection_name]

    def _save(self, collection_name: str, index, meta: dict):
        folder = self._dir(collection_name)
        os.makedirs(folder, exist_ok=True)
        faiss.write_index(index, os.path.join(folder, self.INDEX_FILE))

        tmp_path = os.path.join(folder, self.META_FILE + ".tmp")
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, default=str, ensure_ascii=False)
        os.replace(tmp_path, os.path.join(folder, self.META_FILE))

        self._cache[collection_name] = (index, meta)

    def _prepare(self, vectors: list, normalize: bool) -> np.ndarray:
        arr = np.asarray(vectors, dtype=np.float32)
        if arr.ndim == 1:
            arr = arr.reshape(1, -1)
        arr = np.ascontiguousarray(arr)
        if normalize:
            faiss.normalize_L2(arr)
        return arr

    @staticmethod
    def _matching_internal_ids(meta: dict, filters: dict) -> List[int]:
        """Internal ids of the records whose payload matches the normalized filters."""
        matching = []
        for internal_id, record in meta["records"].items():
            payload = record["payload"]
            if all(
                payload.get(field) is not None and str(payload[field]) in values
                for field, values in filters.items()
            ):
                matching.append(int(internal_id))
        return matching

    def _remove(self, collection_name: str, index, meta: dict, internal_ids: List[int]):
        if not internal_ids:
            return
        try:
            index.remove_ids(np.asarray(internal_ids, dtype=np.int64))
            for internal_id in internal_ids:
                record = meta["records"].pop(str(internal_id))
                meta["id_map"].pop(record["id"], None)
            self._save(collection_name, index, meta)
        except Exception:
            # Drop the possibly half-updated in-memory copy; reload from disk next time.
            self._cache.pop(collection_name, None)
            raise

    # ------------------------- interface -------------------------

    def is_collection_existed(self, collection_name: str) -> bool:
        folder = self._dir(collection_name)
        return os.path.isfile(os.path.join(folder, self.META_FILE))

    def list_all_collections(self) -> List[str]:
        if not os.path.isdir(self.db_path):
            return []
        return sorted(
            name for name in os.listdir(self.db_path)
            if os.path.isfile(os.path.join(self.db_path, name, self.META_FILE))
        )

    def get_collection_info(self, collection_name: str) -> Optional[dict]:
        with self._lock:
            if not self.is_collection_existed(collection_name):
                return None

            index, meta = self._load(collection_name)
            return {
                "name": collection_name,
                "record_count": int(index.ntotal),
                "details": {
                    "embedding_size": meta["embedding_size"],
                    "distance_method": meta["distance_method"],
                    "path": self._dir(collection_name),
                },
            }

    def delete_collection(self, collection_name: str) -> bool:
        with self._lock:
            if not self.is_collection_existed(collection_name):
                return False
            self._cache.pop(collection_name, None)
            shutil.rmtree(self._dir(collection_name))
            return True

    def create_collection(self, collection_name: str,
                                embedding_size: int,
                                do_reset: bool = False) -> bool:
        with self._lock:
            if do_reset:
                self.delete_collection(collection_name)

            if self.is_collection_existed(collection_name):
                return False

            index = faiss.IndexIDMap2(faiss.IndexFlatIP(int(embedding_size)))
            meta = {
                "embedding_size": int(embedding_size),
                "distance_method": self.distance_method.value,
                "next_id": 0,
                "id_map": {},     # record_id -> internal int64 id
                "records": {},    # str(internal id) -> {"id", "payload"}
            }
            self._save(collection_name, index, meta)
            return True

    def insert_one(self, collection_name: str, payload: dict, vector: list,
                         record_id: Optional[str] = None) -> bool:
        return self.insert_many(
            collection_name=collection_name,
            records=[payload],
            vectors=[vector],
            record_ids=[record_id if record_id is not None else self._new_record_id()],
        )

    def insert_many(self, collection_name: str, records: List[dict],
                          vectors: list, record_ids: Optional[list] = None,
                          batch_size: int = 50) -> bool:
        self._validate_batch(records, vectors)

        with self._lock:
            if not self.is_collection_existed(collection_name):
                self.logger.error(f"Can not insert into non-existent collection: {collection_name}")
                return False

            ids = self._resolve_record_ids(records, record_ids)
            records = self._normalize_records(records)
            index, meta = self._load(collection_name)
            normalize = meta["distance_method"] == DistanceMethodEnums.COSINE.value

            try:
                arr = self._prepare(vectors, normalize)
                if arr.shape[1] != meta["embedding_size"]:
                    raise ValueError(
                        f"Vector size {arr.shape[1]} != collection size {meta['embedding_size']}"
                    )

                # Duplicate ids inside the batch: the last occurrence wins.
                latest = {record_id: pos for pos, record_id in enumerate(ids)}
                positions = sorted(latest.values())

                # Upsert: drop existing entries for ids being re-inserted.
                stale = [meta["id_map"][ids[p]] for p in positions if ids[p] in meta["id_map"]]
                if stale:
                    index.remove_ids(np.asarray(stale, dtype=np.int64))
                    for old in stale:
                        meta["records"].pop(str(old), None)

                internal_ids = []
                for pos in positions:
                    new_id = meta["next_id"]
                    meta["next_id"] += 1
                    meta["id_map"][ids[pos]] = new_id
                    meta["records"][str(new_id)] = {"id": ids[pos], "payload": records[pos]}
                    internal_ids.append(new_id)

                index.add_with_ids(arr[positions], np.asarray(internal_ids, dtype=np.int64))
                self._save(collection_name, index, meta)
            except Exception as e:
                self.logger.error(f"Error while inserting batch: {e}")
                # Drop the possibly half-updated in-memory copy; reload from disk next time.
                self._cache.pop(collection_name, None)
                return False

            return True

    def delete_by_ids(self, collection_name: str, record_ids: List[str]) -> bool:
        with self._lock:
            if not self.is_collection_existed(collection_name):
                return False

            index, meta = self._load(collection_name)
            internal_ids = {
                meta["id_map"][str(record_id)]
                for record_id in record_ids if str(record_id) in meta["id_map"]
            }
            self._remove(collection_name, index, meta, sorted(internal_ids))
            return True

    def delete_by_filter(self, collection_name: str, filters: Filters) -> bool:
        filters = self._require_filters(filters)

        with self._lock:
            if not self.is_collection_existed(collection_name):
                return False

            index, meta = self._load(collection_name)
            self._remove(collection_name, index, meta,
                         self._matching_internal_ids(meta, filters))
            return True

    def search_by_vector(self, collection_name: str, vector: list,
                               limit: int = 5,
                               filters: Optional[Filters] = None,
                               with_vectors: bool = False) -> Optional[List[dict]]:
        filters = self._normalize_filters(filters)

        with self._lock:
            if not self.is_collection_existed(collection_name):
                self.logger.error(f"Collection {collection_name} does not exist.")
                return None

            if not vector:
                self.logger.error("Empty query vector.")
                return None

            index, meta = self._load(collection_name)
            if index.ntotal == 0:
                return []

            params = None
            if filters:
                matching = self._matching_internal_ids(meta, filters)
                if not matching:
                    return []
                # Search only the matching records, so filtering never shrinks the top-k.
                selector = faiss.IDSelectorBatch(np.asarray(matching, dtype=np.int64))
                params = faiss.SearchParameters(sel=selector)

            normalize = meta["distance_method"] == DistanceMethodEnums.COSINE.value
            scores, internal_ids = index.search(
                self._prepare(vector, normalize), limit, params=params
            )

            results = []
            for score, internal_id in zip(scores[0], internal_ids[0]):
                if internal_id == -1:
                    continue
                record = meta["records"][str(int(internal_id))]
                # Stored normalized for cosine: the direction is what counts.
                vector = index.reconstruct(int(internal_id)) if with_vectors else None
                results.append(self._result(record["id"], score, record["payload"],
                                            vector, with_vectors))
            return results
