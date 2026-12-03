import pytest

from app.readonly import ReadOnlyClient, ReadOnlyCollection, ReadOnlyDatabase, ReadOnlyViolation, check_command


class Spy:
    """Records which methods the wrapper let through."""

    def __init__(self):
        self.calls = []
        self.name = "spy"

    def __getattr__(self, item):
        def f(*a, **k):
            self.calls.append(item)
            return item

        return f

    def __getitem__(self, item):
        return self


@pytest.fixture
def coll():
    spy = Spy()
    return ReadOnlyCollection(spy), spy


@pytest.mark.parametrize("m", ["find", "find_one", "count_documents", "estimated_document_count"])
def test_allowed_reads(coll, m):
    c, spy = coll
    assert getattr(c, m)({}) == m


def test_aggregate_allowed(coll):
    c, spy = coll
    c.aggregate([{"$match": {}}, {"$group": {"_id": "$a"}}])
    assert spy.calls == ["aggregate"]


@pytest.mark.parametrize(
    "m",
    ["insert_one", "insert_many", "update_one", "update_many", "replace_one", "delete_one", "delete_many",
     "bulk_write", "create_index", "create_indexes", "drop_index", "drop_indexes", "drop", "rename",
     "find_one_and_update", "find_one_and_delete", "find_one_and_replace", "distinct", "watch",
     "list_indexes", "index_information", "with_options", "options", "database"],
)
def test_everything_else_raises(coll, m):
    c, spy = coll
    with pytest.raises(ReadOnlyViolation):
        getattr(c, m)
    assert spy.calls == []


@pytest.mark.parametrize("stage", ["$out", "$merge"])
def test_aggregate_write_stages_blocked_anywhere(coll, stage):
    c, spy = coll
    with pytest.raises(ReadOnlyViolation):
        c.aggregate([{"$match": {}}, {stage: "x"}])
    with pytest.raises(ReadOnlyViolation):
        c.aggregate([{"$facet": {"a": [{stage: "x"}]}}])
    with pytest.raises(ReadOnlyViolation):
        c.aggregate([{"$lookup": {"from": "y", "pipeline": [{"$match": {}}, {stage: {"into": "z"}}], "as": "q"}}])
    assert spy.calls == []


def test_cannot_mutate_wrapper(coll):
    c, _ = coll
    with pytest.raises(ReadOnlyViolation):
        c.find = lambda *a: 1
    with pytest.raises(ReadOnlyViolation):
        c["sub"]


@pytest.mark.parametrize("cmd", ["hello", "ping", "isMaster", {"ping": 1}, {"hello": 1}])
def test_allowed_commands(cmd):
    spy = Spy()
    db = ReadOnlyDatabase(spy)
    assert db.command(cmd) == "command"


@pytest.mark.parametrize(
    "cmd",
    ["insert", {"insert": "c", "documents": []}, {"update": "c"}, {"delete": "c"}, {"createIndexes": "c"},
     {"drop": "c"}, {"dropDatabase": 1}, {"findAndModify": "c"}, {"dropIndexes": "c"}, {"renameCollection": "a"},
     {"collMod": "c"}, {"create": "c"}, {"createUser": "u"}, {"aggregate": "c", "pipeline": []}, {}, 5],
)
def test_forbidden_commands(cmd):
    spy = Spy()
    db = ReadOnlyDatabase(spy)
    with pytest.raises(ReadOnlyViolation):
        db.command(cmd)
    assert spy.calls == []


def test_explain_rules():
    check_command({"explain": {"find": "c", "filter": {}}, "verbosity": "queryPlanner"})
    check_command({"explain": {"aggregate": "c", "pipeline": [{"$match": {}}], "cursor": {}}})
    for bad in (
        {"explain": {"update": "c", "updates": []}},
        {"explain": {"delete": "c"}},
        {"explain": {"findAndModify": "c"}},
        {"explain": {"aggregate": "c", "pipeline": [{"$out": "x"}], "cursor": {}}},
        {"explain": {"aggregate": "c", "pipeline": [{"$merge": {"into": "x"}}], "cursor": {}}},
        {"explain": "find"},
    ):
        with pytest.raises(ReadOnlyViolation):
            check_command(bad)


def test_database_and_client_surface():
    spy = Spy()
    client = ReadOnlyClient(spy)
    db = client["homz"]
    assert isinstance(db, ReadOnlyDatabase)
    assert isinstance(db["properties"], ReadOnlyCollection)
    for name in ("drop_collection", "create_collection", "list_collection_names", "client", "watch"):
        with pytest.raises(ReadOnlyViolation):
            getattr(db, name)
    for name in ("drop_database", "list_database_names", "start_session", "admin"):
        with pytest.raises(ReadOnlyViolation):
            getattr(client, name)
    with pytest.raises(ReadOnlyViolation):
        db.x = 1
    client.close()
    assert "close" in spy.calls
