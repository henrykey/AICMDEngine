# Release Notes — v1.2.11

发布日期：2026-11-27

仓库：AICMDEngine，分支 `main`

上一版：`v1.2.10`（`5841291`）；发布基线：合并提交 `0cabe32`。标签指向包含本说明的发布文档提交。

## 变更

- `7b5da4f`：Router 内置工具 `document-export.convert_markdown` 接收 `markdown` 和 `format`（`docx` 或 `pdf`），在一次调用中返回 `filename`、`mime_type`、`output_base64` 的 JSON text。错误通过 `isError` 和稳定错误码返回。
- 工具使用 Markdown 解析器及 LibreOffice Writer，禁用原始 HTML、资源链接和图片加载；转换使用独立临时目录与 LibreOffice 配置，完成或失败后清理。输入上限 1 MB、输出上限 10 MB，每个 Router 进程最多两个转换，转换器超时 60 秒并终止进程组。输出大小在生成后检查；60 秒限制针对转换器调用，不是整个请求的截止时间。审计不记录该工具的请求参数。
- Router 普通与国内 Dockerfile 增加 LibreOffice Writer 和 Noto CJK 字体。Membership 负责文档版本、业务权限和下载界面；本版不修改 Membership。
- `4aad7d6`：Plan2 普通与国内 Dockerfile 使用 Docker DNS 动态解析 Membership 上游地址，以应对容器地址变化。
- 合并 `v1.2.10` 的 Form MCP 组件工具及其发布记录；Form MCP 服务和组件清单版本不因本次发布改变。

## 验证与限制

- 合并后执行导出及 Form MCP 相关测试，111 项通过、1 项跳过。测试使用本地 wheelhouse 中的 `pytest-asyncio`。
- 基于 Router Dockerfile 相同系统依赖层构建的独立 Linux ARM64、Python 3.12 精简测试镜像，在禁网容器中通过 MCP 处理器生成中英文 DOCX 和四页 PDF。PDF 首页和末页目视显示中文，中文可提取，Noto CJK 字体已嵌入；LibreOffice 在容器中打开、修改并保存 DOCX 后验证了修改。模拟转换器超时测试验证了子进程终止和临时目录清理。
- 精简测试镜像不是完整 Router 服务镜像。完整 Router 镜像构建因 Python 依赖下载缓慢而停止；默认 Python 3.11 镜像和国内镜像尚未构建验证。真实 Membership 鉴权、端到端下载及目标环境部署未验收。Plan2 DNS 修复尚未通过新镜像部署验证。
- 如需上线这些改动，需按目标环境分别构建并部署 MCP Router 和 Plan2 镜像，再完成对应联调和验收。本标签本身不代表镜像已构建或部署。
