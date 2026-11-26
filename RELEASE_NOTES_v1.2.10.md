# Release Notes — v1.2.10

发布日期：2026-11-26
仓库：AICMDEngine，分支 `main`
上一版：`v1.2.9`（`b795429`）。发布基线：`c443973`。本版包含 `fb8307a`、`c443973`，标签 `v1.2.10` 指向包含本说明的发布文档提交。

## 变更

- `fb8307a`（C2）：Form MCP 按 Membership 随代码发布的表单组件清单，为每个组件注册一个只读工具 `form_component_<kind>`，可选参数 `locale`（`zh` 或 `en`，省略则两种都返回）。工具名、数量和返回内容都来自清单；不调用模型，不调用 Membership，不写入，不读取租户数据。`find_forms` 和 `suggest_form` 不变。
- 清单副本放在 `src/mcp_servers/form_manifest/` 下，随 Router 镜像发布；`form-component-manifest.pin.json` 记录版本、sha256 和来源提交，`scripts/sync_form_component_manifest.py` 先在暂存目录准备并用 Router 的加载器校验这一对文件，再替换。普通替换失败时脚本会恢复原文件；若进程在两个文件的替换之间被异常中止（例如被强杀或断电），清单与 pin 可能不成对，需要重跑同步。清单无法加载时，组件工具不对外提供，其他工具照常，日志给出错误码。
- `c443973`（C3）：只新增离线注册表检查脚本 `scripts/c3_offline_registry_check.py`，检查十个组件工具的注册。`tests/test_form_mcp_components.py` 的新增和 `tests/test_form_mcp_suggest_form.py` 的一处断言调整都属于 `fb8307a`。
- Form MCP 服务版本由 `2.3.0` 升到 `2.4.0`。

## 三个版本号

| 名称 | 值 | 说明 |
|---|---|---|
| AICMDEngine Git 发布版号 | `v1.2.10` | 本说明对应的标签（仓库版本） |
| Form MCP 服务版本 | `2.4.0` | `form_mcp.py` 里服务自报的版本 |
| 表单组件清单版本 | `1.0.0` | 固定到 Membership `f2cb409d`，sha256 `7ea840eea4d244478a4f59a43cbb3c041b190b33d0ed6b450831bd2c97d2de9a` |

## 配套与使用

- 配套 Membership：Workflow `v2.4-R0.4.9-W002`。在 Membership 开发环境，把 `WORKFLOW_ASSISTANT_FORM_ENABLED` 与 `WORKFLOW_ASSISTANT_FORM_ROUTER_COMPONENTS_ENABLED` 设为 `true`（代码默认关闭）。助手经 MCP Router 用调用人自己的令牌调用 `form_component_*`。
- Router 须运行包含本版 `src/` 的镜像；已有 Router 的 `MEMBERSHIP_SERVICE_URL` 等配置不变。Membership 升级组件清单时，须先在 Membership 发布，再运行同步脚本更新本仓库的副本。
- 旧工具接口无变化。

## 验证与限制

- 2026-11-25/26 的 D7 验收中，开发环境 Router 为 Membership 表单助手的一次真实请求提供了 10 次 `form_component` 调用，响应里 `components.status=USED`、清单版本 `1.0.0`。证据在 Membership 仓库的 D 线清单 D7 小节。
- 本说明没有重新运行测试、构建或部署，也不代表任何环境已更新；离线测试和检查脚本由 C2/C3 提交带入，本发布不声明它们在标签上已执行通过。
- 清单加载失败时的降级、清单升级后的同步流程只有测试覆盖，没有在开发环境真实演练。
- 工作区另有与本发布无关的未提交内容（`mcp/servers/office-word` 子模块改动、未跟踪的 `compose.yml`），不属于本次发布。
