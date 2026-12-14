# 开发与测试

```sh
npm ci
npm test
```

测试需要 Node.js 22+、Python 3.9+、npm 和 SQLite CLI。当前基准平台为 macOS。测试使用临时用户目录、虚构会话、独立数据库和本地命令行替身，无需模型密钥。请勿把自己的会话目录作为测试夹具。

| 目录 | 用途 |
| --- | --- |
| `ui/src/` | 对话、项目树、输入框和编排交互 |
| `server/index.mjs` | MCP 工具和应用资源 |
| `server/local_sessions.py` | 读取本地助手索引 |
| `server/bridge.py`、`server/hub_store.py` | 项目、会话、任务和 SQLite |
| `server/worker.py`、`server/workflow.py`、`server/mentions.py` | 执行、手动编排和 @ 分工 |
| `codex/`、`deepseek/`、`scripts/antigravity.mjs` | 宿主适配和构建 |

`npm run preview` 生成只包含示例数据的交互页。修改界面后请检查窄窗口、键盘操作、草稿和多助手切换。修改派发逻辑时，请保留同一原生会话的重复发送保护，以及不同会话共用目录的并行能力。

提交前请检查变更中没有真实用户路径、会话、数据库、访问凭据、打包缓存和本机配置。遇到可能暴露隐私的缺陷，请先联系维护者，避免在公开问题中提交泄露内容。
