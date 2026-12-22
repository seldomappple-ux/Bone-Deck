# Bone Deck

> **To the Da Vincis of the AI Era — 献给 AI 时代的达芬奇。**
>
> 当 AI 消弭了专业壁垒、拓宽了人的能力边界，一个人就是一支跨学科团队——它帮你在陌生的领域快速跨过及格线，再配合你原本深耕的专长，足以让每一个项目如虎添翼。但项目越多、跨度越大，散落的工程与停滞的进度，就越容易淹没原本清晰的思路。
>
> **Bone Deck** 专为跨学科项目管理与思路梳理而构建，帮你直面多领域挑战、综合解决复杂问题。它打破传统的树状目录，通过**网状联想**让你的一切项目、演进谱系与共用资源有机联合；再配合**手机式的直观预览**，帮你在庞杂的工程库中快速找到想开发的项目、直接切入下一步开发，大幅提升开发效率。

![Bone Deck 主桌面工作台](docs/assets/hero-desktop.png)

---

## 交互演示

从自由磁贴桌面悬停速览、按领域跨界聚合，到点开统一二级详情沿**网状关联**跨项目跳转，以及唤起本机 **AI 项目助手**生成结构化整理提案：

![Bone Deck 交互流程动态演示](docs/assets/demo-workflow.gif)

---

## 核心特性

### 1. 网状联想，打破树状目录束缚
跨学科项目往往横跨软件、硬件、嵌入式、3D 建模、平面设计与影像记录。Bone Deck 不强迫你把工程塞进单一的树状文件夹层级：
- **多维演进与关联**：支持组成（`part_of`）、迭代演进（`evolved_from`）、分支衍生（`forked_from`）、配套协同（`companion_of`）与依赖引用（`uses`）等关系，完整呈现项目从生到死的生命周期与迭代谱系。
- **跨目录与共享资源绑定**：单个项目可同时绑定工作目录（`work`）、专属素材（`dedicated_assets`）、跨项目共享素材库（`shared_assets`）、参考资料（`reference`）与交付物（`delivery`），统计占用时按真实物理路径自动去重。
- **联想式自由跳转**：集群、项目与子单元共用同一套二级详情面板，可在详情底部沿同一项目、同一对象、同一集群、同一领域、同一合作方或版本谱系自由穿梭，顺着线索找回上下文，并一键打开本地工作目录或 VS Code。

![统一二级详情与网状关联跳转](docs/assets/detail-mesh.png)

切换至 **「按领域」** 或 **「按合作方」** 聚合视角时，跨学科项目会自动同时出现在多个所属领域的原生集群中——底层数据同源同步，各空间布局彼此独立：

![跨领域原生集群视角](docs/assets/domain-clusters.png)

### 2. 手机式直觉桌面与移动端预览
- **自由磁贴与拖拽集群**：以磁贴为最小视觉单元，支持 `1×1` 至 `4×4` 尺寸调节以直观映射项目复杂度；像手机桌面整理 App 文件夹一样，将任意磁贴拖拽停靠即可合并为集群。
- **多维视图，布局独立**：内置 **Tab 自由桌面、按领域、按合作方、平铺** 四种聚合视角，拖放展示绝不擅自改动磁盘文件。
- **零 API 手机端静态预览**：支持生成纯静态只读项目册（`dist-web/` 与 `/preview/`），可按需同步至个人服务器。随时在手机上滑动检索封面、进度与下一步计划，并沿关联按钮一键跳转至配套工程，快速锁定当下最想推进的项目。

| 窄屏 / 触控磁贴工作台 | 零 API 手机静态只读项目册（`/preview/`） |
| :---: | :---: |
| <img src="docs/assets/mobile-workbench.png" alt="窄屏触控磁贴工作台" width="360" /> | <img src="docs/assets/mobile-preview.png" alt="手机端零 API 只读项目册" width="360" /> |

### 3. AI 原生双通道协同
- **本机 IDE / CLI 深度接管**：提供完整的 `atlas` 命令行接口（支持 `--json` 机器可读输出、`--dry-run` 预演、乐观锁 `--revision` 校验与原子 `undo` 撤销）。你可以先在 Bone Deck 中整理思路，或直接让本地 IDE 中的 AI 助手批量扫描目录、发现候选关联、维护项目背景。
- **工作台内置对话助手**：支持结合当前桌面上下文，通过自然语言梳理跨领域进度、补充项目背景与关联，生成可预览的变更提案，经人工确认后落盘并自动回读核验。
- **源工程只读保护**：无论是自动扫盘、缩略图提取还是 AI 整理，Bone Deck 对你的原始项目文件夹全程保持**只读**，绝不静默移动、重命名或篡改源文件。

![内置 AI 项目助手与变更提案确认](docs/assets/ai-assistant.png)

### 4. 本机优先与严格隐私边界
- 管理后端仅绑定本机回环地址（`127.0.0.1` / `localhost`），校验请求来源。
- 新收录项目默认关闭网页大模型访问（`allow_ai = false`）与公开发布（`allow_publish = false`），跨别名共享目录按物理路径严格执行受限隔离。
- 人工手写笔记独立存储，AI 无法覆盖；手写笔记、收支记录与未授权项目永不进入公开同步快照。

---

## 快速开始

### 环境要求
- **Python** `3.12+`
- **Node.js** `22.12+`（含 npm）

### 1. 安装后端与 CLI

在仓库根目录创建虚拟环境并安装：

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -e ".[dev]"
```

### 2. 构建前端工作台

```powershell
npm --prefix frontend ci
npm --prefix frontend run build
```

构建产物输出至 `frontend/dist-c2/`，由本机服务自动托管。

### 3. 启动服务

```powershell
.\.venv\Scripts\atlas.exe serve
```

启动后浏览器将自动打开工作台：
- **正式工作台**：`http://127.0.0.1:8765/workbench-c2/`
- **独立演示模式**（内置样例数据，不写入正式库）：`http://127.0.0.1:8765/workbench-c2/?demo=1`
- **手机只读预览**：`http://127.0.0.1:8765/preview/`

> Windows 下也可直接双击运行 `scripts/launch_bone_deck.pyw` 后台静默启动工作台，或运行 `scripts/stop_bone_deck.cmd` 停止后台服务。

---

## 数据存储与目录扫描

Bone Deck 将目录索引、封面缓存、布局与笔记保存在独立的数据目录中（不污染源工程目录）：
- 可在工作台右上角 **「设置 → 数据存储」** 中选择并迁移数据目录（配置保存在 `%LOCALAPPDATA%\BoneDeck\storage.json`）。
- 也可通过环境变量 `ATLAS_DATA_DIR` 显式指定数据目录（例如隔离测试或临时预览库）。

### 常用 `atlas` CLI 命令

```powershell
# 查看本机 AI / CLI 支持的能力清单与当前数据目录指南
atlas capabilities --json

# 管理只读扫描根目录
atlas roots
atlas add-root design "D:\Projects\Design"

# 扫描目录并查看待收录候选
atlas scan
atlas list --unassigned

# 批量或按项目收录候选目录
atlas admit --root design

# 查询项目详情、关联与候选联想关系
atlas inspect <product_id> --json
atlas relations <product_id> --json
atlas discover-relations --product <product_id> --json

# 校验数据一致性与撤销最近一次修改
atlas validate
atlas undo

# 导出 / 同步手机端纯静态只读预览包
atlas sync --dry-run
```

---

## 仓库结构

```text
Bone Deck/
├── src/atlas/           # FastAPI 本机后端、数据存储引擎、扫描器、AI 守卫与 Typer CLI
├── frontend/            # React + TypeScript 工作台前端（C2 自由磁贴桌面与构建脚本）
├── scripts/             # Windows 静默启动器、停止脚本与 V1→V2 数据迁移工具
├── tests/               # 后端全量 pytest 测试套件（存储、权限隔离、网状关系、CLI 等）
├── docs/                # 架构规格、交互设计规范与接口说明文档
├── prototypes/          # 早期视觉与交互探索低保真原型归档
└── DESIGN.md            # V2C (Deep Atmosphere) 视觉设计语言规范
```

---

## 开发与测试

```powershell
# 运行后端全量单元测试与回归测试
.\.venv\Scripts\pytest

# 运行前端引擎与浏览器端到端测试（需本机安装 Chrome / Chromium，可通过 CHROME_PATH 指定）
npm --prefix frontend test
```

前端详细构建与调试说明请参阅 [frontend/README.md](frontend/README.md)。

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。

