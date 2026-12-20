# Poly Hub

Keep local **Codex, Antigravity, Kimi Code and DeepSeek Harness** sessions together by project. Switch the assistant for the next turn, or use `@` to delegate steps while keeping the original assistant in charge of the conversation.

[中文](README.md) · [Installation details](docs/install.md) · [Development](CONTRIBUTING.md) · [2.5.1 offline preview](https://github.com/mumufuyun/poly-hub/releases/download/v2.5.1/Poly-Hub-Preview-2.5.1.zip) · [MIT](LICENSE)

![Poly Hub with a synthetic conversation and two mentioned assistants](docs/workspace.png)

## 2.6.0

Select **回复** under an answer to continue in the native session that produced it. Select up to eight answers for the lead assistant to consider together. You can switch assistants, start a fresh session or use `@` before sending. Quoted replies provide context and grant no additional permissions.

## 2.5.1

The sidebar groups main and independent native sessions by project. Expand a main conversation to see its linked sessions. Edit or withdraw queued messages while a session is busy.

## Try it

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

Each mention creates a step. The lead plans and summarizes. Click a result to inspect the corresponding native session. Use the assistant picker to hand off the next turn or **@ → 手动编排 → 并行** to compare independent answers.

## Opening files

Select a file in a conversation. Codex desktop chooses the viewer when it advertises local file opening. Antigravity uses its file pane. A cancelled or unconfirmed request never triggers a second launch.

DeepSeek Harness global panels have no bound conversation, so Poly Hub shows its own preview beside the chat. Press Esc to close it. The built-in preview reads supported files in the task directory. HTML stays static, Word and PowerPoint show text, and Excel shows cell values. PDF pages require Swift and PDFKit on macOS. Use the external-open button for full fidelity, interactive reports or larger files.

## Privacy

The hub reads local session indexes and transcripts and stores state and logs on the machine. Your selected CLIs may send prompts, files and shared history to their providers, incur charges or edit files. Native sessions retain their own history. Permanently deleting a native session also removes it from the corresponding assistant. Back up any records you need first. Extra model-based summarization is off by default. Multiple sessions can work in the same directory. Use separate copies when changes could collide.

This is an independent community project. Please remove private prompts, files, credentials and session identifiers from bug reports.

## License

Poly Hub is available under the [MIT License](LICENSE). Third-party dependencies retain their own licenses.
