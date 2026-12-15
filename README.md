# MindFerry 0.4.0

在同一台电脑上，把选中的 ZCode 或 Codex 桌面会话、记忆和项目带到另一端。使用 Tauri 2、Rust 和 React，界面运行在系统 WebView 中。Rust 负责桌面窗口和本地请求，随应用分发的 Python 适配器负责解析会话、备份和写入数据。

## 启动

从 GitHub Releases 下载与系统和处理器匹配的文件。正式安装包内含数据适配器，无需另装 Python。Windows 源码构建版可通过 **Start-MindFerry.cmd** 启动。请先在两个客户端完成初始化。向 ZCode 写入会话前，需在该客户端至少有一次普通本机对话以确定模型。

| 系统 | 架构 | 文件 |
| --- | --- | --- |
| Windows | x86_64 | NSIS 安装程序 `.exe` |
| Linux | x86_64、aarch64 | 每种架构提供 `.deb`、`.rpm` 和 `.AppImage` |
| macOS | x86_64、aarch64 | `.dmg`，将应用拖入「应用程序」后启动 |

Windows 使用 WebView2。Linux AppImage 需有可执行权限。当前原生会话导入主要在 Windows 的本机数据结构上验证，其他系统需要安装兼容的客户端并具有相同的数据布局。更新签名只用于应用内更新，当前构建未配置 Windows Authenticode 和 Apple Developer ID 公证。

## 设置与更新

点击左下角「设置」打开「关于」。第一行显示版本与「检查更新」，第二行可切换「自动更新」。首次运行默认开启，设置保存在本机。关闭后启动时不再自动检查、下载或安装，仍可手动检查并点击「立即更新」。自动下载期间关闭会阻止后续安装。已进入安装阶段时开关暂时不可用。

应用启动后检查 GitHub Releases 中的 `latest.json`。自动更新仅在空闲时安装，已选中待同步内容或正在同步时，可稍后手动更新。更新只传输发布清单和安装文件，不上传项目和对话。系统可能要求确认安装权限。尚无正式发布时会显示相应提示。

## 从 ZCode 远程设备同步项目

选择 **ZCode → Codex**，点击「刷新」。左侧文件夹表示本机项目，云图标表示远程项目。带红斜线的项目仍可查看名称和不可用原因，但不能同步。选中可用的云项目后，核对设备、来源目录和目标目录，点击「同步项目」。保持来源设备连接，完全退出 Codex，再点击「确认同步」。重开 Codex 查看项目。

| 来源 | Codex 中的项目 | 要求 |
| --- | --- | --- |
| SSH 服务器 | 远程主机下的原名项目 | 保持 ZCode 连接。优先复用已有 SSH 主机，否则登记主机名、用户、端口或 SSH 别名。首次登录可能需要自行配置 Codex 的 SSH 连接 |
| WSL | 本地项目 `ZCode-wsl-原项目名` | Windows 上发行版正在运行，项目可通过 `\\wsl.localhost\发行版\目录` 或 `\\wsl$\发行版\目录` 访问 |
| Docker | 本地项目 `ZCode-docker-原项目名` | 本机 Docker CLI、运行中的容器、可访问的本机绑定挂载。嵌套挂载按最具体的目录匹配 |

远程设备只同步项目登记，不复制项目文件、凭据、会话或记忆。挂载目录内的修改直接作用于原文件。Docker 内部卷、未挂载目录和远程 Docker 引擎不支持同步。已登记的目录复用现有项目并保留名称，不会覆盖用户自定义项目名。

设备项目来自 ZCode 的远程项目缓存。多根项目逐目录显示，跨设备同路径独立识别。检查服务器时只核对 ZCode 及其 SSH 子进程的现有连接与目标地址、端口，不主动登录。跳板、代理或系统权限限制可能导致无法确认连接。只有 ZCode 服务 URL 时，需有可关联的 SSH 配置或 Codex 中唯一匹配的 SSH 主机。设备状态变化后请刷新，确认同步时会再次核对。

## 从 ZCode 接续到 Codex

1. 点击「交换方向」切换到 **ZCode → Codex**，在左侧选择项目。每个目录单独列出，悬停可查看路径。
2. 单击会话标题查看正文，勾选要同步的会话。如需项目记忆，切换到「记忆」页逐条勾选。仅预览不会选择内容。
3. 点击「共享记忆」，核对目标、目录、新增会话、记忆和重复项。完全退出**接收端**，包括托盘和使用同一存储的后台进程。来源客户端可以保持打开。
4. 点击「确认同步」，等待本机备份和写入完成。重新打开 Codex，在相应项目中找标题以「来自 ZCode · 」开头的会话。

### 修复旧版只在「最近会话」显示的问题

0.2.1 会同时登记 Codex 桌面侧栏项目和会话归属。对于旧版导入的记录，请在 MindFerry 中选择原项目，勾选原来的会话和相同的记忆，检查确认页是否显示「修复 Codex 侧栏归属」及「新增 0 条会话」。完全退出 Codex 桌面端（本机进程可能显示为 ChatGPT）后确认修复，再打开 Codex。该操作保留原会话及后续对话。如果清单显示新增会话，请先核对源内容或所选记忆是否变化。

桌面侧栏信息保存在 `.codex-global-state.sqlite`。同步到 Codex 时，这个文件也会在写入前备份。若检测到已有的不同项目归属，程序会停止并保留原设置。

反向导入时选择 **Codex → ZCode**，退出接收端 ZCode。导入时不需要两端同时退出。若目标客户端仍在运行，MindFerry 会拒绝写入。若要同步正在进行的 Codex 对话，先等本轮完成再刷新。

| 操作 | 结果 |
| --- | --- |
| 不勾选任何内容，点击「同步项目」 | 在接收端登记同一个本机目录，已有项目按路径复用。不会迁移或复制目录中的文件 |
| 只勾选会话 | 各生成一条可继续的本机会话，保留用户与助手的文字及顺序 |
| 只勾选记忆 | 写入项目记忆，并生成一条可查看的「项目记忆」会话 |
| 同时勾选会话和记忆 | 将选中记忆写入目标并附在每条新会话开头，便于目标端在接续时读取 |
| 再次同步同一选择 | 已导入的相同版本会跳过。标题、正文或所选记忆变化时新增一份，保留接收端已有工作 |

这是手动、按方向的快照同步。再次选择反向导入的副本，会生成新的来源记录。没有持续监听、自动合并、跨设备传输或同步删除。多根项目逐个目录处理。项目名称冲突时，ZCode 会在新项目名后加路径摘要。插件、技能、MCP 及其他客户端属于后续阶段。

## 兼容范围和数据保护

- 使用当前本机版本的存储格式。Codex 读取 `state_5.sqlite` 及可见的已完成轮次，支持分页历史与带完成事件的旧版 JSONL。写入时在原生索引中登记新会话，生成 Codex 可恢复的兼容格式 JSONL。选中的记忆写入 `memories_1.sqlite` 的会话记忆表，关联到本批首条新会话。
- ZCode 交叉核对 `v2/tasks-index.sqlite` 和 `cli/db/db.sqlite`，写入本机项目、任务、会话和消息。项目记忆写入 `cli/memories/projects` 下该路径对应的独立 Markdown 文件。原有记忆索引不会被替换。两个客户端何时自动检索、重整或清理记忆由其自身决定。
- 同步的是可见文字。会跳过归档、已删除、子任务、工具调用、内部推理、附件和禁用记忆的 Codex 会话。无法确认回退边界的 ZCode 会话会给出提示。模型、权限、凭据和原始时间线不迁移。历史仅作参考，请重新核对授权。
- 客户端原生写入依赖其内部格式，升级后可能变化。导入前会检查接收端进程并备份目标数据库，写入时不覆盖已有会话。一次事务内出错会回滚并清理新建文件。意外断电和其他程序同时写入仍有风险。
- 默认使用当前用户下的 `~/.codex`、`~/.zcode` 和 `~/.mindferry`。备份在 `~/.mindferry/<项目摘要>/backups/<时间戳>-<接收端>-<标识>/`，完成窗口会显示具体位置。数据库备份可能包含其他项目内容，均为本机明文。请勿提交或公开备份。
- MindFerry 不上传对话。常见密钥会尝试遮盖，请检查预览。接收端继续对话时可能把内容传给其配置的模型服务。

### 恢复说明

每次实际导入前，应用会用 SQLite 在线备份接口保存相关库，并做完整性检查。`files.json` 记录原路径，`import.json` 记录本次新增的项目、会话和外部文件。若需要撤销单条会话，优先使用接收端自带的归档功能。整库恢复会影响同库所有项目及备份后的修改。必须先关闭接收端并另存当前数据库及关联的 WAL 文件，核对备份和原位置后再决定是否进行整库恢复。

## 用 GitHub Actions 构建和发布

工作流在 [Desktop release](.github/workflows/release.yml)。手动运行时默认只构建和验证。在 Actions 中选择该工作流，选择分支并保持 `publish` 关闭。成功后下载 `MindFerry-版本号-signed`，其中有九个安装包、两个 macOS 更新归档、更新签名、`latest.json` 和 `SHA256SUMS`。

发布正式版本前，保持 `package.json`、`package-lock.json`、`src-tauri/tauri.conf.json`、`src-tauri/Cargo.toml` 和 Cargo 锁文件中的应用版本一致。推送对应的 `v主版本.次版本.补丁版本` 标签会触发发布。也可以在匹配的现有标签上手动运行并开启 `publish`。全部构建和签名检查成功后才创建 GitHub Release。

签名步骤从 Actions Secret `TAURI_SIGNING_PRIVATE_KEY` 读取专用私钥，使用加密私钥时另配 `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`。客户端公钥和更新地址在 `src-tauri/tauri.conf.json`。私钥应单独安全备份。更换仓库或密钥前，需要为现有安装保留升级路径。

## 构建与测试

准备 Node.js、Rust MSVC 工具链、Visual Studio C++ 构建工具、WebView2 和 Python。在仓库根目录执行下列命令。

```powershell
npm ci
python -m pip install psutil==7.2.2
npm run desktop
python -X utf8 -m unittest discover -v
node --test tests/update.test.js
```

开发版在 `src-tauri/target/release/` 生成可执行文件与 `MindFerry.pyz`，需要本机 Python 3.11 或更高版本。构建安装包时，在 Python 3.12 环境中安装工作流指定的 PyInstaller 和 psutil，运行 `python tools/freeze.py`，再使用工作流中的 Tauri 命令。前端位于 `ui/`，桌面入口在 `src-tauri/src/main.rs`，远程设备适配器在 `mindferry/devices.py` 和 `mindferry/remote.py`。测试使用临时目录与模拟数据。

## 旧版只读接续工具

保留原有 Python 命令与 `MindFerry.pyw`，用于查看和导出 Markdown，不执行原生导入。命令默认使用当前项目目录，支持 `--project "D:\项目目录"`。

```powershell
python -X utf8 -m mindferry status
python -X utf8 -m mindferry list --to zcode
python -X utf8 -m mindferry read --to codex
python -X utf8 -m mindferry sync --all --full
python -X utf8 -m mindferry remember --text "本项目使用中文"
```

旧版共享记忆保存在项目摘要目录下的 `shared.md`，新版的「记忆」页可以选择导入。旧版快照是本机明文文件，清理来源不会自动删除已有快照。
