# Poly Hub

Keep local **Codex, Antigravity, Kimi Code and DeepSeek Harness** sessions together by project. Switch the assistant for the next turn, or use `@` to delegate steps while keeping the original assistant in charge of the conversation.

[中文](README.md) · [Installation details](docs/install.md) · [Development](CONTRIBUTING.md) · [2.9.1 pre-release](https://github.com/mumufuyun/poly-hub/releases/tag/v2.9.1-rc.1) · [Offline preview](https://github.com/mumufuyun/poly-hub/releases/download/v2.9.1-rc.1/Poly-Hub-Preview-2.9.1.zip) · [MIT](LICENSE)

![Poly Hub with a synthetic conversation and two mentioned assistants](docs/workspace.png)

## 2.12.0 on main

- **Assistant settings.** Save a model, reasoning effort and permission mode per assistant. A permission override in the composer applies to one send. Fresh installations start with interactive choices. Turbo, Auto and Full Access are opt-in. Device access and persistent rule changes still require confirmation.
- **Live progress.** Expand a turn to see public events in the main conversation. A timer shows how long you have waited for events. Private reasoning and raw tool arguments stay out of the progress view.
- **Attachments and folders.** The standalone macOS file picker works again. Selecting Antigravity Turbo checks the workspace and each additional folder before dispatch.
- **Natural-language `@` orchestration redesign & plan confirmation loop.** Removed brittle keyword regex heuristics, rigid phase state-machine blocks, and magic receipt checks from natural-language `@` plans, keeping only structural and safety invariants (valid JSON, acyclic DAG, no uninvited assistants). The lead assistant autonomously plans parallelism, ordering and roles. Multi-assistant or multi-step plans display an interactive confirmation card before dispatch where you can confirm, type revision feedback to replan, or cancel; single-assistant single-step requests run directly.
- **Empty-schema native MCP confirmation fix.** Native MCP elicitations with `properties: {}` now render as a standard confirmation dialog and reply with `{}` instead of falling back to a raw JSON input box.
- **Reliability and state safeguards.** Project references are validated consistently, ordinary dispatches, workflows and Poly rooms carry idempotency keys, uncertain launches remain durable for inspection, workflows cannot occupy sessions waiting for user input, internal collaboration steps stay out of user records, and cancellation is distinct from infrastructure failure.
- **File and image attachments.** New sessions, continuations and `@` plans accept files through the plus button, drag and drop, or `file://` paths. Images show thumbnails, other files show their names and sizes, and imported files stay in a private local directory explicitly granted to the executor. Each file is limited to 20 MB.
- **Included from 2.10.0.** Type `/` in a new message or reply to search local skills per `@` mention and manage selections inline.

[Build or preview from source](#build-from-source) to try these features. The offline preview uses simulated skills and results. The 2.9.1 downloads below predate these changes.

## Try 2.9.1

**Antigravity CLI 1.6.2** · Select 按需批准 to review individual permission requests. If the interactive handshake fails, the prompt stays unsent. Turbo requires a verified version and explicit consent. Check any work completed before an earlier failure. Upgrading does not retry it.

| Download | First step | Requirements |
| --- | --- | --- |
| [Offline preview](https://github.com/mumufuyun/poly-hub/releases/download/v2.9.1-rc.1/Poly-Hub-Preview-2.9.1.zip) | Unzip and open `Poly-Hub-Preview.html` in a browser. All data and actions are simulated. | No account or installation required |
| [Mac app](https://github.com/mumufuyun/poly-hub/releases/download/v2.9.1-rc.1/Poly-Hub-2.9.1-macOS.zip) | Unzip and open `Poly Hub.app` on Apple silicon or Intel. | macOS 14+, Node.js 22+, Python 3.9+ |
| [Bohrium Science Space plugin](https://github.com/mumufuyun/poly-hub/releases/download/v2.9.1-rc.1/local-poly-hub-2.9.1.tgz) | In the Mac desktop app, choose 智能体广场 → 插件 → 添加插件 → 安装本地插件, select the TGZ file and enable it. | Python 3.9+ and either a compatible host brain-node or Node.js 22+ |

The [v2.9.1-rc.1 pre-release](https://github.com/mumufuyun/poly-hub/releases/tag/v2.9.1-rc.1) ships the app and plugin as version 2.9.1. Both include the local Poly Hub service. The Mac app is ad hoc signed and has not been notarized by Apple. macOS may block it. Before upgrading, save drafts, let tasks finish, close the old version and [back up your data](docs/install.md#本地数据). Avoid running different versions against the same database.

Install and sign in to at least one assistant for real tasks. On a fresh profile select assistants, choose **查找项目** and confirm the folders you want to see. **从空白开始** leaves native history out. Existing profiles keep their projects. Codex and Antigravity support a login status check. Verify the other assistants in their original clients. See [setup](docs/install.md) for history scope, SciX and desktop builds.

You can answer questions, approve actions, send follow-ups and pause or resume workflows. Available controls depend on the assistant and connection. Some requests can only be handled in the original client.

## 2.6.0

Select **回复** under an answer to continue in the native session that produced it. Select up to eight answers for the lead assistant to consider together. You can switch assistants, start a fresh session or use `@` before sending. Quoted replies provide context and grant no additional permissions.

## 2.5.1

The sidebar groups main and independent native sessions by project. Expand a main conversation to see its linked sessions. Edit or withdraw queued messages while a session is busy.

## Build from source

Poly Hub has a Chinese interface. Development and installation have been tested on macOS. Use Node.js 22+, npm, Python 3.9+ and the signed-in CLIs for the assistants you want to run.

```sh
git clone https://github.com/mumufuyun/poly-hub.git
cd poly-hub
npm ci
npm run preview
```

Open `preview.html` in a browser. The preview uses synthetic data and simulates requests locally.

For a fresh installation, choose one host.

| Host | Command | Where to open |
| --- | --- | --- |
| Codex | `npm run setup:codex` | Poly Hub in the custom sidebar |
| Antigravity | `npm run setup:antigravity` | Ask the assistant to open Poly Hub |
| DeepSeek Harness Desktop | [Local bundle](docs/install.md#deepseek-harness) | Poly Hub in the sidebar |

Kimi Code works as a session and task provider. The plugin identifier is `agent-hub`. Check existing installations before attempting an update.

## Run a workflow

Choose a lead assistant and try this message.

> Define acceptance criteria. Ask @Codex to implement the directory picker, then ask a second @Codex to verify it against the criteria. Summarize the changes and list unresolved issues.

On main, the lead plans up to eight steps. Multi-assistant or multi-step plans show a confirmation card before dispatch, where you can confirm, request a revised plan, or cancel. Missing verification evidence or a failed check leaves the workflow incomplete and visible in the summary. Click a result to inspect the corresponding native session. Use the assistant picker to hand off the next turn or **@ → 手动编排 → 并行** to compare independent answers.

## Opening files

Select a file in a conversation. Codex desktop chooses the viewer when it advertises local file opening. Antigravity uses its file pane. A cancelled or unconfirmed request never triggers a second launch.

DeepSeek Harness global panels have no bound conversation, so Poly Hub shows its own preview beside the chat. Press Esc to close it. The built-in preview reads supported files in the task directory. HTML stays static, Word and PowerPoint show text, and Excel shows cell values. PDF pages require Swift and PDFKit on macOS. Use the external-open button for full fidelity, interactive reports or larger files.

## Privacy

The hub reads local session indexes and transcripts and stores state and logs on the machine. Your selected CLIs may send prompts, files and shared history to their providers, incur charges or edit files. Native sessions retain their own history. Permanently deleting a native session also removes it from the corresponding assistant. Back up any records you need first. Extra model-based summarization is off by default. Multiple sessions can work in the same directory. Use separate copies when changes could collide.

This is an independent community project. Please remove private prompts, files, credentials and session identifiers from bug reports.

## License

Poly Hub is available under the [MIT License](LICENSE). Third-party dependencies retain their own licenses.
