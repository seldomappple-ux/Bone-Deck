"""Generate the bilingual runtime guide for people and AI agents."""

from pathlib import Path

from .constants import get_roots
from .paths import atomic_write, ensure_outside_roots


AGENT_GUIDE = """# Project Atlas / Bone Deck · V2 Agent Guide / AI 操作指南

用 `atlas capabilities --json` 返回的 guide 路径定位当前库。显式 `ATLAS_DATA_DIR` 优先，其次使用「设置 → 数据存储」的选择，未设置时默认 `D:\\_ProjectAtlas`。请勿向切换后保留的旧库写入。
Bone Deck V2 uses unified `Product` (`role: "work" | "organizer"`), `member_ids`, sparse `(space_id, product_id, section)` layouts, `category_rules`, `partners`, and multi-purpose `bindings`. Legacy V1 `clusters`, `upsert_cluster`, `delete_cluster`, and `move_product` are disabled.

## 本机 AI 直接接入项目
本机 IDE 助手可直接管理扫描目录、收录和整理项目。运行 `atlas capabilities --json` 查看当前能力。下列本机专用命令无需网页授权，也无需用户代跑。

1. 用 `atlas roots --json` 查询路径和别名。用 `atlas add-root "<绝对路径1>" "<绝对路径2>" --json` 批量登记用户指定的目录。单个目录可加 `--alias media`。重复路径自动跳过。用 `atlas remove-root <别名> --json` 取消未绑定的自定义目录，仅取消登记。增删均可用 `--dry-run` 预演，或传 `--revision` 校验版本。
2. 用 `atlas scan --json` 本机增量扫描，再用 `atlas list --unassigned --json` 盘点。普通扫描不会调用网页模型。不要默认使用会发送候选元信息的 `--discover`。
3. 用 `atlas admit --root media --json` 批量收录该目录的非空候选。可重复指定 `--root`，或改用多个 `--product <id>`。仅在用户要求全部收录时用 `--all`。收录支持预演、版本校验和一次撤销。新项目默认仅限本地。
4. 用 `atlas inspect <id1> <id2> --json` 查看详情、笔记、文件摘要及所属集群。用 `atlas schedule --json` 读取定时扫描，加 `--frequency daily|weekly|off` 设置。服务运行时执行定时扫描。
5. `atlas bind`、`atlas unbind`、`atlas admit-guide` 支持 `--ai --revision <revision> --json`。绑定与解除绑定只改登记。扫描源文件只读，禁止移动、重命名、覆盖或删除。

## Read and plan / 只读盘点与规划
1. Run `atlas list --json` for `schema_version`, `revision`, products, organizers, views, categories, relations, candidates, and exclusions; use `atlas list --unassigned --json` for scan candidates only.
2. Run `atlas categories domain --json` / `atlas categories partner --json` (add `--no-guide` to exclude local `project-guide.json`), `atlas relations <id> --json`, `atlas discover-relations --json`, or `atlas query -`.
3. Run `atlas validate` before proposing changes.

## Permissions and scoped writes / 权限隔离与范围补丁
本机命令行 AI（含 IDE 助手）使用 `atlas apply ... --ai`，默认可读取和整理全部现有和新增项目、整理容器及跨项目关系。无需逐项授权。列表中 `local_ai_allowed` 表示本机权限。
`allow_ai` / `ai_allowed` 仅控制网页助手的模型访问，`workspace_access` 控制网页模型的工作区访问。公开发布由 `allow_publish` 独立控制。不得冒充人工、修改授权或直接改写 `atlas.yaml` 或笔记文件。
- 导入本地图片：`atlas cover <id> "<image_path>" --ai --dry-run --json`，确认后用 `--revision <revision>` 代替 `--dry-run`。图片输入支持绝对路径，程序自动生成 covers/*.webp，彼此独立的连续导入需依次使用上次返回的 revision。无需人工代跑。
- 删除记录：用户要求删除记录时使用 `atlas apply ... --ai` 的 `delete_product`（product_id），不删除源文件。仅移出桌面用 `remove_from_desktop`。
- 用 `set_note` 编辑笔记，更新已有笔记需 expected_note_revision。
Preview: `atlas apply patch.json --ai --dry-run [--scope-products ...] [--scope-ops ...] --json`
Apply: `atlas apply patch.json --ai --revision <revision> --json`
Undo: `atlas undo --revision <new_revision> [--undo-id <id>] --json`
版本冲突时重新读取 revision 核对后再提交。

## Paths and write boundary / 路径与零侵入规则
目录绑定使用 `<alias>:<relative/path>` (e.g. `vscode:Bone Deck`, `project:发光卡贴/设计`). 禁止绝对路径、盘符路径、反斜杠和 `..` 跳转。
Keep all runtime writes inside `ATLAS_DATA_DIR`, including `notes/`, `covers/`, and `cache/`. 扫描根目录严禁写入。
仅在用户明确要求发布时，先用 `atlas sync --dry-run` 预演，再用 `atlas sync` 发布。
公开发布严格检查 `allow_publish` 并按物理路径隔离受限与忽略目录，绝不泄露人工笔记、收支或 `project-guide.json`。
"""


def write_agent_guide(data_dir: str | Path) -> Path:
    """Create or refresh AGENT_GUIDE.md inside the guarded runtime directory."""
    base = Path(data_dir).resolve()
    roots = get_roots()
    ensure_outside_roots(base, roots)
    base.mkdir(parents=True, exist_ok=True)
    target = base / "AGENT_GUIDE.md"
    atomic_write(target, AGENT_GUIDE.encode("utf-8"), base, roots)
    return target
