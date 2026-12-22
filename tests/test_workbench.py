"""Interaction acceptance tests. All scans and publications stay in temporary roots."""
import json
import os
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from typer.testing import CliRunner

from atlas import assistant
from atlas.api import create_app
from atlas.catalog import current_snapshot, run_scan
from atlas.cli import app
from atlas.scanner import scan_workspace
from atlas.store import AtlasStore, ConflictError
from atlas.sync import build_publish_bundle
from atlas.tasks import TaskManager
from atlas.workbench import Browse, browse


@pytest.fixture
def store(tmp_path, monkeypatch):
    roots = {a: tmp_path / a for a in ("vscode", "pio", "project")}
    for alias, path in roots.items():
        path.mkdir()
        monkeypatch.setenv("ATLAS_ROOT_" + alias.upper(), str(path))
    data_dir = tmp_path / "runtime"
    data_dir.mkdir()
    # Explicit v1 fixture for legacy v1 compatibility tests; v2 behavior is tested in test_c2_finish_backend.py.
    (data_dir / "atlas.yaml").write_text("schema_version: 1\nclusters: []\nproducts: []\nrelations: []\nviews: []\nlayouts: []\n", encoding="utf-8")
    monkeypatch.setenv("ATLAS_DATA_DIR", str(data_dir))
    s = AtlasStore(roots=roots)
    s.initialize()
    return s


@pytest.fixture
def client(store):
    with TestClient(create_app(store)) as c:
        c.headers["X-Atlas-Token"] = c.get("/api/meta").json()["write_token"]
        yield c


def product(key, **kw):
    return {"op": "upsert_product", "product": {"id": key, "name": key, **kw}}


def cluster(key, **kw):
    return {"op": "upsert_cluster", "cluster": {"id": key, "name": key, **kw}}


def bind(key):
    return {"binding_id": key, "path": "project:" + key}


def edge(src, dst, kind):
    return {"op": "add_relation", "relation": {"source_id": src, "target_id": dst, "type": kind}}


def write(store, *ops):
    return store.apply_patch({"ops": ops})


def query(store, **criteria):
    return browse(current_snapshot(store), Browse(query=criteria))


def picture(color):
    b = BytesIO()
    Image.new("RGB", (32, 32), color).save(b, format="PNG")
    return b.getvalue()


def test_scoped_search_pin_move_and_undo(store, client):
    root = store.roots["project"] / "work"
    root.mkdir()
    (root / "shell.stl").write_bytes(b"model")
    write(store, cluster("A", summary="广告业务", status="active", entry_binding_id="work"),
          cluster("B"), product("model", cluster_id="A", bindings=[bind("work")], domains=["建模"],
                                worked_at="2026-01-01T00:00:00Z"),
          product("other", cluster_id="A", domains=["建模"], worked_at="2026-02-01T00:00:00Z"),
          product("done", status="completed", domains=["建模"]),
          {"op": "set_note", "product_id": "model", "note": "外壳 ＡＢＣ"},
          {"op": "upsert_view", "view": {"id": "search", "name": "筛选",
           "query": {"domain": "建模", "sort": "worked", "unfinished": True}}},
          {"op": "upsert_view", "view": {"id": "main", "name": "主页",
           "query": {"group_by": "cluster"}, "sections": {"A": {"group_by": "domain"}}}})
    scan_workspace(store)
    assert query(store, q="A 外壳 abc")["ids"] == ["model"]
    assert query(store, q="广告")["cluster_ids"] == ["A"]
    assert query(store, domain="建模", unfinished=True, sort="worked")["ids"] == ["other", "model"]
    assert query(store, since="2026-02-01", sort="worked")["ids"] == ["other"]
    layout = {"view_id": "search", "entity_id": "model"}
    write(store, {"op": "set_layout", "layout": {**layout, "width": 3, "height": 2}})
    change = write(store, {"op": "set_layout", "layout": {**layout, "pinned": True}})
    response = client.post("/api/query", json={"view_id": "search"}).json()
    assert response["ids"] == ["model", "other"] and response["layouts"][0]["width"] == 3
    main = client.post("/api/query", json={"view_id": "main", "section": "A"}).json()
    assert main["layouts"] == [] and main["groups"][0]["subgroups"]["建模"] == ["model", "other"]
    move = write(store, {"op": "move_product", "product_id": "model", "cluster_id": "B"})
    assert query(store, cluster_id="A")["ids"] == ["other"]
    assert query(store, cluster_id="B")["ids"] == ["model"]
    assert (root / "shell.stl").read_bytes() == b"model"
    store.undo(change.undo_id)
    assert not store.load()[0].layouts[0].pinned
    store.undo(move.undo_id)
    assert query(store, cluster_id="B")["count"] == 0


def test_composition_dependencies_and_currency(store):
    payment = dict(kind="receivable", party="甲方", amount_minor=1234)
    write(store, cluster("A", payments=[payment]), product("Bonlink", version="2"),
          product("promo", client="甲方", payments=[payment, {**payment, "currency": "USD"}],
                  tags=["摄影", "宣传"]), product("photo"),
          edge("promo", "Bonlink", "uses"), edge("photo", "promo", "part_of"))
    assert query(store, parent_id="promo")["ids"] == ["photo"]
    assert set(query(store, related_to="promo")["ids"]) == {"Bonlink", "photo"}
    with pytest.raises(ValueError, match="cycle"):
        write(store, edge("promo", "photo", "part_of"))
    assert query(store, uses="Bonlink", unchecked=True)["ids"] == ["promo"]
    write(store, {"op": "check_dependency", "relation": {"source_id": "promo", "target_id": "Bonlink",
                                                         "type": "uses", "checked_version": "2"}})
    assert query(store, uses="Bonlink", unchecked=True)["ids"] == []
    write(store, product("Bonlink", version="3"))
    assert query(store, uses="Bonlink", unchecked=True)["ids"] == ["promo"]
    totals = query(store, party="甲方", payment="receivable", group_by="tag")
    assert totals["totals_minor"] == {"CNY": {"receivable": 1234}, "USD": {"receivable": 1234}}
    assert len(totals["groups"]) == 2
    with pytest.raises(ValueError):
        write(store, product("bad", payments=[{**payment, "amount_minor": 0.3}]))
    result = CliRunner().invoke(app, ["query", "-"], input='{"query":{"client":"甲方"}}')
    assert result.exit_code == 0 and json.loads(result.stdout)["ids"] == ["promo"]


def test_preview_and_stats(store):
    write(store, cluster("team"), *(product(str(i), cluster_id="team") for i in range(13)))
    result = query(store, group_by="cluster")
    assert result["groups"][0]["count"] == 13
    assert len(result["groups"][0]["preview"]) == 6
    assert result["overview"]["unmeasured"] == 13


def test_note_and_cover_conflicts(store, client):
    write(store, product("p"))
    url = "/api/notes/p"
    rev = store.load()[1]
    first = client.put(url, json={"note": "one\r\n", "expected_revision": rev})
    assert first.status_code == 200
    assert client.put(url, json={"note": "stale", "expected_revision": rev}).status_code == 409
    current = client.get(url).json()
    assert first.json()["note_revisions"]["p"] == current["note_revision"]
    body = {"note": "two", "expected_note_revision": current["note_revision"]}
    assert client.put(url, json=body).status_code == 200
    assert client.post("/api/apply", json={"ops": [{"op": "set_note", "product_id": "p", **body}]}).status_code == 409
    assert client.get(url).json()["note"] == "two"
    covers = []
    for col in ("blue", "red", "green"):
        r = client.post("/api/covers/product/p", files={"file": ("p.png", picture(col), "image/png")})
        assert r.status_code == 200 and r.json()["undo_id"]
        covers.append((r.json(), (store.covers_dir / "p.webp").read_bytes()))
    assert len({r["revision"] for r, _ in covers}) == 3
    with pytest.raises(ConflictError):
        store.undo(covers[1][0]["undo_id"])
    for index in (2, 1):
        store.undo(covers[index][0]["undo_id"])
        assert (store.covers_dir / "p.webp").read_bytes() == covers[index-1][1]
    assert (store.originals_dir / "p.png").read_bytes() == picture("blue")


@pytest.mark.parametrize("privacy", [{"local_only": True}, {"allow_publish": False}])
def test_privacy_nested_and_ignored_cache(store, privacy):
    folder = store.roots["project"] / "spring"
    private = folder / "private"
    private.mkdir(parents=True)
    (private / "secret.png").write_bytes(picture("red"))
    (folder / "work.stl").write_bytes(b"content")
    write(store, product("spring", bindings=[bind("spring")], summary="draft", payments=[
        {"kind": "payable", "party": "sensitive", "amount_minor": 7}]),
        {"op": "set_note", "product_id": "spring", "note": "do not publish"})
    old = scan_workspace(store)
    assert old.products[0].thumbs
    write(store, product("child", bindings=[bind("spring/private")], **privacy))
    for snap in (old, None, scan_workspace(store)):
        build_publish_bundle(store, snapshot=snap)
        raw = (store.dist_web_dir / "data/snapshot.json").read_text(encoding="utf8")
        for forbidden in ("secret.png", "draft", "sensitive", "do not publish", "payments", "child"):
            assert forbidden not in raw
        assert not list((store.dist_web_dir / "data").rglob("*.webp"))
    assert query(store, q="spring")["overview"]["disk_bytes"] == 7
    write(store, {"op": "delete_product", "product_id": "child"})
    scan_workspace(store)
    write(store, {"op": "ignore_path", "path": "project:spring/private"})
    build_publish_bundle(store)
    assert not list((store.dist_web_dir / "data").rglob("*.webp"))


def test_ignore_one_binding_and_candidates(store):
    for name in ("design", "photo", "candidate", "empty"):
        path = store.roots["project"] / name
        path.mkdir()
        if name != "empty":
            (path / "PROGRESS.md").write_text(name, encoding="utf8")
    write(store, product("work", bindings=[bind("design"), bind("photo")]),
          {"op": "ignore_path", "path": "project:photo"})
    scan_workspace(store)
    assert query(store)["ids"] == ["work"]
    assert [d.summary for d in current_snapshot(store).products[0].memory_docs] == ["design"]
    build_publish_bundle(store)
    raw = (store.dist_web_dir / "data/snapshot.json").read_text(encoding="utf8")
    assert "design" in raw and "photo" not in raw and "candidate" not in raw
    with pytest.raises(ValueError):
        write(store, {"op": "admit_product", "product_id": "project__empty"})


@pytest.mark.parametrize("op", [
    {"op": "set_note", "product_id": "p", "note": "overwrite"},
    {"op": "update_product", "product_id": "p", "changes": {"payments": []}},
    {"op": "update_product", "product_id": "p", "changes": {"status": "completed"}},
    {"op": "set_cover", "product_id": "p", "cover": None},
    {"op": "delete_product", "product_id": "p"},
    {"op": "set_layout", "layout": {"view_id": "v", "entity_id": "p", "pinned": False}},
    product("p", summary="overwrite"),
])
def test_ai_cannot_overwrite(store, client, op):
    write(store, product("p", summary="manual"))
    before = store.config_path.read_bytes()
    patch = {"actor": "ai", "ops": [{"op": "add_tags", "product_id": "p", "tags": ["AI"]}, op]}
    assert client.post("/api/apply", json=patch).status_code == 422
    assert store.config_path.read_bytes() == before


def test_assistant_discovery_and_chat(store, client, monkeypatch):
    assert not client.post("/api/ai/chat", json={"message": "hi"}).json()["configured"]
    endpoint = "/api/settings/ai"
    assert client.put(endpoint, json={"model": "m", "endpoint": "http://example.org"}).status_code == 422
    data = {"model": "m", "endpoint": "http://localhost:8050/chat"}
    if os.name == "nt":
        data["api_key"] = "dummy-key"
    response = client.put(endpoint, json=data)
    assert response.status_code == 200
    assert "dummy-key" not in response.text and "dummy-key" not in (store.data_dir / "ai-settings.json").read_text()
    folder = store.roots["project"] / "new"
    folder.mkdir()
    (folder / "a.py").write_bytes(b"print(1)")
    write(store, product("p", summary="mine"), {"op": "set_note", "product_id": "p", "note": "private note"})

    def ask(provider, payload):
        assert "private note" not in str(payload)
        if payload["discovery"]:
            return assistant.Plan(answer="ok", ops=[{"op": "admit_product", "product_id": "project__new"}])
        return assistant.Plan(answer="ok", query={"q": "mine"}, ops=[
            {"op": "update_product", "product_id": "p", "changes": {"ai_summary": "ai"}}])

    monkeypatch.setattr(assistant, "_ask", ask)
    done = run_scan(TaskManager(store), discover=True)
    assert done.status == "succeeded", done.error
    assert len(store.load()[0].products) == 1
    discovery = {"message": "discover", "discover": True}
    preview = client.post("/api/ai/chat", json=discovery).json()
    assert preview["change"]["dry_run"]
    assert client.post("/api/ai/chat", json={**discovery, "apply": True,
                       "expected_revision": preview["revision"]}).status_code == 200
    admitted = store.load()[0].products[1]
    assert admitted.local_only and admitted.allow_ai is False and admitted.allow_publish is False
    body = {"message": "progress", "context_ids": ["p"]}
    assert client.post("/api/ai/chat", json=body).json()["change"]["dry_run"]
    assert store.load()[0].products[0].ai_summary is None
    body.update(apply=True, expected_revision=store.load()[1])
    r = client.post("/api/ai/chat", json=body).json()
    assert r.get("matches", {}).get("ids") == ["p"], r
    assert store.load()[0].products[0].summary == "mine"
    assert store.load()[0].products[0].ai_summary == "ai"


def test_model_http_contract_and_local_name_resolution(store, client, monkeypatch):
    import httpx

    write(store, product("b"), {"op": "update_product", "product_id": "b", "changes": {"name": "Bonlink"}},
          product("consumer"), edge("consumer", "b", "uses"))
    provider = {"endpoint": "https://example.invalid/chat", "model": "test"}
    if os.name == "nt":
        provider["api_key"] = "fake-credential"
    assert client.put("/api/settings/ai", json=provider).status_code == 200
    original = httpx.Client

    def response(request):
        if os.name == "nt":
            assert request.headers["authorization"] == "Bearer fake-credential"
        payload = json.loads(json.loads(request.content)["messages"][1]["content"])
        assert payload["context"] == [] and payload["clusters"] == []
        content = json.dumps({"answer": "ok", "query": {"uses": "Bonlink", "unchecked": True}})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    monkeypatch.setattr(httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(response), **kw))
    reply = client.post("/api/ai/chat", json={"message": "使用 Bonlink 且还未检查的项目"})
    assert reply.json()["matches"]["ids"] == ["consumer"]


def test_v1_history_undo_with_new_defaults(store):
    seed = write(store, product("old"))
    history = json.loads(store.undo_log_path.read_bytes())
    after = history[0]["inverse_ops"][0]["after"]
    for field in ("domains", "client", "summary", "payments", "ai_summary", "cover_version"):
        after.pop(field)
    store.undo_log_path.write_text(json.dumps(history), encoding="utf8")
    store.undo(seed.undo_id)
    assert store.load()[0].products == []


def test_v1_delete_undo_and_custom_guide(store):
    store.guide_path.write_text("custom instructions", encoding="utf8")
    write(store, product("old", bindings=[bind("design")]))
    deletion = write(store, {"op": "delete_product", "product_id": "old"})
    history = json.loads(store.undo_log_path.read_bytes())
    before = history[-1]["inverse_ops"][0]["before"]
    for field in ("domains", "client", "summary", "payments", "ai_summary", "cover_version"):
        before.pop(field)
    store.undo_log_path.write_text(json.dumps(history), encoding="utf8")
    store.undo(deletion.undo_id)
    assert store.load()[0].products[0].bindings[0].path == "project:design"
    assert store.guide_path.read_text(encoding="utf8") == "custom instructions"


def test_mixed_view_and_cli_guard(store):
    write(store, cluster("A"), cluster("B"), product("b"), product("p", cluster_id="A"),
          product("s", cluster_id="B"), edge("s", "b", "uses"),
          {"op": "upsert_view", "view": {"id": "desk", "name": "home",
           "query": {"group_by": "cluster"}, "sections": {"product:b": {"uses": "b"}}}})
    result = browse(current_snapshot(store), Browse(view_id="desk", section="product:b"))
    assert result["ids"] == ["s"] and result["count"] == 1
    raw = {"actor": "human", "ops": [{"op": "delete_product", "product_id": "s"}]}
    outcome = CliRunner().invoke(app, ["apply", "-", "--ai"], input=json.dumps(raw))
    assert outcome.exit_code != 0 and query(store, cluster_id="B")["ids"] == ["s"]


def test_ai_preserves_private_context_and_rejects_invalid_batch(store, client, monkeypatch):
    write(store, product("p", local_only=True), product("q"))
    client.put("/api/settings/ai", json={"endpoint": "http://localhost/chat", "model": "test"})

    def ask(provider, payload):
        assert [p["id"] for p in payload["context"]] == ["q"]
        return assistant.Plan(answer="ok", query={"uses": "missing"},
                              ops=[{"op": "add_tags", "product_id": "q", "tags": ["invalid"]}])
    monkeypatch.setattr(assistant, "_ask", ask)
    r = client.post("/api/ai/chat", json={"message": "test", "context_ids": ["p", "q"], "apply": True,
                                         "expected_revision": store.load()[1]})
    assert r.status_code == 422
    assert not store.load()[0].products[1].tags

def test_permissions_global_preview_and_undo(store, client, monkeypatch):
    write(store, cluster("noai", allow_ai=False), cluster("nopub", allow_publish=False),
          product("legacy", local_only=True), product("open"),
          product("phone", local_only=True, allow_publish=True),
          product("chatonly", local_only=True, allow_ai=True),
          product("blocked", allow_ai=True, cluster_id="noai"),
          product("member", allow_publish=True, cluster_id="nopub"),
          *[product(f"item{i}") for i in range(54)])
    build_publish_bundle(store)
    raw = (store.dist_web_dir / "data/snapshot.json").read_text(encoding="utf8")
    assert all(name in raw for name in ("phone", "blocked", "open"))
    assert all(name not in raw for name in ("legacy", "chatonly", "member", "nopub"))
    client.put("/api/settings/ai", json={"model": "mock", "endpoint": "http://localhost/mock"})
    calls = []

    def ask(provider, payload):
        calls.append(payload)
        return assistant.Plan(answer="ok", ops=[cluster("newgroup"),
            {"op": "move_product", "product_id": "chatonly", "cluster_id": "newgroup"}])

    monkeypatch.setattr(assistant, "_ask", ask)
    body = {"message": "organize", "include_all_allowed": True,
            "history": [{"role": "user", "content": "previous question"}]}
    url = "/api/ai/chat"
    preview = client.post(url, json=body).json()
    assert calls[0]["history"] == body["history"]
    assert {p["id"] for p in calls[0]["context"]} == {"open", "chatonly", "member",
                                                       *(f"item{i}" for i in range(54))}
    assert "noai" not in str(calls)
    assert preview["change"]["dry_run"] and store.load()[1] == preview["revision"]
    body.update(apply=True, expected_revision=preview["revision"], preview_id=preview["preview_id"])
    assert client.post(url, json={**body, "message": "different"}).status_code == 422
    applied = client.post(url, json=body).json()
    assert len(calls) == 1 and query(store, cluster_id="newgroup")["ids"] == ["chatonly"]
    assert "previous question" not in store.config_path.read_text(encoding="utf8")
    assert client.post(url, json=body).status_code == 409
    store.undo(applied["change"]["undo_id"])
    assert len(store.load()[0].clusters) == 2


@pytest.mark.parametrize("op", [
    cluster("existing"), cluster("created", payments=[]),
    {"op": "move_product", "product_id": "hidden", "cluster_id": "existing"},
    {"op": "move_product", "product_id": "p", "cluster_id": "private"},
    {"op": "move_product", "product_id": "p", "cluster_id": "existing", "temp_binding_path": "project:x"},
    {"op": "update_product", "product_id": "p", "changes": {"allow_publish": True}},
])
def test_forbidden_ai_plan(store, client, monkeypatch, op):
    write(store, cluster("existing"), cluster("private", allow_ai=False), product("p"),
          product("hidden", allow_ai=False))
    client.put("/api/settings/ai", json={"model": "mock", "endpoint": "http://localhost/mock"})
    monkeypatch.setattr(assistant, "_ask", lambda *_: assistant.Plan(answer="ok", ops=[op]))
    assert client.post("/api/ai/chat", json={"message": "test", "include_all_allowed": True}).status_code == 422


def test_model_probe_and_json(client, monkeypatch):
    import httpx

    cfg = {"model": "mock", "endpoint": "http://localhost/mock"}
    url = "/api/settings/ai/test"
    assert client.post(url).status_code == 422
    calls = []

    def respond(endpoint, **kwargs):
        calls.append(kwargs)
        return httpx.Response(401 if len(calls) == 2 else 200, request=httpx.Request("POST", endpoint),
                              json={"choices": [{"message": {"content": "OK"}}]})

    monkeypatch.setattr(httpx, "post", respond)
    result = client.post(url, json={**cfg, "api_key": "dummy"}).json()
    assert result["ok"] and result["elapsed_ms"] >= 0
    assert calls[0]["headers"]["Authorization"] == "Bearer dummy"
    assert not client.get("/api/settings/ai").json()["configured"]
    client.put("/api/settings/ai", json=cfg)
    assert "401" in client.post(url).json()["error"]
    assert assistant._parse_plan('here: ```json\n{"answer":"{ok}"}\n``` end').answer == "{ok}"


def test_hierarchy_and_overrides(store, client):
    folder = store.roots["project"] / "legacy"
    folder.mkdir()
    (folder / "PROGRESS.md").write_text("progress: 48%\n", encoding="utf8")
    write(store, cluster("outer"), cluster("inner", parent_id="outer"), product("old"),
          product("legacy", cluster_id="inner", bindings=[bind("legacy")]))
    scan_workspace(store)
    assert current_snapshot(store).clusters[0].progress == 48
    assert store.load()[0].products[1].progress is None
    def update(**changes):
        return {"op": "update_product", "product_id": "legacy", "changes": changes}
    write(store, update(progress=0, next_step="review", project="one", subject="two", display_parent_id="old"))
    outer = current_snapshot(store).clusters[0]
    assert (outer.progress, outer.next_step) == (0, "review")
    assert query(store, project="one", subject="two")["ids"] == ["legacy"]
    assert not query(store, subject="other")["ids"]
    for op in [update(progress=-1), update(progress=101), cluster("inner", progress=101),
               cluster("deep", parent_id="inner"), cluster("outer", parent_id="inner"),
               cluster("outer", parent_id="outer"), cluster("inner", parent_id="missing"),
               {"op": "delete_cluster", "cluster_id": "outer"},
               update(display_parent_id="legacy"), update(display_parent_id="missing"),
               product("old", display_parent_id="legacy")]:
        with pytest.raises(ValueError):
            write(store, op)
    write(store, update(cluster_id=None, progress=None))
    assert len(store.load()[0].clusters) == 2
    assert current_snapshot(store).products[1].progress == 48


def test_inherited_privacy(store, client, monkeypatch):
    media = store.data_dir / "covers" / "shared.webp"
    Image.new("RGB", (32, 32), "green").save(media)
    write(store, cluster("secretParent", allow_ai=False, allow_publish=False),
          cluster("secretChild", cover="covers/shared.webp", parent_id="secretParent", allow_ai=True, allow_publish=True),
          product("secretProduct", cluster_id="secretChild", allow_ai=True, allow_publish=True),
          product("visible", cover="covers/shared.webp"))
    client.put("/api/settings/ai", json={"model": "mock", "endpoint": "http://localhost/mock"})
    calls = []
    def ask(provider, payload):
        calls.append(payload)
        return assistant.Plan(answer="ok")
    monkeypatch.setattr(assistant, "_ask", ask)
    client.post("/api/ai/chat", json={"message":"test", "include_all_allowed":True})
    assert "visible" in str(calls) and "secret" not in str(calls)
    build_publish_bundle(store)
    raw = (store.dist_web_dir / "data/snapshot.json").read_text(encoding="utf8")
    assert "visible" in raw and "secret" not in raw
    assert "shared.webp" not in raw
    assert not (store.dist_web_dir / "data/covers/shared.webp").exists()


def test_legacy_catalog_defaults(store):
    store.config_path.write_text(
        "clusters:\n  - {id: group, name: Group}\nproducts:\n  - {id: p, name: P, cluster_id: group}\n",
        encoding="utf8",
    )
    config, _ = store.load()
    item = config.products[0]
    assert item.project is item.subject is item.progress is item.next_step is item.display_parent_id is None
    assert config.clusters[0].parent_id is None
    write(store, {"op":"update_product", "product_id":"p", "changes":{"progress":100}})
    assert current_snapshot(store).clusters[0].progress == 100



def test_desktop_settings_are_separate_from_catalog(store, client):
    url = "/api/settings/desktop"
    before = store.config_path.read_bytes()
    assert client.get(url).json() == {"auto_fill": True, "gesture": "B", "hide_empty_groups": True}
    legacy = {"auto_fill": False, "gesture": "C"}
    (store.data_dir / "desktop-settings.json").write_text(json.dumps(legacy), encoding="utf-8")
    assert client.get(url).json() == legacy | {"hide_empty_groups": True}
    value = legacy | {"hide_empty_groups": False}
    assert client.put(url, json=value, headers={"x-atlas-token": "bad"}).status_code == 403
    for bad in ({"gesture": "A"}, {"auto_fill": "false"}, {"merge_clusters": True}, {"hide_empty_groups": 1}):
        assert client.put(url, json=value | bad).status_code == 422
    assert client.put(url, json=value).json() == value
    assert client.put(url, json=legacy).json() == value
    with TestClient(create_app(store)) as reopened:
        assert reopened.get(url).json() == value
    assert before == store.config_path.read_bytes()


def test_scan_schedule_api(store, client):
    url = "/api/settings/scan-schedule"
    before = store.config_path.read_bytes()
    assert client.get(url).json() == {"frequency": "off", "last_run_at": None, "next_run_at": None}
    assert client.put(url, json={"frequency": "daily"}, headers={"x-atlas-token": "bad"}).status_code == 403
    assert client.put(url, json={"frequency": "hourly"}).status_code == 422
    data = client.put(url, json={"frequency": "weekly"}).json()
    assert data["next_run_at"] and data["frequency"] == "weekly"
    assert json.loads((store.data_dir / "scan-schedule.json").read_bytes()) == client.get(url).json() == data
    assert client.put(url, json={"frequency": "off"}).json()["next_run_at"] is None
    assert before == store.config_path.read_bytes()


def test_schedule_due_and_busy(store, monkeypatch):
    from datetime import UTC, datetime, timedelta
    from atlas import schedule
    from atlas.tasks import TaskAlreadyRunningError

    now = datetime(2026, 1, 1, tzinfo=UTC)
    manager = TaskManager(store)
    scheduler = schedule.ScanScheduler(manager, lambda: now)
    scheduler.update(schedule.ScheduleUpdate(frequency="daily"))
    assert scheduler.run_due() is None

    def inline(owner, *, background):
        assert background and owner is manager
        return run_scan(owner)

    monkeypatch.setattr(schedule, "run_scan", inline)
    now += timedelta(days=1)
    assert scheduler.run_due().status == "succeeded"
    assert scheduler.run_due() is None
    assert scheduler.read().last_run_at == now

    def busy(*args, **kwargs):
        raise TaskAlreadyRunningError

    monkeypatch.setattr(schedule, "run_scan", busy)
    now += timedelta(days=1)
    assert scheduler.run_due() is None
    assert scheduler.read().last_run_at == now - timedelta(days=1)
    assert scheduler.read().next_run_at == now + timedelta(days=1)


def test_mobile_public_projection_and_preview(store, client):
    from atlas.sync import _deployment_checksums
    from atlas.store import _root_aliases

    assert "尚未构建" in client.get("/preview/").text
    fields = dict(project="Alice", subject="Book", domains=["Art"], progress=38, next_step="read")
    write(store, cluster("root"), cluster("inner", parent_id="root", **fields),
          product("parent", cluster_id="inner"),
          product("book", cluster_id="inner", display_parent_id="parent", ai_summary="secret-ai", **fields),
          product("blocked", cluster_id="root", allow_publish=False, next_step="secret-next", progress=100),
          product("path", display_parent_id="blocked", subject="/home/secret/file", project="D:/secret/path"),
          {"op": "set_note", "product_id": "book", "note": "secret-note"},
          {"op": "upsert_view", "view": {"id": "home", "name": "Home"}},
          *[{"op": "set_layout", "layout": {"view_id": "home", "entity_id": key}}
            for key in ("book", "blocked")])
    build_publish_bundle(store)
    page = client.get("/preview/")
    assert "./data/snapshot.json" in page.text and "/api/" not in page.text
    assert client.get("/preview/data/publish_manifest.json").status_code == 404
    assert client.put("/preview/", json={}).status_code in (404, 405)
    response = client.get("/preview/data/snapshot.json")
    for term in ("blocked", "secret", "payments", "ai_summary", '"note"', "/home/", "D:/"):
        assert term not in response.text
    data = response.json()
    assert [row["entity_id"] for row in data["layouts"]] == ["book"]
    groups = {c["id"]: c for c in data["clusters"]}
    book = next(p for p in data["products"] if p["id"] == "book")
    assert groups["root"]["progress"] == 38
    assert groups["inner"]["parent_id"] == "root" and book["display_parent_id"] == "parent"
    for entity in [groups["inner"], book]:
        assert fields.items() <= entity.items()
    checks = _deployment_checksums(store.dist_web_dir, store, _root_aliases(store.load()[0], store.roots))
    assert b"  index.html" in checks and b"  data/snapshot.json" in checks



def test_scheduler_lifespan(store, monkeypatch):
    from threading import Event
    from atlas.schedule import ScanScheduler

    seen = Event()
    monkeypatch.setattr(ScanScheduler, "run_due", lambda self: seen.set())
    with TestClient(create_app(store)):
        assert seen.wait(3)



def test_desktop_members_layouts_and_delete_undo(store):
    write(store, cluster("bundle"), product("a", cluster_id="bundle", domains=["摄影"]),
          product("b"), {"op": "set_note", "product_id": "a", "note": "keep"},
          {"op": "upsert_view", "view": {"id": "home", "name": "主桌面"}},
          {"op": "set_layout", "layout": {"view_id": "home", "entity_id": "a", "x": 1}})
    write(store, {"op": "create_desktop", "view_id": "second", "name": "集群二", "product_ids": ["a"]},
          {"op": "set_layout", "layout": {"view_id": "second", "entity_id": "a", "x": 3}})
    write(store, product("c"), {"op": "add_to_desktop", "view_id": "second", "product_ids": ["a", "b"]},
          {"op": "remove_from_desktop", "view_id": "second", "product_ids": ["b"]})
    snap = current_snapshot(store)
    assert browse(snap, Browse(view_id="home"))["ids"] == ["a", "b", "c"]
    assert browse(snap, Browse(view_id="second"))["ids"] == ["a"]
    assert query(store)["count"] == 3
    assert [row.x for row in snap.layouts] == [1, 3]
    deleted = write(store, {"op": "delete_desktop", "view_id": "second"})
    after = current_snapshot(store)
    assert [row.x for row in after.layouts] == [1]
    assert after.products == snap.products and after.clusters == snap.clusters
    assert after.products[0].note == "keep"
    last = write(store, {"op": "delete_desktop", "view_id": "home"})
    assert current_snapshot(store).views[0].desktop_ids == []
    assert query(store)["count"] == 3
    store.undo(last.undo_id)
    store.undo(deleted.undo_id)
    assert current_snapshot(store).views == snap.views
    assert current_snapshot(store).layouts == snap.layouts
    with pytest.raises(ValueError):
        write(store, {"op": "add_to_desktop", "view_id": "second", "product_ids": ["unknown"]})


def test_domain_catalog_partner_and_undo(store):
    write(store, cluster("bundle", organization=" Studio "), product("a", client="Acme", cluster_id="bundle",
          domains=["设计"]), product("b", organization="Acme", client="Acme"), product("c"),
          {"op": "add_domain", "name": "空领域"},
          {"op": "assign_domain", "name": "摄影", "product_ids": ["a", "b"]})
    snap = current_snapshot(store)
    assert snap.domain_names == ["空领域", "摄影"]
    assert query(store, domain="摄影")["ids"] == ["a", "b"]
    assert query(store, partner="Studio")["ids"] == ["a"]
    assert query(store, partner="Acme")["ids"] == ["a", "b"]
    assert {g["key"]: g["ids"] for g in query(store, group_by="partner")["groups"]} == {
        "Acme": ["a", "b"], "Studio": ["a"], "": ["c"]}
    deletion = write(store, {"op": "delete_domain", "name": "摄影"})
    assert current_snapshot(store).products[0].domains == ["设计"]
    store.undo(deletion.undo_id)
    assert current_snapshot(store).products == snap.products
    assert current_snapshot(store).domain_names == snap.domain_names


def test_ai_domain_desktop_preview_and_scoping(store, client, monkeypatch):
    write(store, product("a", domains=["建模"], client="甲方"), product("b", hidden=True))
    cfg = {"model": "mock", "endpoint": "http://localhost/mock", "workspace_access": True}
    assert client.put("/api/settings/ai", json=cfg).status_code == 200
    calls = []
    ops = [{"op": "create_desktop", "view_id": "work", "name": "工作", "product_ids": ["a"]},
           {"op": "assign_domain", "name": "摄影", "product_ids": ["a"]}]
    def ask(provider, payload):
        calls.append(payload)
        return assistant.Plan(answer="待确认", ops=ops)
    monkeypatch.setattr(assistant, "_ask", ask)
    url = "/api/ai/chat"
    body = {"message": "添加摄影领域"}
    preview = client.post(url, json=body).json()
    assert calls[0]["context"][0]["domains"] == ["建模"]
    assert calls[0]["context"][0]["partners"] == ["甲方"]
    assert preview["change"]["dry_run"] and not store.load()[0].views
    def approve(preview):
        response = client.post(url, json={**body, "apply": True, "expected_revision": preview["revision"],
                                         "preview_id": preview["preview_id"]})
        assert response.status_code == 200, response.text
    approve(preview)
    assert len(calls) == 1 and query(store, domain="摄影")["ids"] == ["a"]
    ops[:] = [{"op": "add_to_desktop", "view_id": "work", "product_ids": ["b"]}]
    assert client.post(url, json=body).status_code == 422
    ops[:] = [{"op": "delete_desktop", "view_id": "work"}, {"op": "delete_domain", "name": "摄影"}]
    approve(client.post(url, json=body).json())
    snap = current_snapshot(store)
    assert len(snap.views) == 1 and snap.products[0].domains == ["建模"]
    assert len(snap.products) == 2


def test_admit_root_with_domain():
    plan = assistant._parse_plan('{"answer":"提案","ops":[{"op":"admit_root","root":"photo","domain":"摄影"}]}',
        [{"id":"photo__one","unassigned":True},{"id":"photo__two","unassigned":True},
         {"id":"archive__other","unassigned":True}])
    assert [op.op for op in plan.ops] == ["admit_product", "admit_product", "assign_domain"]
    assert plan.ops[-1].product_ids == ["photo__one", "photo__two"]



def test_conversation_memory_is_scoped_durable_and_private(store, client, monkeypatch):
    write(store, product("alpha", domains=["摄影"]), product("private", allow_ai=False),
          {"op":"set_note", "product_id":"alpha", "note":"manual-secret"},
          *[product(f"other-{i}") for i in range(23)])
    client.put("/api/settings/ai", json={"model":"mock", "endpoint":"http://localhost/mock"})
    messages = []
    ops = [
        {"op":"update_product", "product_id":"alpha",
         "changes":{"owner":"owner-private", "client":"customer-private", "organization":"org-private"}},
        {"op":"assign_domain", "name":"宣传片", "product_ids":["alpha"]},
        *[{"op":"remember_fact", "product_id":"alpha", "fact":fact}
          for fact in ("第一条背景", "第二条背景", "项目留档", "项目留档")],
    ]
    def ask(provider, payload):
        messages.append(payload)
        return assistant.Plan(answer="提案", ops=ops)
    monkeypatch.setattr(assistant, "_ask", ask)
    body = {"message":"记一下", "active_product_id":"alpha", "include_all_allowed":True}
    url = "/api/ai/chat"
    preview = client.post(url, json=body).json()
    assert preview["change"]["dry_run"] and not store.load()[0].products[0].background
    apply = client.post(url, json={**body, "apply":True, "expected_revision":preview["revision"],
                                   "preview_id":preview["preview_id"]})
    assert apply.status_code == 200, apply.text
    assert len(messages) == 1
    ops.clear()
    for question in ({"message":"它是谁负责的？", "active_product_id":"alpha"}, {"message":"alpha 的背景"}):
        answer = client.post(url, json={**question,"include_all_allowed":True})
        assert answer.status_code == 200
        payload = messages[-1]
        assert "manual-secret" not in str(payload)
        item = next(p for p in payload["context"] if p["id"] == "alpha")
        assert item["background"] == ["第一条背景","第二条背景","项目留档"]
        assert item["owner"] == "owner-private"
        assert item["partners"] == ["customer-private","org-private"]
        assert item["domains"] == ["摄影","宣传片"]
    assert query(store, q="项目留档")["ids"] == ["alpha"]
    assert query(store, partner="customer-private")["ids"] == ["alpha"]
    assert current_snapshot(store).products[0].note == "manual-secret"
    assert not current_snapshot(store).products[1].background
    build_publish_bundle(store)
    public = json.loads((store.dist_web_dir / "data/snapshot.json").read_bytes())
    assert all("background" not in p and "owner" not in p for p in public["products"])
    assert all(secret not in str(public) for secret in (
        "owner-private", "customer-private", "org-private", "manual-secret", "项目留档"
    ))
    # The project opted out of AI only. Its name can still appear in the public catalog.
    assert any(p["id"] == "private" for p in public["products"])
    ops.append({"op":"remember_fact","product_id":"private","fact":"不能越权"})
    previous_calls = len(messages)
    assert client.post(url, json={**body, "active_product_id":"private"}).status_code == 422
    assert len(messages) == previous_calls
    assert client.post(url, json=body).status_code == 422
    assert all(p["id"] != "private" for p in messages[-1]["context"])
    assert not current_snapshot(store).products[1].background


def test_correct_one_fact_without_replacing_other_facts(store):
    write(store,product("alpha",background=["横版","周二交付"]))
    def remember(**kwargs):
        return store.apply_patch({"actor":"ai","ops":[{"op":"remember_fact","product_id":"alpha",**kwargs}]})
    with pytest.raises(ValueError):
        remember(previous_fact="周一交付",fact="周三交付")
    change = remember(previous_fact="周二交付",fact="  周五交付  ")
    assert current_snapshot(store).products[0].background == ["横版","周五交付"]
    store.undo(change.undo_id)
    assert current_snapshot(store).products[0].background == ["横版","周二交付"]
    store.apply_patch({"actor":"ai","ops":[{"op":"forget_fact","product_id":"alpha","fact":"横版"}]})
    assert current_snapshot(store).products[0].background == ["周二交付"]
    with pytest.raises(ValueError):
        store.apply_patch({"actor":"ai","ops":[{"op":"update_product","product_id":"alpha",
                                                 "changes":{"background":[]}}]})

