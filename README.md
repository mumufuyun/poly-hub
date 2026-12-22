# Poly Hub

在同一个对话框里管理本机的 **Codex、Antigravity、Kimi Code 和 DeepSeek Harness** 会话。可以让另一位助手接着做，也可以用 `@` 请几位助手分工，把结果汇总回原会话。

[English](README.en.md) · [安装](#安装) · [数据与权限](#数据与权限) · [开发与测试](CONTRIBUTING.md) · [2.9.1 试用版](https://github.com/mumufuyun/poly-hub/releases/tag/v2.9.1-rc.1) · [离线预览](https://github.com/mumufuyun/poly-hub/releases/download/v2.9.1-rc.1/Poly-Hub-Preview-2.9.1.zip) · [MIT](LICENSE)

![Poly Hub 的示例会话。左侧是项目和四种助手的会话，输入框中点名了两位助手](docs/workspace.png)

## 试用 2.9.1

**Antigravity 授权修复**　兼容 CLI 1.6.2。需要逐次确认时，在权限菜单选「按需批准」。普通交互会核对协议和会话，握手失败时停止发送。极速仍需已验证的版本及明确授权。上次任务如果中途失败，请先查看已执行的步骤，升级不会自动重跑。

| 入口 | 如何开始 | 需要准备 |
| --- | --- | --- |
| [离线预览](https://github.com/mumufuyun/poly-hub/releases/download/v2.9.1-rc.1/Poly-Hub-Preview-2.9.1.zip) | 解压后用浏览器打开 `Poly-Hub-Preview.html`，体验选择助手和导入示例项目 | 无需安装或登录，只使用模拟数据 |
| [Mac 客户端](https://github.com/mumufuyun/poly-hub/releases/download/v2.9.1-rc.1/Poly-Hub-2.9.1-macOS.zip) | 解压后打开 `Poly Hub.app`，支持 Apple 芯片和 Intel | macOS 14+、Node.js 22+、Python 3.9+ |
| [玻尔·科学空间插件](https://github.com/mumufuyun/poly-hub/releases/download/v2.9.1-rc.1/local-poly-hub-2.9.1.tgz) | Mac 桌面端打开「智能体广场 → 插件 → 添加插件 → 安装本地插件」，选择下载的 TGZ 并启用 | Python 3.9+，以及宿主提供的可用 brain-node 或 Node.js 22+ |

[预发布版 v2.9.1-rc.1](https://github.com/mumufuyun/poly-hub/releases/tag/v2.9.1-rc.1) 内的应用和插件显示为 2.9.1。Mac 应用仅有临时签名，未通过 Apple 公证，系统可能阻止启动。两个安装包都自带 Poly Hub 本地服务。科学空间提供工作台入口。升级前先保存草稿，等待任务结束，退出旧版并[备份本地数据](docs/install.md#本地数据)。避免两个版本同时操作同一数据库。

**首次使用**　先在本机安装并登录至少一个助手。勾选助手，点「查找项目」后才会读取所选助手的近期会话索引。确认需要关联的目录，或选「从空白开始」跳过导入。以后可在「设置 → 助手与项目」追加。老用户保留原有项目和分类。

Codex 与 Antigravity 使用各自的登录状态命令。Kimi Code 和 DeepSeek Harness 需在原客户端确认登录。未检测到助手时，展开该行查看安装方法。实际能否运行任务还取决于模型权限、连接和额度。

**任务控制**　运行时可以处理助手发来的提问和授权，追加指令，暂停或继续编排。可用操作取决于助手和连接方式。若原客户端独占连接，请回到原客户端处理。

## 2.6.0

在主会话的回答下点「回复」，可回到生成这条回答的原生会话。选中多条回答时，默认由主助手综合处理，一次最多引用 8 条。也可以在发送前切换助手、另开会话或用 `@` 邀请协作。引用只提供上下文，授权仍由各助手处理。

## 2.5.1

左侧栏按项目排列主会话和独立原生会话。展开主会话可直接进入关联会话。正在执行的会话可以排队，待发消息支持编辑和撤回。

## 试一次协作

在项目里选一个主助手，例如 Antigravity，输入以下指令。

> 请先列出这次修改的验收标准。让 @Codex 实现目录选择，再让另一个 @Codex 对照标准验证。最后给我一份改动清单和未解决的问题。

主助手负责规划与汇总。两个 `@Codex` 对应两个步骤，可以使用不同的原生会话。展开结果就能看到各步的状态，点会话名可继续追问。

| 想做的事 | 操作 |
| --- | --- |
| 把下一轮交给另一位助手 | 点输入框里的助手名，选目标会话，决定是否带入共享上下文 |
| 这一轮临时请人帮忙 | 用 `@` 点名，写清哪些可以同时做，哪些依赖上一步，由主助手汇总结果 |
| 让几位助手独立回答同一个问题 | 选「@ → 手动编排 → 并行」，指定 2 至 4 位助手，可以稍后再选结果汇总 |
| 固定执行和验证顺序 | 选「@ → 手动编排 → 编排」，设置规划、执行、验证、汇总步骤 |
| 仅本次使用新会话 | 在主会话的助手菜单选择「另开会话执行」 |
| 查看长期记忆或协作记录 | 点左侧会话旁的「···」 |
| 从之前某条消息尝试另一种做法 | 选消息旁的「··· → 从这里创建分支」 |

## 安装

以下步骤供从源码安装的用户使用。目前主要在 **macOS** 上验证，界面为中文。准备好 Git、Node.js 22 或更新版本、npm 和 Python 3.9 或更新版本。使用哪个助手，就先安装该助手的 CLI 并完成登录。只用一个助手也可以。

```sh
git clone https://github.com/mumufuyun/poly-hub.git
cd poly-hub
npm ci
```

**预览当前版本**　执行 `npm run preview`，用浏览器打开仓库里的 `preview.html`。预览使用示例数据，发送只在页面里模拟。

**安装到 Codex**　需支持本地插件市场的 Codex CLI。首次安装执行下列命令，然后从 Codex 自定义边栏打开 **Poly Hub**。

```sh
npm run setup:codex
```

**安装到 Antigravity**　确保终端能运行 `agy plugin`。执行下列命令，然后在 Antigravity 里输入「打开 Poly Hub」。

```sh
npm run setup:antigravity
```

**安装到 DeepSeek Harness 桌面版**　见[本地插件说明](docs/install.md#deepseek-harness)。Kimi Code 作为管理和执行的助手接入。

**构建科学空间插件**　从仓库根目录运行以下命令，生成可供本地安装的 TGZ。

```sh
npm run build
(cd scix/poly-hub && npm pack --ignore-scripts --pack-destination ../..)
```

**构建独立 Mac 窗口**　安装 Apple 命令行开发工具后执行 `npm run build:desktop`，打开输出路径中的 `Poly Hub.app`。

如果已经装过名为 `agent-hub` 的插件，先查看[升级和兼容性](docs/install.md)。安装后从左下角「设置」检查版本。可在项目设置里绑定工作目录。首次选择空白启动时，旧会话不会自动显示。

## 打开对话里的文件

点文件名即可预览。Codex 桌面端提供本地文件接口时，由 Codex 选择查看器。Antigravity 使用侧栏文件视图。客户端拒绝或未确认请求时，不会自动换用系统应用。

DeepSeek Harness 的全局页面没有绑定原生会话，使用 Poly Hub 自己的右侧预览。窄窗点 × 或按 Esc 回到对话。内置预览只读取任务目录内的受支持文件。HTML 只呈现静态内容，Word 和 PowerPoint 显示文字，Excel 显示单元格。PDF 逐页显示，需要本机安装 Swift 和 PDFKit。需要完整交互、复杂排版或查看大文件时，点预览右上角的「用系统应用打开」。

## 数据与权限

- Poly Hub 读取本机助手的会话索引和历史，项目、协作记录及日志保存在本机。主机与 CLI 版本变化可能影响会话读取。[存储和故障排查](docs/install.md#本地数据)
- 发送任务时，所选助手会按它自己的配置处理指令和上下文，可能调用云端模型、产生费用或修改文件。使用 `@` 时还会有规划和汇总调用。请先核对目标目录、参与助手和可共享的内容。
- 「带入共享上下文」控制 Poly Hub 补充的历史。续接原生会话时，原生助手仍然拥有自己的历史。额外的模型摘要默认关闭。
- 永久删除原生会话会影响对应助手中的原始记录，操作前请确认目标并备份。
- 不同会话可以同时使用同一目录。两个任务修改同一文件可能相互覆盖。需要隔离时选独立目录或项目副本。副本不会自动写回，目录选择也无法取代助手本身的权限管理。
- 本项目独立开发，与各助手厂商没有隶属关系。请勿在公开 Issue 中粘贴真实会话、访问凭据或本机数据库。

## 许可协议

Poly Hub 采用 [MIT 许可证](LICENSE)。第三方依赖保留各自的许可证。
