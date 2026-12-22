# Bone Deck 前端工作台（Workbench C2）

本目录包含 **Bone Deck** 的桌面 Web 工作台前端源码、独立构建脚本与自动化回归测试。前端采用 React 19、TypeScript 与原生二维磁贴布局引擎，围绕统一二级详情面板、多维自由桌面（Tab / 按领域 / 按合作方 / 平铺）及手机式直觉拖放构建。

## 构建与本机运行

在仓库根目录执行以下命令安装依赖并生成生产构建：

```powershell
npm --prefix frontend ci
npm --prefix frontend run build
```

构建脚本 `build-workbench-c2.mjs` 会先完成 TypeScript 类型检查，并将完整静态产物输出至 `frontend/dist-c2/`（也可传入 `--out-dir <path>` 输出到隔离目录）。

随后启动本机 Atlas 服务：

```powershell
.\.venv\Scripts\atlas.exe serve
```

- **正式工作台**：`http://127.0.0.1:8765/workbench-c2/`（根路径 `http://127.0.0.1:8765/` 在检测到 `dist-c2` 时也会自动导向最新工作台）
- **独立演示入口**：`http://127.0.0.1:8765/workbench-c2/?demo=1`（使用独立内存样例数据体验磁贴缩放、拖拽建集群、嵌套、筛选与对话浮窗，不写入正式 Atlas 数据目录）

### 前端开发调试

保持本机 `atlas serve` 运行，在另一终端启动 Vite 开发服务（自动代理 `/api` 与 `/media`）：

```powershell
npm --prefix frontend run dev
```

完成修改后执行 `npm --prefix frontend run build`，刷新 `8765` 端口即可验证最新静态构建。

## 核心交互机制

- **自由磁贴与原生集群**：单击磁贴进入统一二级详情，可在右上角 `4×4` 宫格拖选 `1×1` 至 `4×4` 尺寸；在桌面上拖动磁贴停靠至另一磁贴主体即可合并为集群，拖至左上角建立项目从属。集群内部支持独立滚动与成员调序。
- **跨空间共享记录、独立布局**：同一项目在 `home`（及自定义 Tab）、`all:domain` / `domain:*`、`all:partner` / `partner:*` 与平铺视图中引用同一份底层记录，但各自保存独立的坐标与磁贴尺寸。拖放仅改变展示组织，不自动改写正式业务归属或移动磁盘文件。
- **两行联动筛选与概览预览**：鼠标悬停磁贴时顶栏实时预览项目背景与关键指标；右上角筛选区支持悬停临时切换维度、点击圆点固定常用维度，离开后自动恢复。

## 自动化测试

前端包含布局引擎单元测试与基于 Playwright Core 的真实浏览器端到端测试（自动在随机端口拉起隔离的临时 Atlas 服务，绝不触碰正式库）：

```powershell
# 运行全部前端测试
npm --prefix frontend test

# 仅运行 C2 布局引擎与核心浏览器交互测试
npm --prefix frontend run test:c2
```

测试默认调用本机安装的 Chrome / Chromium；如需手动指定浏览器或 Python 解释器路径，可设置环境变量 `CHROME_PATH` 与 `PYTHON`。
