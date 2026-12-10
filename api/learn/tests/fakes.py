"""A tiny in-memory Firestore for the learn tests (set/merge, where, limit, Increment)."""
from copy import deepcopy

from google.cloud import firestore


class FakeSnap:
    def __init__(self, ref, data):
        self.reference, self.id, self._data = ref, ref.id, data
        self.exists = data is not None

    def to_dict(self):
        return deepcopy(self._data) if self._data is not None else None


class FakeRef:
    def __init__(self, db, collection, doc_id):
        self._db, self._collection, self.id = db, collection, doc_id

    def _docs(self):
        return self._db.data.setdefault(self._collection, {})

    def get(self, timeout=None):
        self._db.reads += 1
        if self._db.fail_reads:
            raise RuntimeError("firestore down")
        return FakeSnap(self, self._docs().get(self.id))

    def set(self, data, merge=False):
        if self._db.fail_writes:
            raise RuntimeError("firestore down")
        current = deepcopy(self._docs().get(self.id) or {}) if merge else {}
        for key, value in data.items():
            if isinstance(value, firestore.Increment):
                current[key] = (current.get(key) or 0) + value.value
            else:
                current[key] = deepcopy(value)
        self._docs()[self.id] = current
        self._db.writes.append((self._collection, self.id, dict(data)))

    def delete(self):
        self._docs().pop(self.id, None)


class FakeQuery:
    def __init__(self, db, collection, filters=(), cap=None):
        self._db, self._collection, self._filters, self._cap = db, collection, tuple(filters), cap

    def where(self, field, op, value):
        return FakeQuery(self._db, self._collection, self._filters + ((field, op, value),), self._cap)

    def limit(self, cap):
        return FakeQuery(self._db, self._collection, self._filters, cap)

    def document(self, doc_id):
        return FakeRef(self._db, self._collection, doc_id)

    def _matches(self, data):
        for field, op, value in self._filters:
            got = data.get(field)
            if op == "==" and got != value:
                return False
            if op == "<" and not (got is not None and got < value):
                return False
        return True

    def stream(self):
        if self._db.fail_reads:
            raise RuntimeError("firestore down")
        docs = self._db.data.get(self._collection, {})
        out = [FakeSnap(FakeRef(self._db, self._collection, k), v) for k, v in list(docs.items())
               if self._matches(v)]
        return out[: self._cap] if self._cap else out


class FakeDb:
    def __init__(self):
        self.data, self.writes, self.reads = {}, [], 0
        self.fail_reads = self.fail_writes = False

    def collection(self, name):
        return FakeQuery(self, name)
