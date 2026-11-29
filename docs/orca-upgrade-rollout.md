# Orca 升级实施与发布记录

实施依据为 [P0–P6 开发计划](orca-upgrade-and-direct-plan.md)。每个阶段保存源码版本、候选产物、兼容性、实机或远端回读以及回滚证据。阶段产物按验证范围发布。

| 阶段 | 发布目标 | 状态 |
| --- | --- | --- |
| P0 基线和回滚 | 0.2.84 界面、0.2.83 原生包的回归与恢复记录 | 通过 |
| P1 运行时事件 | 0.2.85 后台候选，随后双端界面候选 | 试点验证通过，公开发布并入 P2 |
| P2 统一状态 | 0.2.85 完整候选，验证后逐端升级 | stable 已发布，现场核对通过 |
| P3 WebRTC 验证 | 独立 QA 包、状态目录和 Relay 测试房间 | 同 LAN、5G、IPv6 实测通过，真实对称 NAT 待验收 |
| P4 本地 Bot 与 Worker | 0.2.86 原生候选，完成接管和重启恢复后升级 | Windows/Android 5G 闭环通过，0.2.86 stable 已发布 |
| P5 直连集成 | 0.2.87 QA，有成功切换和 Relay 回退两类证据 | Windows 与实体 Android 5G 已通过 |
| P6 直连稳定化 | 0.2.87 原生发布，直连默认关闭 | 真机验收通过，0.2.87 stable 已发布 |

## P0 连接与会话边界

- `LogicalSession` 以主机安装标识、会话和进程代次绑定授权目标，持有当前物理路径、输出恢复游标及未确认命令。换路时在同一逻辑会话核对游标与回执后提交一次路径切换。
- `Transport` 管理连接、鉴权后的帧收发、RTT 和关闭。连接关闭通知逻辑会话重新选路与恢复。会话与命令的最终状态由 daemon 判定。
- `connection_generation` 沿用桌面 `HostConnection.generation` 的隔离语义。物理连接替换后，收帧、关闭和异步响应都需核对连接对象与代次。新旧路径并存时各有独立代次，只有已提交的路径可接受用户输入。
- `runtime_epoch` 随 daemon 启动更新。`process_generation` 随 CLI 实例更新。`history_epoch`、`stream_id`、`output_position` 由终端输出层维护。换路依照这些值决定续接或重取快照。

实现定位：[桌面 workspace](../src/supermonoagent/static/workspace.js)、[Android app.js](../android/assets/mobile/app.js)、[daemon](../src/supermonoagent/daemon.py)、[Hub](../src/supermonoagent/hub.py)、[线协议](protocol.md)。

## 性能指标定义

| 指标 | 计数口径 |
| --- | --- |
| `managedStatusRequests` | `managed_status` 请求成功交给连接发送的次数 |
| `managedStatusBytes` | 对应请求和响应的应用帧字节和，含五字节帧头，两种方向分别留样 |
| `managedEventsReceived` | 通过协商、连接和目标校验的 OP26 接收次数 |
| `managedEventGaps` | 需要回放或快照校准的修订序列缺口次数 |
| `managedReconciles` | 由初始连接、恢复或兜底触发的权威状态校准次数 |
| `managedLastEventLatency` | 客户端接收后至状态生效的耗时。跨机端到端 p95 单独用可校准的测试时钟测量 |
| `transportSwitches` | 成功提交的路径切换次数，按方向分别采样 |
| `directAttempts` | 用户显式发起且进入协商的直连次数 |
| `directFailures` | 直连协商因超时或失败退出的次数，用户取消单列 |

只保存计数、时间和错误分类。桌面 0.2.84 每 3 秒核对已打开的受管页签，Android 活动控制器每 2 秒安排下一次核对。混合版本验收分别保留各端的旧后台兼容频率。

## 兼容与发布检查

冻结工作树起点为 `327a9ba68558973d861601f8fc322a5888ff2d46`，发布基线见 [0.2.84 界面](release-0.2.84.md) 和 [0.2.83 原生包](release-0.2.83.md)。在独立端口与状态目录分别运行旧、新后台，加载对应版本的完整资源包。

| 组合 | 核对项 |
| --- | --- |
| 旧客户端 + 旧后台 | 建连、目录、OP24 查询、权限处理和断线恢复，留存频率、流量、PONG 和主线程基线 |
| 旧客户端 + 新后台 | 建连通过；保留原 OP24 轮询；捕获确认没有 OP26 / OP27 |
| 新客户端 + 旧后台 | 建连和旧功能通过；按缺失能力启用原频率的轮询；捕获确认没有新帧 |
| 新客户端 + 新后台 | 按能力验证各端订阅、恢复、晚到帧和重复回执，抽查十个桌面空闲页签 |
| delegated + 中继 | 授权目标可用，撤权断开，同房间其他所有者的事件和会话不可见 |

```powershell
$relay = @(rg --files tests -g 'test*relay*.py')
python -m pytest -q @relay tests/test_protocol.py
$managed = @(rg --files tests -g 'test_managed*.py' -g 'test_workspace_managed.py' -g 'test_android_managed.py')
python -m pytest -q @managed
node --test tests/managed-client.test.cjs tests/workspace-managed.test.cjs tests/android-managed.test.cjs
```

P0 在项目虚拟环境的独立状态目录执行。中继与协议 127 项、23 个子测试通过。托管后端和桌面、Android 浏览器回归 158 项通过。JavaScript 49 项通过。

真实 Edge、隔离 Relay、daemon 和 SQLite 上的 10 页签运行 600.005 秒。测试 Provider 通过既有夹具模拟。共 2,000 次 `managed_status` 请求，1,447 次返回 `busy`。应用帧请求 587,175 字节、回复 383,472 字节。40 次 PONG 无丢失，p95 为 3.548 ms。期间重连和 50 ms 以上主线程长任务均为 0。daemon 侧十个会话均 ready，桌面仍有五个显示未知。P1 的批量校准需避免旧版同步轮询造成的队列竞争。原始记录在主工作树 `.omx/artifacts/orca-p0-baseline/baseline.json`。

## P0 发布服务器与回滚材料

- 默认 HTTPS 通道公开的签名界面为 0.2.84。Windows 原生更新为 0.2.83。Android 已归档原签名 APK 为 0.2.83（code 85）。清单签名、双端资源字节、Windows 安装目录与 Android APK 签名均已复验。
- 通过现有发布密钥和固定主机密钥只读核查 Linux 发布服务器。`sma-relay.service` 为 `active/running`，公网 `/health` 返回 HTTP 200。服务器磁盘上的 stable 界面和 Windows 原生清单 SHA-256 与公网回读一致。
- 回滚包、完整 SHA-256 与恢复步骤保存在主工作树 `.omx/artifacts/orca-p0-rollback/`。隔离更新存储已验证双端资源从 0.2.84 恢复至 0.2.83，并保留已接受的最高发布序号。全局 UI 恢复需用保留快照构建签名新序号。Android 一旦启用更高 versionCode，原生恢复需用同签名、更高 versionCode 的恢复包保留数据。
- 实体 Android 16 已从 0.2.78（code 80）同签名覆盖升级至 0.2.83（code 85），原首次安装时间保留。设备读回安装包 SHA-256 与留档 APK 完全一致，冷启动成功，界面显示 0.2.84，终端显示「已连接」。
- Windows 签名安装包 0.2.83 在隔离目录完成安装，独立 daemon `/health` 返回 200，实际 WebView2 加载工作区和编辑器。现有桌面进程继续运行。
- 远端、Android 实机和 Windows 原生回读在主工作树 `.omx/artifacts/orca-p0-native/`。本步骤发布基线记录，产物版本沿用本节已验证的 stable。

## P0 跨网闭环

Windows 测试 daemon 在现有家庭 Wi‑Fi 的 WLAN 接口上建立 TLS 上联，经过阿里云现有 Relay 的一次性测试房间。实体 Android 使用默认蜂窝链路和 NR，无 ADB 数据转发。ADB 仅控制原签名应用的实际 WebView。手机向隔离 CMD 提交单次计算，看到 `95540`，重连后仍能读回。同一终端在 Windows 留有两次实际查看端 HELLO、对应订阅以及一次完整提交。Windows 默认路由为 Meta，本次测试只绑定了测试 socket。证据位于主工作树 `.omx/artifacts/orca-p0-closed-loop/` 与 `.omx/artifacts/orca-p0-native/phone-loop.json`。

独立实测的 Codex 0.167.0 验证了一次真实受理、同一 nonce 回执、完成状态和唯一最终回复。Claude Code 2.1.310 已验证实际启动与持久回执，模型轮次返回 `provider_turn_failed`。这两次 Provider 测试使用隔离的本机 daemon，与三端 CMD 验证分别留证。

## Ewan 独立诊断

Ewan 的探测继续单列。以 `probe-short.json` 的 HELLO/PONG 和 `server-monitor.json` 的中继队列、daemon 指标为分段证据。证据目录为主工作树 `.omx/artifacts/ewan-latency-20261128/`。

## P1 运行时事件试点

- 新旧端通过 HELLO 协商 OP26。状态事件随 OP16 订阅授权，25 ms 合并，在同一会话保留 128 条修订。缺口走权威状态校准。权限详情按需走 OP24，提交用持久 nonce 回执去重。旧后台保留桌面三秒、Android 两秒轮询。
- 同款隔离 Edge/Relay/daemon 测试连续 600.016 秒。十个页签各成功校准一次后保持 ready，周期 `managed_status` 从 2,000 次降至零。40 次 PONG 全部返回，p95 由 3.548 ms 降至 3.050 ms，长任务和空闲重连均为零。全部帧字节总量下降 11.8%，下行增长 29.1%，仍有 916 次其他 OP24 请求。对话记录阅读器的查询留给后续验证和优化。证据为主工作树 `.omx/artifacts/orca-p1-performance/p1-performance.json`。
- 家庭 WLAN 经阿里云 Relay 到实体 Android 5G NR 的独立试点使用真实 Codex 0.167.0。手机发送一次结构化请求，收到三个 OP26 事件。重连带修订 5 的游标，SQLite 读回一条输入和一条符合预期的最终回复。试点房间、临时凭据和手机 QA 数据已清理，QA APK 保留在独立应用中。
- 在同一真实网络拓扑上用合成 Provider 测两轮，共记录 60 次权限、30 次完成和 30 次失败状态。按最近秩计算的端到端可见 p95 分别为 196.391、186.154 和 217.146 ms，均优于 300 ms。原首轮 462.433 ms 慢样本保留，Windows 到发出 22.251 ms，其余 440.182 ms 发生在发出后至手机可见之间。证据为主工作树 `.omx/artifacts/orca-p1-release/wan-latency-pooled.json`。
- Windows 0.2.85 签名安装包完成隔离原生安装、daemon 启动和 WebView2 启动。Android 独立 QA 0.2.85（code 86）已安装并读回 APK SHA-256。云端试点目录已接收双端签名界面、Windows 安装包及 Android QA APK，逐项哈希一致。证据在主工作树 `.omx/artifacts/orca-p1-release/`。公开 stable 为界面 0.2.84、原生 0.2.83。
- 真实 Edge、隔离 Relay、daemon 和 SQLite 的混合版本矩阵验证了 0.2.84 界面配新后台，以及新界面配 0.2.84 后台。两组 7 秒内各发两次旧状态查询，OP26 均为零，均收到一次关联原 nonce 的持久回执。证据在主工作树 `.omx/artifacts/orca-p1-mixed/matrix.json`。
- JavaScript 全量 215 项通过。冻结 P1 的 Python 全量结果为 2074 通过、155 跳过、25 失败，另有 72 个子测试通过。已在原 0.2.84 对照失败入口，并在 P2 修正测试操作。三项 Windows Cursor `block` 与 `bar` 的断言差异在原 0.2.84 和 P2 均重现，沿用该方向的基线边界。原始摘要为主工作树 `.omx/artifacts/orca-p1-release/full-pytest-summary.txt`。

## P2 状态归属与恢复

P2 从试点提交 `eee23f953c13d19a40acede4d758ef897bd5ecf7` 开始，在 `codex/orca-p2-runtime-state` 工作树独立验证。冻结起点的后端事件和 Hub 测试 6 项、共享控制器测试 36 项通过。

- 目录、控制查询和运行时事件共用同一份状态投影。每份投影绑定原进程代次，变更后只生成一次。旧投影到达时保留较新的修订。事件继续携带有界的公开字段，权限详情由授权 OP24 查询。
- 两个独立 Windows daemon 进程使用同一个隔离 SQLite。首个进程在托管轮次进行中终止，第二个进程保留准确的原输入和持久 nonce 回执，发布新的 `runtime_epoch`。协商客户端读回 `runtime_verification: unverifiable`，旧端继续收到 `ambiguous`。SQLite 完整性通过，重启后台保留日志与回执，避免补写退出状态或重发任务。证据为主工作树 `.omx/artifacts/orca-p2-restart/restart.json`。
- 托管、Relay、协议与客户端回归 283 项及 23 个子测试通过。三个旧版历史测试按正常界面入口展开工具栏后通过原断言。Windows 0.2.85 签名候选在独立目录实测安装、daemon 与 WebView2 启动。
- 同一套 Android QA 前端经 5G NR、阿里云 Relay 和家庭 WLAN 连接精确 P2 后台源码。实际 Codex 保存一条输入和一条准确最终回复，重连携带修订 5，无重复提交。重开同一物理试点 SQLite 后原回执和最终回复仍可读，运行状态保持未核实。房间和临时数据已清理。
- 云端独立 P2 目录完成签名 Windows 安装包与双端界面暂存、SHA-256 读回。隔离更新存储两端均实测 0.2.84 → 0.2.85 → 恢复原 0.2.84 字节，防回退序号保留。证据在主工作树 `.omx/artifacts/orca-p2-release/`。
- 真实 Windows 签名安装器在隔离目录完成 0.2.83 → 0.2.85 → 0.2.83，两次切换期间已连接的测试 daemon 保留原进程，并回复 PONG。重启恢复版后仍使用原安装标识和状态目录。记录为 `.omx/artifacts/orca-p2-release/native-recovery/verification.json`。
- Android 历史、刷新、多主机、界面重载和真实 Codex 输入测试通过可见按钮进入工具栏。合并重跑 14 项通过。保留一条较早的 Codex 合并输出回显超时记录，0.2.84 和 P2 同一组合分别重复 6 次均通过，具体原因仍待确认。跨设备接管、方向键建议和本地全屏归档的原版失败也已复现，并通过正常可见的工具栏或非原生翻页会话重新验证。
- 在 0.2.84 与 P2 均复现两类测试时序问题。回执丢失测试只在故意丢回执时缩短等待。权限到期测试等待实际持久撤回完成，再断言旧权限已撤销。对延迟注入和原三项断言均完成复测。
- P2 的实际 Edge 混合版本三组通过，旧 UI/新后台及新 UI/旧后台保留轮询，新版组合空闲零状态查询。公开发布工具 60 项通过，1 项按环境条件跳过。
- 三十分钟稳定性测试验证十个页签 1800.010 秒保持就绪，周期 `managed_status`、空闲 OP26、重连和主线程长任务均为零。120 次 PONG 全部返回，p95 为 2.627 ms。31 个采样点中，状态轨迹数量和保留事件数量均为 10，队列为空。空闲结束后 10 个测试轮次各派发一次，产生 33 个 OP26，并重连恢复。证据为主工作树 `.omx/artifacts/orca-p2-soak/p2-soak.json`。
- Python 全量原始结果为 2080 通过、155 跳过、22 失败，另有 72 个子测试通过。其中 19 个在已修正的旧界面入口或测试时序下通过复测，三项 Cursor 光标断言仍与 0.2.84 相同。一次 PTY 测试退出警告在同一用例的基线和候选重跑中均未再出现。原始记录为 `.omx/artifacts/orca-p2-release/full-pytest.xml`。

### 0.2.85 stable 现场发布

- 阿里云先切换 Windows 完整程序，再切换两端的签名界面。已从公网回读 Windows 安装包和两个界面 ZIP，与候选文件逐字节一致，并核对签名。Relay `active/running`、重启计数 0，公网 `/health` 返回 200。
- 本机 Windows 默认安装从 0.2.36 升到 0.2.85。原配置指向已不存在的凭据文件，经同状态目录的现有凭据完成只读 owner HELLO 核验后修复路径，原凭据字节、状态目录和三条已运行进程均保留。证据为 `.omx/artifacts/orca-p2-release/windows/desktop-install.json`。
- 实体 Android 经 5G NR 激活并显示签名 UI 0.2.85，原生为 0.2.83（构建 85）。原房间已不在授权发现结果中，用同一保存凭据重新发现三个可用房间，并选择经本机只读核验的 Windows 房间，实际显示「已连接」。证据为 `.omx/artifacts/orca-p2-release/android-stable-readback.json`。

## P3 独立 WebRTC 技术验证

- Windows 家庭 WLAN 与实体 Android QA WebView 完成 UDP、ICE、DTLS 和 SCTP 合成回显。启用 mDNS 查询的 Pion 在同 LAN 无 STUN、WLAN 到 5G 两个场景准确回显 47 字节，单次回显往返分别为 6.323 和 45.516 ms。独立 IPv6-only 探针的实测为 49.981 ms。三个试验所选路径均为 IPv6，TURN 配置为空。ADB 只承载控制，DataChannel 承载合成回显。证据为主工作树 `.omx/artifacts/orca-p3-webrtc/p3-summary.json`。
- 初始 Pion 同 LAN 测试的 SDP 已有 8 个 host 候选，ICE 最后失败。将试验探针的 mDNS 调整为 QueryOnly 后，同一物理 WLAN 通过，并复查 5G。aiortc 在实际同 LAN 通过，在 WLAN 到 5G 的两次尝试超时。Pion 的实际 IPv4-only 尝试也超时，关闭试验后 Relay 仍可用。
- Pion 暂定为可选 sidecar 候选。校验的 Windows 单文件样本为 10,597,888 字节，aiortc 对照单文件为 49,412,219 字节，两者均实测本机回显。正式签名和安全软件兼容留在原生交付验收。对照来源为 [Pion API](https://pkg.go.dev/github.com/pion/webrtc/v4) 和 [aiortc API](https://aiortc.readthedocs.io/en/stable/api.html)。
- Windows 绑定实际 WLAN 后，两处公开 STUN 地址均未返回有效 IPv4 UDP Binding 响应。5G 手机在相应 WebView 试验仍产生 srflx 候选。结果只界定本次客户端路径，不判定运营商的 NAT 类型。[Cloudflare STUN 文档](https://developers.cloudflare.com/realtime/sfu/get-started/connection-patterns/) · [WebRTC STUN 样例](https://webrtc.github.io/samples/src/content/peerconnection/trickle-ice/)。
- 两端地址和端口相关映射、过滤的对称 NAT 模型在 Pion 进程内仿真。两端收到 STUN 响应，对照组完成回显，对称模型的直连在约 6 秒内超时。P3 已有真实直连成功和失败后 Relay 可用的证据，按原退出条件进入 P4。真实对称 NAT 的设备样本留在直连交付的覆盖记录中。证据为 `.omx/artifacts/orca-p3-webrtc/native-comparison/synthetic-nat-test.log`。
- 两个 QA 测试房间清理后，以原凭据查找结果均为零，临时凭据和状态已清理。手机 Wi‑Fi 恢复原关闭状态，正式 App 通过 5G 显示已连接。业务继续使用已经发布的 0.2.85 stable。

## P4 本地 Bot 与 Worker

0.2.86 候选在 `codex/orca-p4` 工作树实现。Windows 和 Android 共用 Bot 面板。任务内容经用户确认后，主机从已提交的 Git HEAD 创建独立 worktree。WorkItem、Worker、attempt、接管状态和重试回执由主机持久保存。重启时无法核实的运行中进程标记为 `unverifiable`。客户端可查看 worktree、差异和对应的受管会话。

- 家庭 WLAN 经阿里云 Relay 的独立房间测试通过。测试在启动 ACK 未读时断开，重连后以同一 nonce 读回同一个 Worker 和 attempt。用户接管、交还与旧 nonce 重放均符合预期。隔离环境运行真实 Codex 0.167.0 app-server，模型端响应由本机合成服务提供。证据见 `.omx/artifacts/orca-p4-release/loop/windows-remote-viewer.json`。
- Windows 本机测试验证了 worktree 内文件写入、任务结果持久化以及重启后读回回执且没有新会话。证据见 `.omx/artifacts/orca-p4-release/loop/windows-local-preflight.json` 和 `.omx/artifacts/orca-p4-worker-sandbox-smoke.json`。
- 67 项 P4 定向回归通过。签名 Windows 0.2.86 安装包在隔离目录完成安装、WebView2 启动和 Bot/Worker 协议验证。Android 0.2.86 独立 QA APK（构建号 89）通过签名验证。证据见 `.omx/artifacts/orca-p4-release/windows-final/windows-smoke.json` 和 `.omx/artifacts/orca-p4-release/android-qa-89/`。
- 全量回归首次通过 2122 项、跳过 155 项，另有 72 个子测试通过。3 项 Windows 终端外观断言在 P3 基线 `1a2846c` 同样失败。按现有块光标、Hermes 高亮和末次选择语义校正测试预期后，原失败用例及相邻回归共 8 项通过。
- 从签名 APK 读取实际封装的界面资源，用 390 像素宽的 Chromium 经 WebSocket 连接隔离主机。创建、批准、接管、重连保留控制权、交还与工作树查看均通过。证据见 `.omx/artifacts/orca-p4-release/loop/android-packaged-browser.json`。
- Windows 验收房间到期退出，凭据与临时状态已清理。授权目录返回空列表，Relay 健康检查返回 HTTP 200。证据见 `.omx/artifacts/orca-p4-release/loop/windows-summary.json`。
- 首版 Worker 使用经版本校验的 Codex 0.167.0。真实进程测试单独提供了该版本，本机日常 CLI 环境仍需确认匹配的 app-server 可用。Windows Claude Worker 的隔离策略暂不支持。
- Android 0.2.86 独立 QA（构建 89）经 5G NR、阿里云 Relay 和 Windows 家庭 WLAN 完成创建、确认、启动、接管、普通重连保留控制权及交还。主机重启前后读回同一 Worker、worktree 和最终答复，恢复后没有新会话。旧客户端遇到 Relay 房间暂时消失时收到 4001，停在重连之前。证据见 `.omx/artifacts/orca-p4-release/loop/android-first-runtime-reopen.json`。
- Android 客户端现在等待同一连接范围的 Relay 目录确认房间恢复，并只发起一次新的认证握手。真实 Relay 测试覆盖房间退场与重新注册，15 项 Python 集成和 215 项 Node 回归通过。正式 Android 0.2.86 APK（构建 88）的证书与手机上原有正式应用一致。
- 修复版独立 QA（构建 90）用同一部手机和 5G NR 复验通过。主机故意下线后重新注册，手机无需点击重连便建立新连接，并打开同一个 Worker 的已完成记录及工作树。主机从同一 SQLite 读回同一 Worker 与 attempt、唯一最终答复，重启没有创建新会话。证据为 `.omx/artifacts/orca-p4-release/loop/android-5g-worker.json`、`windows-runtime-reopen.json` 和 `windows-summary.json`。

### 0.2.86 stable 现场发布

- 阿里云已发布 Windows 安装包、双端 UI 与正式 Android APK。公网回读的两份清单和四种产物均与本地候选逐字节一致，Relay 健康检查为 200。证据为 `.omx/artifacts/orca-p4-release/production-release.json`。
- Windows 本机安装指针切至 0.2.86，保留原主机 PID、状态和现有三个会话。本机已校验并安装 Worker 依赖的 Codex 0.167.0 到对应的独立版本目录。正式安装的可执行文件在隔离状态目录完成真实 Codex Worker 工作树写入和幂等回读，模型端使用合成响应。仍在运行的旧 daemon 尚未协商 Worker，切换需等会话退出。证据为 `.omx/artifacts/orca-p4-release/windows-final/desktop-production-install.json`、`desktop-installed-worker.json` 和 `provider-readback.json`。
- 正式 Android 同签名升级完成，回读原生 0.2.86（构建 88）和签名界面 0.2.86。经原有凭据重新选择经核对的 Windows 房间，5G NR 显示已连接。证据见 `.omx/artifacts/orca-p4-release/android-stable-readback.json`。

## P5 直连集成

0.2.87 QA 在 `codex/orca-p5` 工作树开发。客户端冷启动使用 Relay，用户从菜单手动尝试直连。宿主需显式配置 Pion 响应器和可选 STUN。未启用或未兼容协商的连接沿用原 Relay 流程。

- OP27 通过既有 Relay 授权连接交换信令。一次性票据绑定已验证的房间、发起连接、主机运行代次和实际 Pion 对端。备用直连先完成 HELLO、目录核对、历史订阅与稳定性测量。用户显式确认后启用输入，断开时重新走 Relay。账号委托连接和其他未协商的客户端维持原路径。
- Windows 工作台实测菜单切换、直连中输出、断线回退，以及同一会话输出游标连续。另一个 Windows 查看端经真实阿里云 Relay 完成信令，Pion 直连成功，另外一个 Relay 查看者持续收到 PONG。该同机 Windows 对照的 Relay RTT 约 101.3 ms，Direct RTT 约 2.35 ms。证据见 `.omx/artifacts/orca-p5-release/loop/windows-cloud-direct.json`。
- 38 项 Python 定向回归、236 项 Node 测试及 3 项 Go 测试通过。复核发现备用连接保持原订阅时会跳过切换间隙的输出。正式接管前清除预读订阅，接管后从最新 Relay 游标重订阅。交接修正后复跑 15 项直连 Python 和全部 236 项 Node 测试通过。签名 Windows 包在隔离目录完成安装与 WebView2 启动。
- 从构建 92 的签名 APK 载入原界面资源，使用窄屏 Edge 与真实 Pion 验证手动切换、强制断线和自动回退。宿主关闭时排空响应器输出并等待正在取消的启动任务退出。最新直连 Python 测试 18 项通过。真实手机验收仍使用后续 5G 闭环。
- 实体 Android 签名 QA 构建 92 经 5G NR 到 Windows 家庭 WLAN 通过。冷启动使用 Relay，尝试期间中继仍可用。应用 RTT 读数为中继 117 ms、直连 62 ms。用户确认切换用时 164 ms。强制关闭直连后，930 ms 内回到 Relay，保留同一终端与历史，且没有再次发起打洞。证据见 `.omx/artifacts/orca-p5-release/loop/android-direct-5g.json`。0.2.87 产物仍处 QA，stable 使用 0.2.86。

## P6 稳定化与发布预检

- 混合版本验证覆盖旧客户端与启用直连的新主机、新客户端与默认关闭的主机，以及双方协商。无权或不同房间的查看端无法影响发起端的尝试。取消、超时、并行 Relay 查看和 Worker 同一回执均有回归覆盖。

- 窄屏和窗口尺寸变化、后台挂起、Relay 优先恢复、ICE 失败和迟到信令丢弃的自动化回归通过。实体手机进入后台时关闭 Direct，返回 QA 应用可经 Relay 打开原终端和历史。强制重开独立 QA 进程，也从 Relay 找回原终端和历史。实际休眠断开已观测。最后一次唤醒后，安全锁屏等待用户解锁，同一房间保留至本轮试验期限。记录为 `.omx/artifacts/orca-p6-release/physical-android-lifecycle.json`。
- 使用当前 Pion 源码离线构建 UDP4-only 测试件，重复构建字节一致。对称 NAT 虚拟拓扑和对照组复跑通过。实际 5G 的 IPv4-only 对照约 6.56 秒完成直连准备。改为不可达 STUN 后约 10.19 秒超时，原会话继续走 Relay，且未自动重试。记录为 `.omx/artifacts/orca-p6-release/physical-android-ipv4_nat.json` 和 `physical-android-unreachable_stun.json`。
- 实体手机从 5G NR 切至已核对的 Windows 家庭 Wi-Fi，再回到 5G NR，原终端可用，直连仍保持。手机网络恢复测试前设置。证据见 `.omx/artifacts/orca-p6-release/physical-android-network-flip.json`。
- 原生 Windows 签名包在隔离目录完成 0.2.86 → 0.2.87 → 0.2.86。切换期间已连接的 daemon 保持原进程并回复 PONG。安装标识和凭据保持一致，两个版本默认均使用 Relay。证据见 `.omx/artifacts/orca-p6-release/windows-rollback/verification.json`。
- 经真实阿里云测试房间重开隔离 Windows 主机。旧 Direct 关闭，原安装标识和房间恢复，运行代次与终端进程代次更新。约 3.8 秒后收到新 Relay PONG。试验房间及凭据已回收。证据见 `.omx/artifacts/orca-p6-release/loop/windows-reopen-direct.json`。
- 30 分钟本机 Relay 稳定性测试完成。10 个托管页签保持就绪，空闲固定状态查询、运行态事件、重连和浏览器错误均为零。结束后 10 轮测试提交各派发一次。证据见 `.omx/artifacts/orca-p6-release/relay-soak.json`。
- 带诊断输出的全量重跑完成，2149 项通过、155 项跳过、72 个子测试通过。混合版本和直连定向回归在提供真实签名 APK 与 Pion 可执行文件后，39 项及 5 个子测试通过。证据见 `.omx/artifacts/orca-p5-release/p6-full-pytest.xml` 和 `.omx/artifacts/orca-p6-release/targeted-regression.xml`。
- Android 正式 0.2.87 原生包（构建 89）、Windows 原生包及双端签名 UI 已上传阿里云隔离候选目录，六份产物逐项哈希一致。stable 两份清单保持原字节，Relay 健康检查为 HTTP 200。证据见 `.omx/artifacts/orca-p6-release/remote-qa-staged.json`。

### 逐项复核补齐的功能

- 双端记录实际直连尝试、失败、主动取消和按方向的切换次数。备用通道历史预读、主机建立回应、Relay 与 Direct RTT 及切换至新目录的等待分别留证。
- 协商了 OP26 的托管记录阅读器在打开、重连和收到运行事件时刷新。连续事件合并，空闲停止固定 OP24 健康查询。旧后台与原生会话沿用既有刷新策略。
- 本地 Bot 提交手动任务时绑定主机上的 `SOUL.md` 与 `MEMORY.md`。批准界面展示冻结材料，启动事务核对版本。已审阅材料随 Worker 请求走，日志保持任务原文。所有者可独立分页查看已受理输入与已确认答复。使用真实 0.2.86 模块验证了回滚仍可读同一数据库，带上下文待审批任务无法在该版本启动。真实 Codex 请求使用隔离模型测试服务。证据见 `.omx/artifacts/orca-p6-verified/loop/worker-context-native.json`。
- Windows 安装版通过显式本地配置启用可选直连。缺失组件和错误配置保持 Relay 启动。备用直连收到经授权目录与实际历史回放，并核对输出位置后才可进入切换。关闭备用订阅后，接管方使用最新游标继续读取。
- 签名 APK 构建 94 的 5G 实体复测通过。历史校验约 580 ms，切换约 178 ms，断开后约 1.24 秒恢复同一 Relay 终端，计数分别为一次尝试和两个方向各一次切换。证据见 `.omx/artifacts/orca-p6-verified/loop/android-direct-5g.json`。
- 最新 30 分钟稳定性复跑通过，10 个托管页签保持就绪，空闲 OP24 查询、OP26 事件及重连全部为零。244 项 Node 测试通过。Python 全量首轮 2161 项通过、155 项环境跳过、72 个子测试通过，Android WebGL 性能用例与桌面历史手势用例各有一次失败。两项隔离复跑均通过，桌面测试现为每种手势建立独立历史场景，产品字节保持一致。全量与复测 XML 分别保存在 `.omx/artifacts/orca-p6-verified/final-full-pytest.xml` 和 `final-failure-retest.xml`。
- 最新 Windows 原生包在隔离环境安装、鉴权、直连显式启用及回滚通过。实体 Android 构建 94 在 Wi‑Fi 环境休眠时关闭直连。所有者正常解锁后，经 Relay 回读同一测试房间的原终端与历史。试验房间、凭据和临时状态已清理。证据见 `.omx/artifacts/orca-p6-verified/physical-android-lifecycle.json`。

### 0.2.87 stable 现场发布

- 阿里云 stable 已切换到 0.2.87。Windows 与 UI 两份清单、Windows 安装包、双端签名 UI 和 Android 原生 APK 均从公网逐份回读，字节与验证通过的本地产物一致。Relay 健康检查返回 HTTP 200。证据见 `.omx/artifacts/orca-p6-verified/production-release.json`。
- 本机 Windows 安装指针由 0.2.86 切换至 0.2.87。安装配置、凭据、后台 PID 和正在运行的三个会话保留。现有后台继续承载这些会话，新后台待会话退出后切换。证据见 `.omx/artifacts/orca-p6-verified/desktop-production-install.json`。
- 手机完成正式 Android APK 同签名更新，回读原生 0.2.87（构建 89）和签名界面 0.2.87。使用原有保存凭据重新连接并核对 Windows 房间，经 Wi-Fi 显示已连接。证据见 `.omx/artifacts/orca-p6-verified/android-stable-readback.json`。
