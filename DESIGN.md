# Bone Deck — Frontend Visual Design Specification (V2C · Deep Atmosphere)

> **Scope Boundary（重要范围声明）**
> 本规范仅定义项目前端的**视觉设计语言**（色彩系统、材质层次、字体排版、圆角与描边、基础组件样式、图标与微动效），**不约束具体页面版式（Layout）或信息架构**。所有原型参考见 [prototypes/atlas-hub-v2c/index.html](prototypes/atlas-hub-v2c/index.html)。

---

## 1. 核心视觉基因（Design DNA）

- **定位**：深空暗曜石精密工作台（Deep Atmosphere & Editorial Micro-Contrast）——在保证高信息可读性与长时间使用舒适度的前提下，通过极克制的顶部环境光晕、极细字重数字与精细半透明表面层次，营造轻奢且精密的工具质感。
- **核心原则**：
  1. **以层级与微对比替代重边框**：使用深空底色 + 半透明雾面容器 + `1px` 顶部内高光边（`inset 0 1px 0 rgba(255,255,255,0.07)`）区分层级，避免生硬粗框。
  2. **字重反差塑造秩序**：大号核心数值使用 `200` 极细字重（`tabular-nums` 等宽对齐），标题使用 `400–500` 清晰字重，标签使用全大写高字距等宽字体。
  3. **低饱和柔光功能色**：大面积保持中性深曜石色，功能分类与状态通过柔和的高级莫兰迪-霓虹过渡色区分，不刺眼、不喧宾夺主。
  4. **短促克制的交互反馈**：悬浮、筛选与快捷操作在 `140ms–180ms` 内完成，拒绝夸张弹跳与廉价霓虹外发光。

---

## 2. 色彩系统（Color Tokens）

### 2.1 基础表面与层级（Surfaces）

| Token | Value | 用途说明 |
| :--- | :--- | :--- |
| `--bg-void` | `#07070b` | 最外层深空背景 |
| `--bg-base` | `#0b0b11` | 主画布底色 |
| `--bg-atmosphere` | `radial-gradient(ellipse 65% 32% at 48% 0%, rgba(139,92,246,0.095) 0%, transparent 72%)` | 顶部极克制淡紫环境光晕（仅作用于画布顶缘） |
| `--bg-rail` | `rgba(16, 16, 24, 0.72)` | 侧边栏 / 辅助区域半透明底色 |
| `--bg-card` | `rgba(22, 22, 32, 0.78)` | 标准内容容器 / 卡片底色 |
| `--bg-card-hover` | `rgba(28, 28, 41, 0.92)` | 容器悬停态底色 |
| `--bg-well` | `#09090f` | 内嵌视口 / 代码块 / 媒体槽深底 |

### 2.2 描边与高光（Borders & Hairlines）

| Token | Value | 用途说明 |
| :--- | :--- | :--- |
| `--border-soft` | `rgba(255, 255, 255, 0.055)` | 次级结构分割线 |
| `--border-card` | `rgba(255, 255, 255, 0.08)` | 容器常规描边 |
| `--border-hi` | `rgba(196, 181, 253, 0.28)` | 激活态 / 悬停强调描边 |
| `--rim-top` | `inset 0 1px 0 rgba(255, 255, 255, 0.07)` | 卡片与浮层顶部 `1px` 镜面微高光 |
| `--divider-fade` | `linear-gradient(90deg, rgba(255,255,255,0.12), rgba(255,255,255,0.05) 60%, transparent)` | 渐隐横向分割线 |

### 2.3 文字层级（Ink）

| Token | Value | 用途说明 |
| :--- | :--- | :--- |
| `--ink-1` | `#f4f4fa` | 主标题、核心数字、激活态文字 |
| `--ink-2` | `#a0a0b8` | 次级正文、辅助读数、常规按钮文字 |
| `--ink-3` | `#64647c` | 元信息、时间戳、全大写微标签 |

### 2.4 语义与分类点缀色（Semantic Accents）

| 分类 / 语义 | Base Token | 进度条渐变（Progress Gradient） |
| :--- | :--- | :--- |
| **Primary / Software** | `--c-sw: #b49cfa` | `linear-gradient(90deg, #8b5cf6, #d8b4fe)` |
| **Amber / Embedded** | `--c-emb: #f2be78` | `linear-gradient(90deg, #d97706, #fcd38d)` |
| **Mint / 3D & Success** | `--c-3d: #63dab8` | `linear-gradient(90deg, #14b8a6, #86efac)` |
| **Rose / Design** | `--c-des: #f094b2` | `linear-gradient(90deg, #db2777, #fbcfe8)` |
| **Arc Gauge Highlight** | `#8b5cf6 → #d8b4fe → #fbcfe8` | 搭配柔和模糊光晕（`stdDeviation="4"`） |

### 2.5 磁贴状态 L 型微发光框线（Status L-Arc）

左上角短圆弧 L 型框线（常规磁贴尺寸约 `25–26px`，内层子磁贴按比例缩小），采用与仪表盘一致的**克制柔光**（如柔和 `drop-shadow` / `stdDeviation` 微发光，不刺眼）：

| 状态 | 语义 | Base Token / Value | 光效 |
| :--- | :--- | :--- | :--- |
| `active` | 进行中 | `#63dab8`（薄荷绿） | 柔和微发光 |
| `incubating` | 孵化中 | `#f2be78`（暖琥珀黄） | 柔和微发光 |
| `maintaining` | 维护中 | `#8ab4f8`（冷雾蓝） | 柔和微发光 |
| `completed` | 已完成 | `#b49cfa`（柔紫） | 柔和微发光 |
| `archived` | 已归档 | `rgba(160, 160, 184, 0.40)`（雾灰） | 无发光 |

---

## 3. 字体与排版规范（Typography）

- **无衬线主字体**：`Inter`, `-apple-system`, `BlinkMacSystemFont`, `sans-serif`
- **等宽数据字体**：`JetBrains Mono`, `ui-monospace`, `monospace`
- **硬性规则**：所有数字、百分比、日期、时间、计数必须开启 `font-variant-numeric: tabular-nums`。

| 层级 | 字号 | 字重 | 字距 | 字体 |
| :--- | :--- | :--- | :--- | :--- |
| **Display KPI（核心大数字）** | `30px–38px` | `200` (ExtraLight) | `-0.03em` ~ `-0.04em` | Inter / JetBrains Mono |
| **Secondary KPI / Clock** | `22px–27px` | `200–300` | `-0.02em` / `+0.02em` | Inter / JetBrains Mono |
| **Page / Section Title** | `17px–22px` | `400` | `-0.02em` | Inter |
| **Card Title / Emphasis** | `13.5px` | `500` | `-0.01em` | Inter |
| **Body / Nav Item** | `12px–13px` | `400` | `0` | Inter |
| **Micro Eyebrow / Label** | `8.5px–9.5px` | `400` | `+0.16em` ~ `+0.20em` | JetBrains Mono (UPPERCASE) |

---

## 4. 圆角、阴影与材质（Geometry & Elevation）

- **圆角家族**：
  - 卡片 / 浮层模块：`14px`
  - 导航高亮项 / 下拉区：`10px–12px`
  - 图标底座 / 内嵌快捷按钮：`7px–9px`
  - 筛选胶囊 / 状态标签 / 搜索框：`999px`（Full Pill）
- **投影约束**：
  - 卡片仅允许深色环境贴地投影 + 顶部微高光：`inset 0 1px 0 rgba(255,255,255,0.07), 0 12px 32px rgba(0,0,0,0.34)`。
  - 激活态亮色胶囊允许极柔和的淡紫弥散光：`0 4px 18px rgba(167,139,250,0.24)`。
- **毛玻璃（Frosted Glass）**：仅用于**覆盖在图片/媒体之上的状态标签与悬停快捷操作栏**（`background: rgba(12,12,20,0.62–0.76); backdrop-filter: blur(10px)`），禁止大面积滥用。

---

## 5. 基础组件与图标规范（Component Primitives）

1. **图标系统（Iconography）**：
   - 严禁使用粗糙的 Unicode 符号充当 UI 图标。
   - 统一使用 `15px–16px` 线性矢量 SVG，描边宽度 `1.45px–1.5px`，常规态 `opacity: 0.72`，激活态 `opacity: 1` 并着淡紫色 `#d4c5ff`。
2. **筛选胶囊（Filter Pills）**：
   - 未选中：`rgba(255,255,255,0.025)` + `1px solid var(--border-soft)`。
   - 选中态反转：亮雾白底 `#f2f0fc` + 深曜石字 `#12111b` + 白色描边。
3. **内容卡片（Visual Cards）**：
   - 悬停态微抬升 `translateY(-3px)`，描边提亮至 `--border-hi`，内部图片平滑缩放 `scale(1.04)`（`320ms ease`）。
   - 悬停时可在媒体区底部浮现毛玻璃快捷操作条（`opacity: 0 → 1`, `translateY(6px) → 0`, `160ms ease`）。
4. **数据可视化（Gauges & Progress）**：
   - 进度条细长克制（`3.5px–4px` 高，全圆角），使用双色柔光渐变。
   - 弧形/环形仪表盘轨道极细（`1.5px–2px`），激活弧略粗（`5px`）并带柔和辉光。
   - 频谱柱状条采用圆头胶囊条 + 垂直淡紫渐变。

---

## 6. 动效与无障碍规范（Motion & Accessibility）

- **标准过渡**：颜色、边框与背景切换统一 `140ms–160ms ease`；位移与图片微缩放 `180ms–320ms ease`。
- **禁用项**：禁止弹跳弹簧（bouncy spring）、大幅度视差滚动、高频闪烁或彩虹色渐变。
- **可访问性**：所有交互控件须保留清晰的键盘焦点态；在 `prefers-reduced-motion: reduce` 下移除位移动画，仅保留状态反馈。
