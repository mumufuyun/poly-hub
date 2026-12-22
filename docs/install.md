# 安装与排查

[返回首页](../README.md)

从仓库根目录执行命令。Codex 与 Antigravity 首次安装使用首页的命令即可。插件 ID 是 `agent-hub`，界面名称是 **Poly Hub**。计算机上只需要安装你想用的助手。

## 检查安装

```sh
node --version
python3 --version
codex plugin list --json
agy plugin list --json
```

只运行已安装客户端对应的检查命令。Codex 应列出 `agent-hub@poly-hub-market`，Antigravity 应列出 `agent-hub`。若菜单仍显示旧页面，先保存草稿，关闭并重新进入面板。检查命令可用而桌面插件启动失败时，检查桌面应用的 PATH 中是否包含 `node` 和 `python3`。

## DeepSeek Harness

桌面版适配仍在试验中。构建产物和插件依赖都在本地。先打开一次桌面版以初始化 desktop 配置，再完全退出。下面的命令在能直接运行 `dsh` 的终端中使用。

```sh
npm run build
dsh plugin --profile desktop add "link:$PWD/deepseek/poly-hub"
```

重开桌面版，在「插件 → 已安装」中找到并启用 `@local/poly-hub`，从左侧进入 Poly Hub。保留该目录，移动源码会使链接失效。若 desktop 配置或插件管理器未提供本地安装能力，请使用 Codex 或 Antigravity 入口，仍可管理 DeepSeek 会话。

本次验证覆盖了独立插件包、空白数据目录和本地调用。新的桌面用户配置安装流程仍需实机验证。

## 本地数据

| 位置 | 内容 |
| --- | --- |
| `~/.gemini/antigravity/plugin_data/agent-hub/` | Codex、DeepSeek 桌面插件及 Antigravity 桌面默认共用的 SQLite、日志和独立工作区 |
| `~/.gemini/antigravity-cli/plugin_data/agent-hub/` | Antigravity CLI 已有的独立库优先保留 |
| `~/.local/share/poly-hub-market/` | Codex 安装脚本创建的本地市场 |
| `~/PolyHub/workspace/` | 新任务没有选择目录、项目也没有绑定目录时的备用目录 |

数据库和日志可能含完整的对话、任务和路径，请将它们视为私人资料。应用退出并且任务停止后再备份数据目录。项目副本会跳过隐藏文件、链接和部分常见敏感文件，仍应自行检查待共享内容。

首次安装可直接从空白开始，也可选择要关联的项目。仅在点击「查找项目」后，扫描勾选助手的近期会话索引。预览返回目录和会话数量，不展示会话正文。按可访问的真实目录合并别名，多目录会话、系统临时路径、已失效目录和用户主目录不自动导入。不同目录即使同名也分开显示。确认后根据已关联的助手和目录筛选会话，另保留 Poly Hub 中发起的任务。后续导入为追加操作，取消勾选不会移除已有关联。名称、索引和会话均可能含私密信息。

扫描有近期窗口限制。常规 Codex 读取前 250 条索引记录，Antigravity 各索引最多读取 200 条，Kimi 和 DeepSeek 各取最近 300 条。内部任务、已归档会话和部分重复记录可能被过滤。未显示的项目可手动指定，原助手中的旧会话仍可在原助手查看。

科学空间用 `npm run build` 后 `scix/poly-hub` 的 npm 包。自带本地服务和界面。独立窗口用 `npm run build:desktop` 构建。桌面端安装后只需 Node.js 22+、Python 3.9+ 及想使用的助手。科学空间自带可用 brain-node 时可直接用它启动服务。升级前先结束正在运行的任务并保存未发草稿，备份上面的本地数据目录。受信任的插件会在本机运行代码。

原生会话来自各 CLI 的本地索引。如果某类会话为空，先确认对应客户端能打开该会话、安装的 CLI 有权读取它，且在同一个系统用户下运行。某些客户端版本的内部存储格式可能不同。

## 升级和兼容性

1. 先核对现有 `agent-hub` 的来源，保留本地数据备份。停止正在运行的任务，保存草稿。
2. Codex 首次安装脚本遇到同名插件会停止。升级时在插件管理器中移除旧安装及其本地市场注册，将原市场目录另存为备份，再按首页命令重装。保留已有数据目录。
3. Antigravity 使用宿主的插件管理入口检查或卸载旧插件，再安装新构建。DeepSeek 本地链接包在原仓库运行 `npm ci` 和 `npm run build` 后重新加载。
4. 本地安装不跟踪 GitHub 的提交。更新源码后仍需构建并安装。可兼容的 Codex 边栏连接在同步时检查已安装版本。

如需可选的 macOS 独立窗口，安装 Apple 命令行开发工具，并在首次安装时运行 `POLY_HUB_NATIVE_WINDOW=1 npm run setup:codex`。默认安装只提供边栏和会话入口。

## 上下文

主助手切换和 @ 分工可能把近期历史、任务说明和选定的项目记忆交给其他助手。可以关闭「带入共享上下文」。默认使用本地截取与整理。只有在插件服务进程显式设置 `POLY_HUB_SUMMARY_MODEL` 时，才会尝试调用 Antigravity 的相应模型压缩较长的历史。模型不可用时会回退到本地处理。
