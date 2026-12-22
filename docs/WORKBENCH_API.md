# Bone Deck 工作台后端联调说明

2026-12-13 · 对应 [新版交互规范](INTERACTION_SPEC.md) · [V1 基础接口](BACKEND_SPEC.md)

## 接入顺序

1. 本机启动 `atlas serve`，默认监听 `127.0.0.1:8765`。前端开发服务器同源代理 `/api` 和 `/media`。接口说明在 `/docs`。
2. 读取 `GET /api/meta`，将 `write_token` 放入后续 POST / PUT 的 `X-Atlas-Token`。读取 `GET /api/snapshot`，按对象类型和 ID 建索引。集群和产品可以同名同 ID。
3. 升级后先做一次普通扫描。旧扫描缓存缺少目录边界信息，会被忽略。变更扫描根、嵌套绑定或忽略目录后也需重扫。提交 `POST /api/tasks/scan`，通过 `GET /api/tasks/status` 等待完成。扫描不移动文件，不写工程记忆。
4. `POST /api/query` 返回有序 ID 和分组，使用快照中的对象渲染。默认只显示已登记且未隐藏的产品。快照还含候选、隐藏项和布局信息，不要把原始数组直接当桌面。悬停用本地索引，单击浮层、双击进入、两层限制、滚动位置由前端处理。
5. 增删改沿用 `POST /api/apply`，推荐每次带 `expected_revision`。可先用 `dry_run: true` 预览。提交后重读快照和当前查询，409 时保留用户草稿并重新核对。撤销调用 `POST /api/undo` 并传 `undo_id` 与当前版本。配置版本不反映单独的笔记写入和扫描，切回窗口时刷新快照。

## 视图、搜索与拖拽

临时查询也可用 `atlas query -` 从标准输入读同样的 JSON。例如下列查询只在公司 A 内找最近亲自做过的未完成模型。

```json
{"query":{"cluster_id":"A","q":"外壳","domain":"建模","unfinished":true,"sort":"worked","group_by":"domain"},"preview_limit":6}
```

- `q` 支持大小写及全半角归一化、空白分词、子串匹配。多个词都要命中，可跨项目名、归属、笔记、摘要、进度、相关文件名和标签。没有拼音或拼写纠错。
- `domain / client / organization / participation / tag / status` 可组合。`unfinished` 排除 completed 和 archived。日期边界 `since / until` 用 YYYY-MM-DD，包含首尾。按 worked 时取本人明确记录的 `worked_at`，其他排序取扫描的 `latest_activity`。不自动把打开目录记作工作。
- `sort` 支持 manual、worked、updated、name，`descending` 默认 true，缺时间的项目排后。置顶优先。分组 `group_by` 支持 none、cluster、domain、client、organization、month、tag。空分组键表示未归类。
- `parent_id` 取直接子工作，`related_to` 双向查询相关对象，`uses` 按组件 ID 反查。可加 `unchecked: true` 过滤与当前组件版本相比尚未检查的项目。缺少组件版本时保留待检查。
- `candidates: true` 单独查询未登记项。新目录先留在候选列表。扫描不会清掉手动录入的工作信息。
- `ids` 为范围内产品，`cluster_ids` 为单独命中的聚合对象，`groups` 中每组包含 key、count、preview、ids、subgroups。二级页面可带 `section` 取指定组。概览中的 activity_days 统计有效文件的 UTC 修改日分布，domain_counts 是领域项目数，disk_bytes 为过滤后文件逻辑字节数，unmeasured 是未测项目数。这些指标不能直接推算工时。

下例为一次批量修改，假定 A、B、model 和 bonlink 已登记。拖动只改主归属，其他维度通过标签或规则呈现。搜索结果需长期置顶时，将查询保存为独立视图。

```json
{
  "ops": [
    {"op":"upsert_view","view":{"id":"home","name":"桌面","query":{"group_by":"cluster"},"sections":{"A":{"group_by":"domain"},"B":{"sort":"updated"},"product:bonlink":{"uses":"bonlink"}}}},
    {"op":"upsert_view","view":{"id":"search-1","name":"外壳","query":{"q":"外壳","sort":"worked"}}},
    {"op":"set_layout","layout":{"view_id":"search-1","entity_id":"model","pinned":true,"width":3,"height":2}},
    {"op":"move_product","product_id":"model","cluster_id":"B"}
  ]
}
```

读取已存视图用 `{"view_id":"home"}`。显式传 query 时替换本次查询，不会改写已存规则。sections 对各组继续过滤、排序、分组。`product:<ID>` 可附加关联工作组。upsert_view 整体保存视图，delete_view 带 view_id 并移除其布局。布局按 view_id、section、entity_type、entity_id 区分，section 默认空，entity_type 默认为 product，聚合对象用 cluster。set_layout 可局部修改 pinned、order、x、y、width、height，clear_layout 恢复默认。移出主集群使用明确的 `cluster_id: null`。

## 详情、笔记和收支

产品用 update_product 的 changes，集群用 upsert_cluster，提供 id、name 和要修改的字段。两者都有 summary、version、domains、tags、client、organization、participation、带时区的 worked_at 和 payments。集群还有可选状态、note 和 entry_binding_id。工作入口仅使用已登记绑定打开目录或 VS Code。无数据时省略对应模块。

```json
{"ops":[
  {"op":"update_product","product_id":"model","changes":{"summary":"试装完成，等待反馈","payments":[{"kind":"receivable","party":"客户甲","amount_minor":25000,"currency":"CNY"}]}},
  {"op":"add_relation","relation":{"source_id":"model","target_id":"promo","type":"part_of"}},
  {"op":"add_relation","relation":{"source_id":"model","target_id":"bonlink","type":"uses"}}
]}
```

- part_of 从子工作指向父工作，单独检查循环。uses 从使用者指向组件。check_dependency 传相同的 relation 并附 checked_version，组件升级后重新进入未检查结果。
- payments 是当前条目列表，修改时整体提交。received、paid 是实收与实付，receivable、payable 是当前未结余额，不再减一次实收实付。金额为正整数最小货币单位，默认 CNY 分。查询 `{"query":{"party":"客户甲","payment":"receivable"}}` 按币种分别返回产品 totals_minor 和聚合对象 cluster_totals_minor，避免重复计算。没有金额时返回空映射。
- 读 `GET /api/notes/{id}` 后，PUT 时回传 `expected_note_revision` 和 note，首次创建可省略版本。批量 set_note 和 CLI 同样适用。已存在的笔记缺少版本或版本过旧时返回冲突。人工 summary、独立笔记、ai_summary 和扫描的 memory_docs 彼此独立。
- 上传沿用 `POST /api/covers/{product|cluster}/{id}`。前端可在图片 URL 追加 cover_version 刷新。替换时旧图写入运行目录 cache/cover-history，逐次撤销可恢复旧图。历史文件随撤销记录保留，暂未自动清理。

## 一次性 AI 与外部 IDE

- `GET /api/settings/ai` 返回 configured、提示或接入信息，不返回密钥。`PUT` 提交 endpoint、model、可选 api_key。endpoint 是完整的聊天请求地址，要求 HTTPS，本机模型也允许回环 HTTP。密钥由 Windows 当前用户 DPAPI 加密保存在运行目录 ai-settings.json，同地址省略密钥沿用原值，空字符串清除。更换地址不复用密钥。
- `POST /api/ai/chat` 例子为 `{"message":"客户甲还有哪些款项没收？"}`。模型服务需接收 model、messages，返回 choices[0].message.content，正文为含 answer、可选 query 和 ops 的 JSON。金额以本地 matches 为准。对话不保存会话历史。默认只发用户指令和空上下文，指定 context_ids 后会发送所选非私有、非隐藏项目的基本信息、摘要、进度及公开集群名。人工笔记和收支字段不自动发送。用户在消息里自行输入的内容会发给模型。
- 默认预览。要提交同一批建议，可把返回的 ops 带上 `actor: "ai"` 和原 revision 作为 expected_revision 交给 apply。也可在聊天请求里显式传 `apply: true` 与 expected_revision 直接执行该次规划。未配置模型时返回引导。
- 普通扫描不联网调用模型。显式 `atlas scan --discover` 或扫描请求传 `discover: true` 才发送非空候选的名称、标识、文件类型、项目标记、摘要和进度给配置的服务，单次最多 100 项。仅允许收录候选、选择现有主集群和追加标签，新收录默认 local_only。此处提供按需入口，没有安装定时任务。
- 外部 IDE 用 `atlas apply patch.json --ai --dry-run` 预览，再用 `--ai --revision <版本>` 提交。受限通路允许 add_tags、补充 ai_summary、add_relation、新建视图和 admit_product。禁止替换已有视图、删除项目、覆盖人工内容或排布。普通人工写接口、受信任的 Python 调用及直接文件编辑不具备调用者身份鉴别。外部工具必须使用受限通路。

## 同步与验证

手机发布只含已登记公开对象的白名单字段、扫描摘要及引用媒体。隐藏是桌面显示选项，禁止发布需用 local_only。笔记、人工摘要、收支、原文摘录、模型设置和视图布局不进入发布包。嵌套绑定不再被父项目重复扫描，旧扫描范围不匹配时舍弃缓存。重扫后，忽略某个绑定不影响其他绑定的进度。发布前仍需检查公开项目名、文件名、进度文档摘要和自动选图是否适合公开。

回归测试见 [test_workbench.py](../tests/test_workbench.py)。验证采用临时目录、本机 TestClient 和模拟模型 HTTP 响应，未操作真实工作目录、真实模型账户或远端服务器。