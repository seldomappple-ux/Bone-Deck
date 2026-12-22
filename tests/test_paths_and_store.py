"""Exercise Stage 1 through isolated runtime and read-only scan directories."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from ruamel.yaml.constructor import DuplicateKeyError

from atlas import (
    ApplyResult, AtlasConfig, AtlasStore, ConflictError, PatchDocument, Relation,
    ensure_inside_data_dir, make_temp_product_id, parse_alias_path,
    resolve_alias_path, validate_config, write_agent_guide,
)
from atlas.store import _file_lock


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AtlasStore:
    data_dir = tmp_path / "runtime"
    roots = {alias: tmp_path / alias for alias in ("project", "vscode", "pio")}
    for root in roots.values():
        root.mkdir()
    monkeypatch.setenv("ATLAS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("ATLAS_ROOTS", json.dumps({alias: str(path) for alias, path in roots.items()}))
    for alias in roots:
        monkeypatch.delenv(f"ATLAS_ROOT_{alias.upper()}", raising=False)
    return AtlasStore()


def apply(store: AtlasStore, *ops: dict, **options) -> ApplyResult:
    return store.apply_patch({"ops": list(ops)}, **options)


def add_product(product_id: str) -> dict:
    return {"op": "upsert_product", "product": {"id": product_id, "name": product_id}}


def relation(source: str, target: str, kind: str = "evolved_from") -> dict:
    return {"source_id": source, "target_id": target, "type": kind}


def update(product: str, **changes) -> dict:
    return {"op": "update_product", "product_id": product, "changes": changes}


def make_directory_link(link: Path, target: Path) -> None:
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def test_alias_paths_keep_unicode_spaces_and_option_like_components(store: AtlasStore, tmp_path: Path):
    relative = "最强毛线轴 （最强是设计目标）/--help"
    value = f"project:{relative}"
    assert parse_alias_path(value) == ("project", relative)
    assert resolve_alias_path(value, {"project": tmp_path / "project"}) == tmp_path / "project" / relative
    assert make_temp_product_id("project", "发光卡贴") == "project__发光卡贴"
    assert make_temp_product_id("project", relative) != make_temp_product_id("project", "--help")
    assert make_temp_product_id("project", "a/b") != make_temp_product_id("project", "a%2Fb")
    assert store.data_dir == tmp_path / "runtime"


@pytest.mark.parametrize("value", [
    r"C:\Users\name", "D:/project", "project:/absolute", "project://server/share",
    "project:D:/project", "project:..", "project:ok/../outside", r"project:ok\folder",
    "project:./folder", "project:dir//nested", "project:", "project:CON.txt",
    "project:dir/filename:stream", "project:trailing. ", "project:a\x00b", "project:../outside",
])
def test_invalid_alias_paths(value: str):
    with pytest.raises(ValueError):
        parse_alias_path(value)


def test_alias_resolver_rejects_unknown_alias_and_link_escape(tmp_path: Path):
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    make_directory_link(root / "redirect", outside)
    with pytest.raises(ValueError, match="Unknown path alias"):
        resolve_alias_path("unknown:directory", {"project": root})
    with pytest.raises(ValueError, match="escapes its root"):
        resolve_alias_path("project:redirect/child", {"project": root})


def test_data_dir_guard_rejects_sibling_traversal_and_junction(store: AtlasStore, tmp_path: Path):
    data = store.data_dir
    data.mkdir()
    make_directory_link(data / "notes", tmp_path / "project")
    assert ensure_inside_data_dir(data / "cache" / "snapshot.json", data) == data / "cache" / "snapshot.json"
    for target in (data, data / ".." / "outside", tmp_path / "runtime-other" / "file", data / "notes" / "x"):
        with pytest.raises(ValueError, match="escapes ATLAS_DATA_DIR"):
            ensure_inside_data_dir(target, data)
    with pytest.raises(ValueError, match="escapes ATLAS_DATA_DIR"):
        apply(store, {"op": "set_note", "product_id": "project__demo", "note": "guarded"})
    assert not list((tmp_path / "project").iterdir())
    assert not store.config_path.exists()


def test_scan_root_inside_runtime_is_guarded(store: AtlasStore):
    scan = store.notes_dir
    nested = AtlasStore(store.data_dir, roots={"project": scan})
    with pytest.raises(ValueError, match="inside scan root"):
        nested.initialize()
    assert not scan.exists()


def test_yaml_round_trip_retains_comments_quotes_indentation_and_crlf(store: AtlasStore):
    store.initialize()
    original = (
        '# catalog heading\r\nproducts:\r\n  - id: demo # identity\r\n'
        '    name: "示例" # name\r\n    status: incubating # lifecycle\r\n'
        'ignored_paths: [] # scanner\r\n'
    ).encode("utf-8")
    store.config_path.write_bytes(original)
    _, revision = store.load()
    assert revision == hashlib.sha256(original).hexdigest()
    result = apply(store, update("demo", status="active"), expected_revision=revision)
    updated = store.config_path.read_bytes()
    assert updated in (
        original.replace(b"incubating", b"active    "),
        original.replace(b"incubating", b"active"),
    )
    assert result.revision == hashlib.sha256(updated).hexdigest()


@pytest.mark.parametrize("source", ["products: []\nproducts: []\n", "products: [{id: a, id: b, name: A}]\n"])
def test_duplicate_yaml_keys_rejected(store: AtlasStore, source: str):
    store.initialize()
    store.config_path.write_text(source, encoding="utf-8")
    with pytest.raises(DuplicateKeyError):
        store.load()


def test_revision_conflict_detects_external_edit_even_if_new_yaml_is_invalid(store: AtlasStore):
    store.initialize()
    _, revision = store.load()
    external = b"products: []\nproducts: []\n"
    store.config_path.write_bytes(external)
    with pytest.raises(ConflictError):
        apply(store, add_product("demo"), expected_revision=revision)
    assert store.config_path.read_bytes() == external
    assert not store.undo_log_path.exists()


def test_lock_times_out_in_a_second_process(store: AtlasStore):
    store.initialize()
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    with _file_lock(store.lock_path, timeout=1):
        child = subprocess.run(
            [sys.executable, "-c", "from atlas import AtlasStore; AtlasStore(lock_timeout=0.15).initialize()"],
            env=env, capture_output=True, text=True, timeout=15, check=False,
        )
    assert child.returncode != 0
    assert "TimeoutError: Timed out waiting" in child.stderr
    store.initialize()


@pytest.mark.parametrize("operation,field,expected", [
    ({"op": "update_product", "changes": {"status": "active"}}, "status", "active"),
    ({"op": "update_product", "changes": {"cluster_id": "tools"}}, "cluster_id", "tools"),
    ({"op": "set_note", "note": "# 进展\n下一步"}, "note", "# 进展\n下一步"),
    ({"op": "set_cover", "cover": "covers/发光.webp"}, "cover", "covers/发光.webp"),
])
def test_unassigned_solidifies_for_each_edit(store: AtlasStore, operation: dict, field: str, expected: str):
    product_id = make_temp_product_id("project", "发光卡贴")
    result = apply(
        store, {"op": "upsert_cluster", "cluster": {"id": "tools", "name": "Tools"}},
        {**operation, "product_id": product_id},
    )
    config, revision = store.load()
    product, = config.products
    assert product.id == product_id
    assert product.name == "发光卡贴"
    assert product.bindings[0].path == "project:发光卡贴"
    if field == "note":
        assert (store.notes_dir / f"{product.id}.md").read_text(encoding="utf-8") == expected
    else:
        assert getattr(product, field) == expected
    assert result.revision == revision
    store.undo(result.undo_id, expected_revision=revision)
    assert store.load()[0].products == []
    assert not list(store.notes_dir.iterdir())


def test_dry_run_explicit_binding_does_not_create_runtime_or_mutate_input(store: AtlasStore):
    patch = PatchDocument.model_validate({"ops": [
        {"op": "upsert_product", "product": {"id": "manual", "name": "Manual"}},
        {"op": "set_cover", "product_id": "manual", "cover": "covers/preview.webp"},
        {"op": "set_note", "product_id": "assigned-id", "temp_binding_path": "project:a/b", "note": "hello"},
    ]})
    preview = store.apply_patch(patch, dry_run=True)
    assert preview.dry_run and preview.diff_summary and preview.undo_id is None
    assert not store.data_dir.exists()
    assert patch.ops[0].product.cover is None
    committed = store.apply_patch(patch)
    assert committed.revision == preview.revision
    assert store.load()[0].products[1].bindings[0].path == "project:a/b"


def test_relation_and_binding_can_register_their_temporary_products(store: AtlasStore):
    source = make_temp_product_id("project", "设计/--help")
    apply(store, {"op": "add_binding", "product_id": source,
                  "binding": {"binding_id": "firmware", "path": "pio:demo", "role": "firmware"}})
    apply(store, {"op": "add_relation", "relation": relation(source, "external"),
                  "temp_binding_path": "project:发布"})
    config, _ = store.load()
    assert [binding.path for binding in config.products[0].bindings] == ["project:设计/--help", "pio:demo"]
    assert config.products[1].bindings[0].path == "project:发布"
    assert config.relations[0].target_id == "external"


def test_yaml_root_overrides_are_used_for_validation(store: AtlasStore, tmp_path: Path):
    shared = tmp_path / "shared"
    shared.mkdir()
    store.initialize()
    store.config_path.write_text(
        f"roots:\n  project: {json.dumps(str(shared))}\n  vscode: {json.dumps(str(shared))}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Duplicate binding path"):
        apply(store, add_product("one"), add_product("two"),
              {"op": "add_binding", "product_id": "one", "binding": {"binding_id": "project-id", "path": "project:same"}},
              {"op": "add_binding", "product_id": "two", "binding": {"binding_id": "vscode-id", "path": "vscode:same"}})
    assert store.load()[0].products == []


def test_relations_reject_self_loop_and_mixed_type_cycle_but_allow_companions(store: AtlasStore):
    apply(store, *(add_product(key) for key in "abc"))
    start = store.config_path.read_bytes()
    with pytest.raises(ValueError, match="Self-loop"):
        apply(store, {"op": "add_relation", "relation": relation("a", "a", "companion_of")})
    with pytest.raises(ValueError, match="Relation cycle"):
        apply(store, *({"op": "add_relation", "relation": edge} for edge in [
            relation("a", "b"), relation("b", "c", "forked_from"), relation("c", "a"),
        ]))
    assert store.config_path.read_bytes() == start
    links = [relation("a", "b"), relation("b", "c"), relation("c", "a", "companion_of")]
    apply(store, *({"op": "add_relation", "relation": link} for link in links))
    assert store.validate_config().valid
    with pytest.raises(ValueError, match="Duplicate relation"):
        apply(store, {"op": "add_relation", "relation": relation("a", "c", "companion_of")})
    apply(store, {"op": "remove_relation", "relation": relation("a", "c", "companion_of")})
    assert len(store.load()[0].relations) == 2


def test_validation_reports_duplicates_and_dangling_references(store: AtlasStore):
    config = AtlasConfig.model_validate({
        "products": [
            {"id": "a", "name": "A", "cluster_id": "absent", "bindings": [{"binding_id": "one", "path": "project:dir"}]},
            {"id": "A", "name": "Second", "bindings": [{"binding_id": "one", "path": "project:DIR"}]},
        ],
        "relations": [relation("a", "absent")],
    })
    report = validate_config(config)
    assert not report.valid
    for error in ("Duplicate product ID", "Duplicate binding ID", "Duplicate binding path", "Unknown cluster", "Unknown product"):
        assert any(error in message for message in report.errors)


def test_undo_preserves_later_edits_to_same_product_and_other_products(store: AtlasStore):
    apply(store, add_product("demo"), add_product("other"))
    first = apply(store, update("demo", status="active"))
    later = apply(store, update("demo", name="Later", hidden=True), update("other", status="archived"))
    with pytest.raises(ConflictError):
        store.undo(first.undo_id, expected_revision=first.revision)
    store.undo(first.undo_id, expected_revision=later.revision)
    demo, other = store.load()[0].products
    assert (demo.status, demo.name, demo.hidden) == (None, "Later", True)
    assert other.status == "archived"
    entry = json.loads(store.undo_log_path.read_bytes())[-2]
    assert entry["inverse_ops"][0]["path"] == ["products", "demo", "status"]
    store.undo()
    assert store.load()[0].products[0].name == "demo"


def test_undo_reports_conflicting_edit_without_changes(store: AtlasStore):
    apply(store, add_product("demo"))
    first = apply(store, update("demo", status="active"))
    apply(store, update("demo", status="maintaining"))
    with pytest.raises(ConflictError, match="Value changed"):
        store.undo(first.undo_id)
    assert store.load()[0].products[0].status == "maintaining"


def test_undo_of_registration_cannot_orphan_a_later_note(store: AtlasStore):
    initial = apply(store, add_product("demo"))
    apply(store, {"op": "set_note", "product_id": "demo", "note": "later"})
    with pytest.raises(ConflictError, match="while it has a note"):
        store.undo(initial.undo_id)
    assert store.load()[0].products[0].id == "demo"
    assert (store.notes_dir / "demo.md").read_text(encoding="utf-8") == "later"


def test_note_undo_restores_exact_contents_with_unchanged_yaml_revision(store: AtlasStore):
    apply(store, add_product("demo"))
    initial = apply(store, {"op": "set_note", "product_id": "demo", "note": "old\r\n"})
    next_edit = apply(store, {"op": "set_note", "product_id": "demo", "note": "new\n"})
    apply(store, update("demo", hidden=True))
    assert initial.revision == next_edit.revision
    store.undo(next_edit.undo_id)
    assert (store.notes_dir / "demo.md").read_bytes() == b"old\r\n"
    assert store.load()[0].products[0].hidden
    store.undo(initial.undo_id)
    assert not (store.notes_dir / "demo.md").exists()


def test_binding_and_delete_inverses_restore_members_without_overwriting_new_members(store: AtlasStore):
    apply(store, add_product("demo"), add_product("other"))
    first = apply(store, {"op": "add_binding", "product_id": "demo", "binding": {"binding_id": "one", "path": "project:one"}})
    apply(store, {"op": "add_binding", "product_id": "demo", "binding": {"binding_id": "two", "path": "project:two"}})
    store.undo(first.undo_id)
    assert [binding.binding_id for binding in store.load()[0].products[0].bindings] == ["two"]
    apply(store, {"op": "add_relation", "relation": relation("other", "demo")})
    apply(store, {"op": "set_note", "product_id": "demo", "note": "saved"})
    deleted = apply(store, {"op": "delete_product", "product_id": "demo"})
    assert store.load()[0].relations == []
    assert not (store.notes_dir / "demo.md").exists()
    apply(store, add_product("third"))
    store.undo(deleted.undo_id)
    config, _ = store.load()
    assert [product.id for product in config.products] == ["demo", "other", "third"]
    assert config.relations == [Relation.model_validate(relation("other", "demo"))]
    assert (store.notes_dir / "demo.md").read_text(encoding="utf-8") == "saved"


def test_remaining_mutations_round_trip(store: AtlasStore):
    apply(store, {"op": "upsert_cluster", "cluster": {"id": "c", "name": "C"}}, add_product("demo"))
    apply(store, {"op": "set_cover", "entity_type": "cluster", "entity_id": "c", "cover": "covers/c.webp"},
          {"op": "ignore_path", "path": "project:scratch"},
          {"op": "add_binding", "product_id": "demo", "binding": {"binding_id": "old", "path": "project:old"}})
    config, _ = store.load()
    assert config.clusters[0].cover == "covers/c.webp"
    assert config.ignored_paths == ["project:scratch"]
    apply(store, {"op": "remove_binding", "product_id": "demo", "binding_id": "old"},
          {"op": "unignore_path", "path": "project:scratch"}, {"op": "delete_cluster", "cluster_id": "c"})
    config, _ = store.load()
    assert config.clusters == config.ignored_paths == config.products[0].bindings == []


def test_invalid_patch_leaves_config_and_notes_unchanged(store: AtlasStore):
    apply(store, add_product("demo"))
    raw = store.config_path.read_bytes()
    undo = store.undo_log_path.read_bytes()
    with pytest.raises(ValueError, match="Unknown cluster"):
        apply(store, {"op": "set_note", "product_id": "demo", "note": "not committed"},
              update("demo", cluster_id="missing"))
    assert store.config_path.read_bytes() == raw
    assert store.undo_log_path.read_bytes() == undo
    assert not list(store.notes_dir.iterdir())


def test_failed_yaml_replace_rolls_back_note_and_undo_log(store: AtlasStore, monkeypatch: pytest.MonkeyPatch):
    apply(store, add_product("demo"))
    original = store.config_path.read_bytes()
    history = store.undo_log_path.read_bytes()
    replace = os.replace

    def fail_at_yaml(source: Path, destination: Path) -> None:
        if destination == store.config_path:
            raise OSError("test replacement failure")
        replace(source, destination)

    with monkeypatch.context() as local:
        local.setattr(os, "replace", fail_at_yaml)
        with pytest.raises(OSError, match="test replacement failure"):
            apply(store, update("demo", hidden=True),
                  {"op": "set_note", "product_id": "demo", "note": "rolled back"})
    assert store.config_path.read_bytes() == original
    assert store.undo_log_path.read_bytes() == history
    assert not list(store.notes_dir.iterdir())
    assert not list(store.data_dir.rglob(".atlas-*"))


def test_guide_generation_and_runtime_layout(store: AtlasStore):
    path = write_agent_guide(store.data_dir)
    guide = path.read_text(encoding="utf-8")
    assert 25 <= len(guide.splitlines()) <= 35
    for command in ("atlas list --json", "atlas validate", "atlas apply", "--dry-run", "atlas scan", "atlas sync"):
        assert command in guide
    assert "零侵入" in guide and "ATLAS_DATA_DIR" in guide
    revision = store.initialize()
    cfg, rev = store.load()
    assert rev == revision and cfg.schema_version == 2
    assert len(cfg.views) == 1 and cfg.views[0].id == "home" and cfg.views[0].desktop_ids == []
    assert store.guide_path == path
    assert all(directory.is_dir() for directory in (
        store.notes_dir, store.originals_dir, store.cache_dir, store.thumbs_dir, store.dist_web_dir,
    ))
