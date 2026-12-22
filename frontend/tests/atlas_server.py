"""Disposable Atlas instance for isolated E2E tests. Stdin controls token rotation and shutdown."""
import json
import os
import shutil
import socket
import sys
import threading
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn


with TemporaryDirectory(prefix="bone-e2e-") as directory:
    base = Path(directory)
    repo_root = Path(__file__).resolve().parents[2]
    if "ATLAS_WEB_DIST" not in os.environ:
        os.environ["ATLAS_WEB_DIST"] = str(repo_root / "frontend" / "dist-c2")
    os.environ["ATLAS_DATA_DIR"] = str(base / "catalog")
    os.environ["ATLAS_ROOTS"] = "{}"
    for alias in ("project", "vscode", "pio"):
        (base / alias).mkdir()
        os.environ["ATLAS_ROOT_" + alias.upper()] = str(base / alias)

    from atlas import api
    from atlas.store import AtlasStore

    mode = sys.argv[1] if len(sys.argv) > 1 else "writable"
    store = AtlasStore()
    store.initialize()

    for name in ("alpha", "skip", "empty"):
        folder = base / "project" / name
        folder.mkdir()
        if name != "empty":
            (folder / "main.py").write_text("print(42)", encoding="utf-8")
    (base / "project" / "alpha" / "PROGRESS.md").write_text("checkpoint", encoding="utf-8")

    allowed_launch_paths = {
        base / "project" / "alpha",
        base / "project" / "alpha" / "PROGRESS.md",
    }

    if mode == "aggregation":
        from atlas import assistant
        assistant.settings(store, assistant.Settings(model="mock", endpoint="http://127.0.0.1/mock", workspace_access=True))

        def stream(provider, payload):
            if "Tab" in payload["message"]:
                action = "delete_desktop" if "删除" in payload["message"] else "rename_desktop"
                op = {"op": action, "view_id": payload["active_desktop_id"]}
                if action == "rename_desktop":
                    op["name"] = "近期工作"
                yield "delta", json.dumps({"answer": "待确认", "ops": [op]})
                return
            msg = payload["message"]
            if "剪辑" in msg:
                ops = [{"op": "assign_domain", "name": "剪辑", "product_ids": ["two"]}]
            elif "North" in msg:
                ops = [{"op": "update_product", "product_id": "three", "changes": {"partners": ["North"]}}]
            elif "动画" in msg:
                ops = [{"op": "assign_domain", "name": "动画", "product_ids": ["one"]}]
            else:
                pid = payload["active_product_id"]
                item = next(p for p in payload["context"] if p["id"] == pid)
                if "负责人" in msg:
                    ops = [
                        {"op": "update_product", "product_id": pid, "changes": {"owner": "小张", "partners": ["北岸"]}},
                        {"op": "remember_fact", "product_id": pid, "fact": "展会样片"},
                    ]
                elif "交付" in msg:
                    assert payload["history"] and item["background"] == ["展会样片"]
                    ops = [{"op": "remember_fact", "product_id": pid, "fact": "周五交付"}]
                else:
                    assert not payload["history"]
                    partners = item.get("partners") or ([item["client"]] if item.get("client") else [])
                    yield "delta", json.dumps({"answer": "回忆结果 " + " ".join(
                        [item["owner"], *partners, *item["background"]])})
                    return
            yield "delta", json.dumps({"answer": "提议添加", "ops": ops})

        assistant._ask_stream = stream
        store.apply_patch({"ops": [
            {"op": "upsert_product", "product": {
                "id": "one", "name": "Alpha", "partners": ["Acme", "Studio"],
                "domains": ["摄影", "设计"],
            }},
            {"op": "upsert_product", "product": {"id": "two", "name": "Beta", "partners": ["Studio"]}},
            {"op": "upsert_product", "product": {"id": "three", "name": "Gamma"}},
            {"op": "add_to_desktop", "view_id": "home", "product_ids": ["one", "two", "three"]},
        ]})

    elif mode == "v2case":
        from ruamel.yaml import YAML
        sys.path.insert(0, str(repo_root / "scripts"))
        from migrate_v1_to_v2 import migrate_v1_to_v2
        case = json.loads((repo_root / "docs" / "BONE_DECK_UPGRADE_CASE.json").read_text(encoding="utf-8"))
        legacy_dir = base / "legacy_v1"
        legacy_dir.mkdir()
        rt = YAML(typ="rt")
        with (legacy_dir / "atlas.yaml").open("w", encoding="utf-8") as fh:
            rt.dump(case["legacy_config"], fh)
        for rel, content in case.get("legacy_files", {}).items():
            fp = legacy_dir / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8")
        v2_dir = base / "catalog_v2"
        migrate_v1_to_v2(
            legacy_dir, v2_dir,
            roots_override={alias: base / alias for alias in ("project", "vscode", "pio")},
        )
        os.environ["ATLAS_DATA_DIR"] = str(v2_dir)
        store = AtlasStore(v2_dir)

    elif mode == "v1copy":
        from ruamel.yaml import YAML
        case = json.loads((repo_root / "docs" / "BONE_DECK_UPGRADE_CASE.json").read_text(encoding="utf-8"))
        legacy_dir = base / "legacy_v1_direct"
        legacy_dir.mkdir()
        rt = YAML(typ="rt")
        with (legacy_dir / "atlas.yaml").open("w", encoding="utf-8") as fh:
            rt.dump(case["legacy_config"], fh)
        for rel, content in case.get("legacy_files", {}).items():
            fp = legacy_dir / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8")
        os.environ["ATLAS_DATA_DIR"] = str(legacy_dir)
        store = AtlasStore(legacy_dir)

    elif mode == "m3m4":
        shared_dir = base / "project" / "shared_1mb"
        shared_dir.mkdir()
        (shared_dir / "big.bin").write_bytes(b"0" * (1024 * 1024))
        rev = store.load()[1]
        store.apply_patch({"ops": [
            {"op": "upsert_product", "product": {
                "id": "cleared", "name": "ClearedPartner", "client": "Former", "partners": [],
            }},
            {"op": "upsert_product", "product": {
                "id": "shared_a", "name": "SharedA", "partners": ["林工"],
                "bindings": [{"binding_id": "b-a", "path": "project:shared_1mb", "purpose": "shared_assets"}],
            }},
            {"op": "upsert_product", "product": {
                "id": "shared_b", "name": "SharedB", "partners": ["林工"],
                "bindings": [{"binding_id": "b-b", "path": "project:shared_1mb", "purpose": "shared_assets"}],
            }},
            {"op": "add_to_desktop", "view_id": "home", "product_ids": ["cleared", "shared_a", "shared_b"]},
        ]}, expected_revision=rev)
        from atlas.scanner import scan_workspace
        scan_workspace(store)

    elif mode in ("bigdesk", "storage"):
        if mode == "storage":
            from atlas import constants
            os.environ["LOCALAPPDATA"] = str(base / "local")
            constants.DEFAULT_DATA_DIR = store.data_dir
            del os.environ["ATLAS_DATA_DIR"]
        ops = []
        top_ids = []
        for i in range(16):
            pid = f"tile_{i:02d}"
            top_ids.append(pid)
            ops.append({"op": "upsert_product", "product": {
                "id": pid, "name": f"项目 {i + 1}", "domains": ["建模" if i % 2 == 0 else "硬件"],
                "status": "active",
            }})
        photo_members = []
        for i in range(76):
            pid = f"photo_{i:02d}"
            photo_members.append(pid)
            ops.append({"op": "upsert_product", "product": {
                "id": pid, "name": f"摄影素材 {i + 1:02d}", "domains": ["摄影"],
                "status": "active" if i % 3 == 0 else None,
            }})
        ops.append({"op": "upsert_product", "product": {
            "id": "org_photo", "name": "摄影", "role": "organizer",
            "member_ids": photo_members, "status": None,
        }})
        ops.append({"op": "add_to_desktop", "view_id": "home", "product_ids": [*top_ids, "org_photo"]})
        ops.append({"op": "set_layout", "layout": {
            "space_id": "tab:home", "product_id": "org_photo", "width": 2, "height": 2,
        }})
        store.apply_patch({"ops": ops})

    elif mode == "c2finish":
        dirs = {
            "xinghang_model": ["body.step", "README.md"],
            "shared_assets_xinghang": ["texture_pack.png", "bom.csv"],
            "xinghang_photo": ["shot01.raw"],
            "other_photo": ["studio01.raw"],
            "beian_design": ["poster.ai"],
            "part_child": ["module.py"],
            "private_locked": ["secret.txt"],
        }
        for dname, files in dirs.items():
            dpath = base / "project" / dname
            dpath.mkdir(parents=True, exist_ok=True)
            allowed_launch_paths.add(dpath)
            for fname in files:
                fp = dpath / fname
                fp.write_text(f"sample {fname}", encoding="utf-8")
                allowed_launch_paths.add(fp)

        ops = [
            {"op": "upsert_product", "product": {
                "id": "xinghang_model", "name": "星航模型", "domains": ["建模"],
                "subject": "星航实物", "partners": ["林工"],
                "status": "active", "progress": 40, "allow_ai": True,
                "bindings": [
                    {"binding_id": "b-fm-work", "path": "project:xinghang_model", "purpose": "work"},
                    {"binding_id": "b-fm-shared", "path": "project:shared_assets_xinghang", "purpose": "shared_assets"},
                ],
                "payments": [
                    {"id": "pay-1", "kind": "received", "amount_minor": 120000, "party": "林工", "memo": "首款"},
                    {"id": "pay-2", "kind": "payable", "amount_minor": 30000, "party": "外协厂", "memo": "打样"},
                ],
            }},
            {"op": "upsert_product", "product": {
                "id": "xinghang_photo", "name": "星航实物摄影", "domains": ["摄影"],
                "subject": "星航实物", "status": None, "progress": None, "allow_ai": True,
                "bindings": [{"binding_id": "b-fp-work", "path": "project:xinghang_photo", "purpose": "work"}],
            }},
            {"op": "upsert_product", "product": {
                "id": "other_photo", "name": "其他摄影", "domains": ["摄影"],
                "partners": ["北岸"], "status": None, "progress": None, "allow_ai": True,
                "bindings": [{"binding_id": "b-op-work", "path": "project:other_photo", "purpose": "work"}],
            }},
            {"op": "upsert_product", "product": {
                "id": "beian_design", "name": "北岸设计", "domains": ["设计"],
                "partners": ["北岸"], "status": "active", "progress": 55, "allow_ai": True,
                "bindings": [
                    {"binding_id": "b-bd-work", "path": "project:beian_design", "purpose": "work"},
                    {"binding_id": "b-bd-shared", "path": "project:shared_assets_xinghang", "purpose": "shared_assets"},
                ],
            }},
            {"op": "upsert_product", "product": {
                "id": "part_child", "name": "北岸子模块", "domains": ["设计"],
                "partners": [], "status": "active", "progress": 20, "allow_ai": True,
                "bindings": [{"binding_id": "b-pc-work", "path": "project:part_child", "purpose": "work"}],
            }},
            {"op": "upsert_product", "product": {
                "id": "xinghang_v2", "name": "星航模型_v2", "domains": ["建模"],
                "status": "active", "progress": 10, "allow_ai": True,
                "bindings": [{"binding_id": "b-fv2-work", "path": "project:xinghang_model", "purpose": "work"}],
            }},
            {"op": "upsert_product", "product": {
                "id": "private_locked", "name": "未授权项目", "domains": ["建模"],
                "local_only": True, "allow_ai": False, "allow_publish": False,
                "bindings": [{"binding_id": "b-pl-work", "path": "project:private_locked", "purpose": "work"}],
            }},
            {"op": "upsert_product", "product": {
                "id": "org_photo", "name": "摄影", "role": "organizer",
                "member_ids": ["xinghang_photo", "other_photo"], "status": None,
            }},
            {"op": "upsert_product", "product": {
                "id": "org_extra", "name": "组合B", "role": "organizer",
                "member_ids": ["xinghang_model"], "status": None,
            }},
            {"op": "add_relation", "relation": {
                "type": "part_of", "source_id": "part_child", "target_id": "beian_design",
            }},
            {"op": "create_desktop", "view_id": "tab2", "name": "Tab二"},
            {"op": "add_to_desktop", "view_id": "home", "product_ids": [
                "xinghang_model", "org_photo", "org_extra", "beian_design", "part_child", "xinghang_v2", "private_locked",
            ]},
            {"op": "add_to_desktop", "view_id": "tab2", "product_ids": ["xinghang_model", "org_photo"]},
        ]
        store.apply_patch({"ops": ops})
        from atlas.scanner import scan_workspace
        scan_workspace(store)

    elif mode == "grid":
        store.apply_patch({"ops": [
            *[{"op": "upsert_product", "product": {"id": name, "name": name}}
              for name in ("one", "two", "three", "four")],
            {"op": "add_to_desktop", "view_id": "home", "product_ids": ["one", "two", "three", "four"]},
        ]})

    elif mode == "mobile":
        store.apply_patch({"ops": [
            {"op": "upsert_product", "product": {
                "id": "visible", "name": "Orchid",
                "domains": ["Garden"], "status": "active", "progress": 67, "next_step": "Water plants",
                "allow_publish": True,
            }},
            {"op": "set_note", "product_id": "visible", "note": "secret-note"},
            {"op": "upsert_product", "product": {
                "id": "private", "name": "Secret item", "allow_publish": False,
            }},
            {"op": "add_to_desktop", "view_id": "home", "product_ids": ["visible", "private"]},
        ]})

    elif mode == "prodcopy":
        src_prod = Path(os.environ.get("ATLAS_PROD_SOURCE", r"D:\_ProjectAtlas"))
        dst_prod = base / "prod_copy"
        shutil.copytree(src_prod, dst_prod)
        os.environ["ATLAS_DATA_DIR"] = str(dst_prod)
        store = AtlasStore(dst_prod)

    api._vscode_executable = lambda: "code.exe"

    def launch(args, *, shell):
        assert not shell and Path(args[-1]) in allowed_launch_paths, f"Unexpected launch target: {args}"

    app = api.create_app(store, launcher=launch)

    async def proxy(scope, receive, send):
        await app(scope, receive, send)

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(proxy, log_level="error", lifespan="off"))

    def control():
        global app
        for line in sys.stdin:
            app = api.create_app(store, launcher=launch)
            print("rotated", flush=True)
        server.should_exit = True

    threading.Thread(target=control, daemon=True).start()
    sock.listen()
    print(sock.getsockname()[1], flush=True)
    server.run(sockets=[sock])
