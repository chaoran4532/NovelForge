from novel_forge_server.trace_store import TraceStore


def test_trace_store_round_trip(tmp_path):
    store = TraceStore(tmp_path)

    trace_id = store.save({"hello": "世界"}, trace_id="trace-1")

    assert trace_id == "trace-1"
    assert store.get("trace-1")["hello"] == "世界"
