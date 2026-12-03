# 中心分析隔离候选

以 0.2.87 发布回读提交 `c8ea22c` 为基线。开发在 `codex/central-agent` 工作树进行，原计划发布证据见 [Orca 升级记录](orca-upgrade-rollout.md#p6-稳定化与发布预检)。

## 候选范围

- 项目巡检、单窗口运行状态和用户问答使用同一套结构化证据。Hub 仅投影本机已授权房间且工作目录准确匹配的会话，最多五个。
- 桌面发送前展示实际模型输入。Gemini 适配器仅发送确认的问题和白名单状态字段。Android 查看同一结果和定位会话。部署候选前应通过主机单独确认数据上传安排。
- 请求用 RuntimeStore 的 nonce 和单飞队列处理，重连只查询原记录。证据变化后，读取会返回过期状态。已打开的面板收到关联运行事件或会话目录变化时刷新。
- 模型只生成结论和建议。执行仍经过原 Bot/Worker 的独立 WorkItem 和用户确认。运行期间退出或超时保留请求回执，模型是否已处理由外部服务决定。
- SQLite 保留请求标识和状态，提示词与结果留在进程内。重启后结果需重新确认，任何旧请求都不会自动重发。

## 受信主机配置与停用

候选默认关闭。授权试点启动专用 daemon 时，使用进程局部环境设定 `SUPERMONO_COORDINATOR=1`、`SUPERMONO_COORDINATOR_PROJECT`（绝对工作目录）、`SUPERMONO_COORDINATOR_MODEL` 和 `SUPERMONO_COORDINATOR_GEMINI_KEY`。后者由受信启动器注入，daemon 初始化时从继承环境移除。可用 `SUPERMONO_COORDINATOR_ROOM` 固定一个已存在的所有者房间，未设置时选择所有者的主房间。密钥无需通过网页、Android、聊天或启动参数输入。

在该 daemon 的状态目录创建 `coordinator.disabled` 后，中心服务隐藏能力并拒绝新分析。已发出的 HTTP 请求由服务端继续处理的可能性无法撤回。验证后重新启用需启动新的专用 daemon 进程。兼容现有 RuntimeStore，回滚无需删除存储记录。

## 候选之外的执行配置

| 执行器 | 上游 | 接入和验证 |
| --- | --- | --- |
| Claude Code | DeepSeek API | 官方支持 Anthropic 兼容端点。用独立 Worker 进程配置和白名单端点，分别验证会话恢复、工具权限与模型映射。 [DeepSeek 接入指南](https://api-docs.deepseek.com/zh-cn/quick_start/agent_integrations/claude_code/) |
| Claude Code | GLM Coding Plan | 智谱提供 Claude Code 接入指南。个人编程套餐、团队编程套餐与标准 API 密钥分别管理。Worker 独立注入对应套餐密钥。 [智谱接入指南](https://docs.bigmodel.cn/cn/coding-plan/tool/claude) |
| Antigravity CLI | Google Antigravity | 通过官方运行时执行，独立核验账号用途、文件和命令权限、逐任务隔离及退出。个人额度不得共享，CLI 不用作外部裸推理后端。 [Antigravity 条款](https://antigravity.google/terms) |

上述配置之间独立授权和锁定模型，切换配置后重新确认 WorkItem。现阶段仅完成官方接入方式核对。代码已有托管 Claude 会话适配器，现行 Worker 启动验证对 Codex 生效。任何新执行配置都需要验证独立 worktree、凭据隔离、工具批准、恢复与用户接管。GLM 标准 API 或 DeepSeek API 如用于中心分析，需要单独的只读 Provider 适配和验收。

## 正式试点门槛

真实账号、Ewan 资源和访问范围、跨网的真实模型请求需分别验收。当前候选仅上传明确确认的状态描述符，Journal 正文扩展、子目录工作树自动纳入、长期记忆与原生凭据配置界面仍待开发。原计划的真实 NAT 拓扑、杀毒软件对照、整机重启和 Android 自然进程回收也需独立记录验收。

## 隔离验证

- 174 项 Python 定向回归通过，覆盖授权、事件过期、预览、丢回执、取消、超时、重启、合成 HTTPS、双端界面、旧客户端、签名更新及原 Bot/Worker。证据为工作树下 `.omx/verification/candidate-focused.xml`。
- 开发期间的 Python 全量首轮为 2,226 项通过、159 项跳过、4 项失败，另有 72 个子测试通过。失败包括三个中间版本协调器用例，以及一次 WebGL 窗口几何测量超出阈值 1 像素。四项在最终工作树逐项复跑通过。报告为 `.omx/verification/python.xml` 和 `.omx/verification/full-failure-retest.xml`。
- 251 项 Node 测试通过。证据为 `.omx/verification/node-tests.txt`。
- 10 个已打开中心分析面板的页签空闲 30 分钟，收到 1,200 次心跳，新增 OP24 查询为 0，收到的 OP26 状态事件为 0，模型请求、Provider 线程及页面错误均为 0。记录位于 `.omx/verification/idle-soak.json`。
- Windows 0.2.88 独立候选从打包后的可执行文件启动，核对中心能力、真实 ConPTY、凭据未继承及停用后的 PONG。记录位于 `.omx/verification/windows-native.json`。
- Android 0.2.88（95）独立测试包通过 APK 签名验证。实体手机经 5G NR 连接阿里云中继，Windows 测试主机绑定家庭 WLAN 并验证 TLS 证书。两端读取同一个双窗口合成结果，手机验证只读和证据跳转、断线重连，全程只有一次合成模型调用。记录位于 `.omx/verification/wan-phone.json` 和 `.omx/verification/wan-host.json`。USB 用于装包和操作，中继测试结束后已核对临时房间下线。
- 交付 APK 的原生代码和 UI 与实测包一致。交付包清除了夹具的默认地址和令牌。差异核对见 `.omx/verification/android-candidate/asset-readback.json`。

## 2026-12-03 本机模型入口

- 在本机 daemon 设置 `SUPERMONO_COORDINATOR_ENV_FILE`，填受信启动器指定的 `env.txt` 路径。配置接受大小写不敏感的 `deepseek`、`glm`、`doubao`、`kimi`、`gemini` 或对应的 `*_API_KEY` 键。每个适配器固定使用自己的官方 HTTPS 入口。桌面「菜单 → 中心分析」选择服务后重新预览，已有请求保留原服务标识和回执。
- 当前笔记本候选使用 `SUPERMONO_COORDINATOR_PROVIDERS=deepseek,glm`。列表中第一个可用的服务是默认选项。此设置只影响本机的候选进程，密钥文件可继续保留其他条目。
- 用用户配置走隔离 daemon 发送四次空证据合成请求。`deepseek-flash` 和 `glm-5.3-flash` 返回合格结构化结果。豆包标准端点拒绝鉴权。Kimi Code 密钥与开放平台产品分离，当前配置会跳过这种密钥。脱敏结果见 `.omx/provider-links-20261203/api-probe.json`。 [DeepSeek 接口](https://api-docs.deepseek.com/api/create-response/) · [Kimi 密钥说明](https://www.kimi.com/help/kimi-api/api-troubleshooting) · [方舟鉴权错误说明](https://console.volcengine.com/ark/region%3Acn-beijing/docs/error-codes)
- 桌面「菜单 → Antigravity CLI」是单独入口，使用本机 Google 签名的官方程序。1.5.20 版本和程序签名已现场校验。授权窗格和启动参数有自动化覆盖。 [官方运行时说明](https://antigravity.google/docs/faq)
- 本机独立候选使用回环端口 57764，取数范围为该候选宿主已经授权的会话状态。持续群聊接入和跨电脑最终回复收取仍按 Wiki 的群聊设计推进。

## 2026-12-03 Windows 桌面群聊联调

- 原日常前端的基线资源缺少 0.2.82 已有的常驻草稿栏和两种记录入口。独立升级窗口继续连接原 Windows 后台。用同一已授权 Token 在真实界面回读到 4 台已连接电脑和可用终端。升级工作区保有 0.2.82 的全部 109 个静态界面 ID，并在群聊打开时实测底部的 10 个常用控件。旧窗口留存其草稿和界面状态。
- 在当前笔记本启动独立群聊后台，从显式授权的本机和 WSS 房间读取已确认 Journal 最终回复或终止状态。来源配置只引用本机凭据文件。群聊存储在本机，镜像来源按实际事件去重。慢速归档查询排在实时窗口读取之后。
- 桌面「菜单 → 终端群聊」打开右栏。点击消息校验电脑、窗口、会话和进程代次，打开后点亮已读勾，终端就绪后聚焦输入框。建议请求先显示发送内容和模型，确认后才调用。点击建议逐字复制并打开目标窗口。
- 浏览器端到端测试从实际隔离 Journal 读回两条已确认回复，过滤中间输出，打开对应终端并写入已读标记。测试终端收到的写入为零。附件、草稿、两种记录、渲染和尺寸控制保留。窗口和后台重连时按原授权范围恢复。
- 已授权真实场景去除一个本机中继镜像后登记 4 个来源。两路成功读取目录，一路在实时 Journal 读取超时时显示慢，一路未提供兼容 Journal 接口。真实路由快照尚未观察到可入栏的确认最终回复。见 `.omx/desktop-cockpit-acceptance/live-feed.json`。测试路线的两条最终回复来自隔离 Journal。
- 本地 Windows 候选归档在 `.omx/desktop-cockpit-acceptance/windows-final/0.2.88`。公网签名桌面渠道回读为 0.2.87。
- 41 项原桌面操作回归和 42 项群聊、来源、房间发现及签名资源回归通过。原生 WebView2 实际回读通过，确认了群聊、附件桥接、常驻草稿与历史入口。安装目录的 126 项源码资产及可执行文件与构建清单哈希相符。

## 桌面群聊重启续读验收

- 本机按来源保存已确认的读取游标，按用户和消息保存已读状态、已批准的建议及模型来源。先提交消息再提交游标。写入失败后从旧位置续读，已有消息按事件标识去重。已保存建议在重启后仍可复制并定位到原窗口。
- 现有中继对房间缺失和凭据无效可能返回同一个关闭码。对已验证的来源，含义不明确时显示「待重连」，继续展示此前已授权采集的本机历史，确认恢复授权前暂停新建议请求。明确撤权时隐藏相应来源的内容。
- 专用测试房间经过真实中继完成两窗口采集。先收到两条已确认回复，关闭并重新创建本机收取实例，房间下线时仍可查看历史。恢复中继后从游标收到第三条，共三条且无重复。已读状态保留，终端写入为零。测试房间已确认下线。见 `.omx/desktop-cockpit-acceptance/relay-feed-restart.json`。
- 新版主机的 Journal 会话投影使用部分索引，归档列表只打开授权页内的日志。3 万条原始输出的隔离样本中，重复会话查询由约 0.385 秒降至 0.0007 秒，首次建索引约 0.095 秒。使用实际 0.2.82 日志代码验证了新版读取、旧版写入和再升级续读。现场仍运行的旧后台尚未加载此优化。
- 四个实际来源的握手核验发现三路提供 Journal 能力，共 15 个有 Journal 标识的窗口。另一路缺少接口。采集现场快照仍有一路读慢，尚未采到可入栏的实际确认回复。见 `.omx/desktop-cockpit-acceptance/live-scope-verification.json`。
- 桌面端到端回归验证了实际输入焦点、模型建议的预览确认、刷新后回读模型来源、逐字复制和零终端写入。最后一轮群聊定向 Python 测试 45 项通过，相关 Node 测试 53 项通过。可执行文件归档在 `.omx/desktop-cockpit-acceptance/windows-restart/0.2.88`。
- 已校验打包文件及 126 项源码资产哈希，并让该 Windows 候选运行本机 57764 驾驶舱后台。原 6769 终端后台进程保持同一 PID。启动后的真实读回为一路已接入、两路记录读取慢、一路旧后台缺少接口，实际确认回复仍为零。见 `.omx/desktop-cockpit-acceptance/updated-live-feed.json`。打包版隐藏 WebView2 启动检查返回工作区和编辑器就绪，关闭时记录了一条附件桥接警告。

## Windows 群聊自动建议验收

- 「菜单 → 终端群聊」中提供自动建议，默认关闭。启用或更换模型先明确显示 Provider、模型及将发送的确认回复节选类型。确认之后只处理启用后发生且首次收到的最终回复。群聊窗口关闭后，同一授权范围的本机后台仍可运行。
- 已批准的模型和每条消息的领取记录持久化。如果重启后的实际模型与已批准模型不一致，自动工作暂停并等待重新确认。请求失败或进程中断后可手动补做建议，后台按原消息保持至多一次派发，收到的消息持续可读。
- 使用真实 DeepSeek 只处理了一条新到的合成确认回复。测试窗口断开后建议仍成功保存。此前历史和关闭自动后的新回复均未发给模型，终端写入为零。见 `.omx/desktop-cockpit-acceptance/real-auto-advice.json`。
- 本机候选后台已更新。用同一授权 Token 连到原 6769 主机进行桌面前端复查，四个配置来源存在，自动建议保持关闭。显示确认预览时设置写入仍为零，底栏 10 个控件继续显示。见 `.omx/desktop-cockpit-acceptance/desktop-automatic-live.json`。
- 修复了附件配置早于 WebView2 首次可信页面加载的代次竞争。跨页面及退出时的拒绝检查保留。原生 WebView2 读取验证中，附件配置提供器 4 次都在可信加载之后进入，同时确认了编辑器、历史与群聊开关。见 `.omx/desktop-cockpit-acceptance/automatic-native-bridge.json`。
- 0.2.82 终端通知的「completed」来自忙碌转空闲的信号，缺少确认最终回复的证据。缺少 Journal 的来源继续明确标为旧版后台。此段和真机验证均为本机桌面候选。新版源码与可执行验收产物归档在 `.omx/desktop-cockpit-acceptance/windows-automatic-ready/0.2.88`。
- 当前定向回归 70 项 Python、56 项 Node 通过，包含附件桥接启动顺序、群聊、源授权、建议保存和恢复。Windows 最终候选的 126 项源码资产与可执行文件哈希通过核验。实际配置回读为两路接入、一路慢、一路旧版后台缺接口，自动建议关闭，确认最终回复数仍为零。见 `.omx/desktop-cockpit-acceptance/current-automatic-state.json`。

## Windows 记录源检查

- 终端群聊的「检查记录源」按需查询四个已配置来源的运行中会话。查询只读取已授权目录和对应 Journal 的录制状态，不读取会话正文，不推进群聊游标。界面显示可用、待核实、尚未绑定、读取慢、旧版后台和部分未查完。已确认托管状态需要核实 Provider 根会话。
- 点击检查条目定位到来源、窗口、会话与进程代次均吻合的终端。检查和定位不会标记群聊已读、调用模型或写入终端。可在相应窗格头部选择「绑定源」，由既有选择器明确指定记录源。
- 现场抽查在两个中继来源各发现两个尚未绑定的会话。本机旧后台返回三个会话的目录，记录状态读取超时。另一个来源缺少兼容接口。证据只保存分组计数和耗时。见 `.omx/desktop-cockpit-acceptance/live-recording-diagnostics.json`。
- 隔离测试经真实本地 WebSocket 调用来源列表和绑定接口，用合成 Codex 记录及替代 app-server 应答运行生产快照与对账，再由群聊采集。过期代次被拒绝，绑定前回复、中间输出、未完成和中断轮次未产生群聊消息。新的已确认最终回复准确显示一次，定位信息一致，终端写入为零。
- Windows 本机候选 0.2.88 新窗口复用原后台和授权 Token。完整一轮检查从两个中继主机确认 12 个会话未绑定，本机旧后台三项状态超时，另一路接口不支持，实际群聊最终回复为零。实际 WebView2 通过本机原生桥再次读回四个来源。中继同时有部分查询未在时限内返回。底栏 10 个控件可见，自动建议仍关闭，检查期间群聊写操作为零。见 `.omx/desktop-cockpit-acceptance/desktop-recording-live.json` 和 `.omx/desktop-cockpit-acceptance/native-recording-probe.json`。
- 本轮 123 项 Python 回归通过，3 项 POSIX 专用检查在 Windows 跳过。62 项 Node 测试通过。归档在 `.omx/desktop-cockpit-acceptance/windows-recording/0.2.88`，可执行文件与 126 项源码资产通过 SHA-256 核验。本机群聊后台已切换至此包，原终端后台继续在相同进程运行。打包版隐藏 WebView2 启动成功，关闭时仍记录一次附件配置并发拒绝。
- 真实中继窗口定位复测使用已有授权配置。从新版右栏点击检查条目，桌面工作区切换到对应远端会话并进入就绪状态，群聊写调用和终端输入帧均为零。见 `.omx/desktop-cockpit-acceptance/desktop-recording-navigation.json`。
- 另用已核验的官方 Codex 0.167.0 和本机合成模型服务运行两个实际轮次。生产被动 app-server 读到两个回复，群聊只收取绑定后的一个 `provider_final_phase` 最终回复。工具调用和终端输入均为零，非夹具外呼由本机代理拦截。见 `.omx/desktop-cockpit-acceptance/codex-native-passive-process-20261203.json`。

## Windows 群聊选择记录源与关闭竞态修复

- 未绑定的检查条目可直接打开「选择记录源」。相关视图按实际会话定位，同时校验 Journal 标识和终端进程代次。另一窗格已成为当前目标、会话更新或记录已绑定时，陈旧入口不会提交绑定。操作仍需用户明确选择根会话。浏览器端到端回归覆盖了打开选择器、查看候选和取消，也继续覆盖已读、建议、复制和零终端输入。
- 用相同的 6 万条合成原始输出对比 v0.2.82、基线提交 c8ea22c 和当前候选。两个旧版本每次均解码 6 万行，约 344 至 457 ms。扫描持锁时，另一连接的握手约 1 ms，另一会话的状态查询等待锁释放。当前候选解码零行，首次约 199 ms，重复约 2 ms，且并发状态请求及时返回。现场进程的具体持锁操作尚未实证。见 `.omx/desktop-cockpit-acceptance/op24-stall-diagnosis/probe-results.json`。
- 附件配置在受信窗口关闭期间返回没有连接信息的禁用状态。首次请求授权、未关闭时的来源校验和页面代次校验继续执行。更新后的打包 Windows 客户端连续三次隐藏 WebView2 启停成功，附件异常为零，0.2.82 的 109 个工作区界面 ID 均保留。见 `.omx/desktop-cockpit-acceptance/desktop-recording-action-native.json`。
- 本轮 84 项 Python 和 62 项 Node 回归通过。126 项源码资产和可执行文件通过 SHA-256 核验。新版工作区在独立窗口运行并连接原终端后台。归档在 `.omx/desktop-cockpit-acceptance/windows-recording-action/0.2.88`。
- 已在当前笔记本使用同一授权 Token，从新桌面窗口切换到实际中继终端，打开记录源选择器并取消。抽查的现用会话对 Codex 和 Claude Code 均返回空候选列表，群聊实际最终回复仍为零。实测绑定提交和终端输入均为零。见 `.omx/desktop-cockpit-acceptance/desktop-recording-action-live.json`。
- 端到端最小闭环使用官方 Codex 0.167.0、本机合成模型服务和阿里云 TLS WSS 中继。明确绑定后，收取端经实际中继读到一条已确认最终回复。绑定前的回复未入栏，无重复、工具调用或 PTY 写入。临时测试房间已确认下线。见 `.omx/desktop-cockpit-acceptance/codex-native-relay-final.json`。

## 桌面无可绑定来源时新建可采集会话

- 记录源选择器读取完成后，如果所选 Provider 没有已核实可绑定记录，且精确目标主机支持托管会话，显示「新建可采集会话」。它打开现有独立对话记录模式的确认窗口。选择 Provider 后才提交创建；取消时现有窗口和群聊均无写操作。
- 本机默认 Codex 目录的元数据审计发现，主项目启动目录精确匹配 11 个根会话，其中 9 个记录文件缺失或元数据不可读，2 个记录位置在默认目录外。中央工作树匹配 0 个。此检查未打开实际会话正文，结论只适用于本机该目录。
- 桌面浏览器集成测试通过实际管理 RPC 打开并取消确认，再显式创建新托管窗口。测试模型回复入群一次，原生窗口和终端写入检查通过。另用已核验官方 Codex 0.167.0 和本机合成模型经真实本地 SMP 验证托管创建、提交和群聊采集。无需手工绑定原生日志，同一提交标识得到同一回执，原窗口和历史字节保留。见 `.omx/desktop-cockpit-acceptance/managed-cockpit-loopback.json`。
- 隐藏窗口启动验证等待原生加载回调完成，并在销毁 WebView2 前结束剪贴板监听。打包版连续三次启动和关闭通过，未复现 WebView2 已释放异常。可执行文件及 126 项源码资产通过哈希核验。见 `.omx/desktop-cockpit-acceptance/managed-ready-native.json`。
- 92 项定向 Python 和 98 项 Node 回归通过。本机 Windows 0.2.88 候选归档在 `.omx/desktop-cockpit-acceptance/windows-managed-ready-final/0.2.88`。
- 打包版新窗口使用原 Token 连回现有后台。从群聊切换到实际中继会话，打开并取消新建确认。终端写入、绑定和创建请求均为零，底栏 10 项常用控件可见。现用会话最终回复仍为零。见 `.omx/desktop-cockpit-acceptance/managed-ready-live.json`。

## Windows 托管会话提供方版本核对

- 新建记录窗口前，桌面会向当前终端所连接的主机发起版本核对。请求由精确的会话及进程代次授权，只核对实际托管驱动选定的可执行文件。窗口展示版本匹配、程序缺失、不受支持或暂时无法检查。登录或模型调用结果需要在会话启动后确认。
- 旧后台继续提供既有创建入口，并明确提示未提供版本检查。待核对的既有创建回执保留原创建标识，不依赖版本探测。
- 本机实际验证中，PATH 中的 Codex 0.166.0 版本不匹配，隔离指定的官方 Codex 0.167.0 通过。Claude Code 2.1.310 版本匹配。Antigravity CLI 1.5.20 作为独立入口核实版本。真实本地 OP24 验证了返回值、重复查询和过期代次拒绝。这些探测未创建模型会话、未写入终端。见 `.omx/desktop-cockpit-acceptance/managed-provider-runtime.json`。
- 冻结的 Windows 候选宿主在隔离回环端口上返回相同的版本结论。打开的是独立测试原生窗口，关闭后无会话残留。实际版桌面使用原 Token 连接原终端，并从群聊打开远端创建确认。旧后台显示未提供版本检查，未发送新协议查询、创建、绑定或终端输入。见 `.omx/desktop-cockpit-acceptance/frozen-provider-loopback.json`、`.omx/desktop-cockpit-acceptance/provider-status-native.json` 和 `.omx/desktop-cockpit-acceptance/provider-status-live.json`。
- 隔离的 Claude Code 2.1.310 经本机测试网关向 DeepSeek Flash 官方接口发送一条工具禁用的合成请求。返回 HTTP 200，驾驶舱收到一个确认最终回复，原终端零写入，无其他代理请求。密钥只保留在测试网关进程内。此试验未写入日常 Provider 配置。 [验收记录](../.omx/desktop-cockpit-acceptance/managed-claude-deepseek.json) · [官方接口](https://api-docs.deepseek.com/guides/anthropic_api/)
- 72 项桌面与托管 Python 回归、98 项 Node 回归通过。独立托管后续回归另有 91 项通过。Windows 0.2.88 本机候选的可执行文件及 126 项源码资产通过哈希核对，新窗口已运行。归档在 `.omx/desktop-cockpit-acceptance/windows-provider-status/0.2.88`。

## 本机独立的 Claude Code + DeepSeek 对话模式

- 在启动本机后台前，将 `SUPERMONO_MANAGED_DEEPSEEK_ENV_FILE` 指向受信的现有 Provider 配置文件。启动器读取 `deepseek` 或 `DEEPSEEK_API_KEY` 字段。本机回环所有者且 Claude 版本通过检查时，新建记录会话会显示「Claude Code + DeepSeek」。常规 Claude Code 继续使用原设置。
- 该组合固定连接 DeepSeek Flash 官方 Anthropic 兼容接口。进程使用独立配置和工作目录，关闭工具、MCP、用户项目设置和原生会话持久化。密钥在本机后台及该选定的 Claude 子进程内使用。创建标识只绑定公开的组合名，重试不会切换到其他模型。 [官方接口](https://api-docs.deepseek.com/guides/anthropic_api/)
- 当前笔记本用最终打包版在 57765 启动本机独立工作区。产品实现从现有 `env.txt` 读取密钥。一条显式提交的合成消息得到一条已确认群聊回复，创建标识重查返回原窗口，原生测试窗口保留。原有 6769 与 57764 两个后台进程继续运行。见 `.omx/desktop-cockpit-acceptance/managed-deepseek-product.json` 和 `.omx/desktop-cockpit-acceptance/managed-deepseek-pilot-boot.json`。
- 定向回归通过 105 项后端测试及 5 个子测试、38 项桌面 Python 测试和 98 项 Node 测试。另有 55 项桌面凭据路由测试及 6 个子测试通过。Windows 候选可执行文件和 126 项源码资产通过完整哈希核验。归档在 `.omx/desktop-cockpit-acceptance/windows-deepseek-profile-scoped/0.2.88`。
- 修复了独立工作区回环前端使用默认 Token 文件的问题。新版前端绑定自身状态目录的 Token，旧前端如果使用其他凭据范围就不复用。最终打包前端通过无 URL 凭据的所有者握手，读取两个窗口和先前的单条群聊回执，并显示常规 Claude 与 DeepSeek 两个入口。打开和取消确认未提交会话创建、绑定、模型请求或终端命令。测试只观察到一条终端焦点协议回执。见 `.omx/desktop-cockpit-acceptance/managed-deepseek-desktop.json`。

## 单一桌面窗口整合本机 DeepSeek 工作区

- 桌面通过 `SUPERMONO_DESKTOP_LOCAL_WORKSPACES_FILE` 载入明确授权的本机工作区。原有连接可继续使用主路由。附加路由仅接受同源 IPv4 回环连接，并由前端进程向固定端口提供该工作区自己的所有者凭据。浏览器只知道可显示的工作区和路由，群聊定位还核对主机安装 ID、窗口、会话与代次。
- 扩大收集范围时，可以用 `SUPERMONO_COCKPIT_PREVIOUS_SOURCES_FILE` 指定上一份配置。旧配置的来源 ID、端点、房间和凭据指纹必须在新配置内逐一匹配。仅在新库不存在时复制 SQLite 快照，原库保持可回滚。原来的消息、已读、建议、领取记录和检查点保留。由于授权范围改变，新库的自动建议需明确重新开启。
- 浏览器集成夹具同时连接两个不同凭据的本机后台，从右栏打开附加终端。错误安装 ID、跨源访问和旧配置复用均有回归覆盖。迁移测试另验证原库字节一致、错误配置拒绝、自动建议停用和重复启动不重导入。
- 实机收集器接入由四个来源增至五个。原来四个来源在切换时没有可展示的已确认消息，新来源读到此前已经保存的一条 DeepSeek 测试回执。自动建议保持关闭，实际切换未重发模型请求。原终端后台和 DeepSeek 后台保有原进程。见 `.omx/desktop-cockpit-acceptance/unified-cockpit-collector.json` 和 `.omx/desktop-cockpit-acceptance/unified-cockpit-boot.json`。
- 打包前端在原工作区同时显示原后台和「Local DeepSeek」。从右侧点真实测试回执后，左侧打开正确的托管窗口并进入可输入状态，测试回执的已读状态写入本机数据库。底栏 10 个控件均可见，命令输入和模型提交均为零。见 `.omx/desktop-cockpit-acceptance/unified-cockpit-desktop.json`。
- 本轮定向回归 88 项 Python 测试、6 项子测试和 98 项 Node 测试通过。Windows 0.2.88 本机候选归档在 `.omx/desktop-cockpit-acceptance/windows-unified-workspace/0.2.88`。

## 按来源授权自动建议

- 群聊的自动建议确认窗可以勾选生效来源，并显示发给哪一个模型。同一模型下可以调整来源。未选择来源不能确认，用户查看期间来源清单变化会使旧确认失效。
- 后台将模型、来源和启用时点一起持久化，只处理选中且当前可连接的来源中此后首次收到的确认最终回复。来源范围变更后从新的启用时点计算，已有领取记录继续去重。关闭、换范围或凭据变化后，旧操作无法按新配置写回建议。
- 既有版本审批过的全来源设置仍在原配置的精确范围内生效。扩大来源清单时，复制后的设置处于关闭状态，使用新增范围需要重新确认。
- 两个独立合成来源的真实模型试验仅允许其中一个。查看端断开后，收到的选中新回复触发一次真实 DeepSeek 请求，建议可从 SQLite 读回。未选择的来源、历史消息和关闭后的回复均未提交，终端写入为零。随后用合成传输另测收集器重开后保留建议和关闭设置。见 `.omx/desktop-cockpit-acceptance/real-scoped-auto-advice.json` 和 `.omx/desktop-cockpit-acceptance/real-scoped-auto-advice.synthetic-reopen.json`。
- 本机已升级原群聊收集器，仍可读原五个来源以及已标记已读的 Local DeepSeek 测试回执。实际群聊的自动建议设置保持关闭。见 `.omx/desktop-cockpit-acceptance/scoped-auto-live-state.json`。
- 实际打包前端显示五个来源。打开确认窗时未勾选不能确认，单选 `deepseek-pilot` 后确认按钮可用。验收随后取消，没有写入自动建议设置；右栏回执仍能跳到正确窗口，底栏 10 个控件可见。见 `.omx/desktop-cockpit-acceptance/scoped-auto-desktop.json`。
- 105 项 Python、6 项子测试和 100 项 Node 回归通过。隐藏 WebView2 验收在销毁前等候启动时的原生调用返回，修复后打包版连续三次启停通过。新桌面窗口已运行，原终端和 Local DeepSeek 的进程保持相同。Windows 本机候选归档在 `.omx/desktop-cockpit-acceptance/windows-scoped-advice-final/0.2.88`。见 `.omx/desktop-cockpit-acceptance/scoped-auto-native.json`。

## 本机 Codex 0.166.0 兼容性

- 人工创建的托管终端接受经过验证的 0.166.0 和 0.167.0。启动时核对程序版本，并验证 app-server 握手版本与它一致。Worker 仍要求已验证沙箱的 0.167.0。
- 原生日志采集支持上述两个版本。读取优先使用与日志对应的固定版本，缺少时寻找本机原生程序，核对精确版本后才读取。来源仍须匹配根会话、启动目录和终端代次。绑定前的旧回复不导入。
- 实际安装的 0.166.0 在未修改的生产驱动下完成隔离的绑定、创建、提交、去重和最终回复采集。成功的最终回复入群一次，失败轮次的正文和中间输出均未被采为最终回复，原测试终端零写入。使用的模型是隔离本机合成服务。见 `.omx/desktop-cockpit-acceptance/codex-0166-passive.json` 和 `.omx/desktop-cockpit-acceptance/codex-0166-managed-production-two-turn-noretry.json`。
- 最终打包宿主已在本机启动「Local Codex」，实际版本核对返回可用的 0.166.0。六来源工作区可从左栏切换到该后台并打开确认窗，Codex 创建入口可用。测试随后取消，实际界面未提交命令或模型请求。原工作区和 Local DeepSeek 继续使用原后台，旧测试回执的已读保留，自动建议保持关闭。见 `.omx/desktop-cockpit-acceptance/codex-0166-packaged-target.json`、`.omx/desktop-cockpit-acceptance/codex-0166-live-collector.json` 和 `.omx/desktop-cockpit-acceptance/codex-0166-live-desktop.json`。
- 144 项 Python 定向回归通过，1 项 POSIX 专用检查在 Windows 跳过。打包版已核对 126 项源码资产，Windows 桌面窗口已打开。候选归档在 `.omx/desktop-cockpit-acceptance/windows-codex-compatible/0.2.88`。

## 群聊轮次失败、中断和受阻状态

- 新后台仅在已授权所有者使用群聊投影时提供轮次状态，兼容原来的续读游标。被动记录须有根会话和后台提供方确认。托管记录须匹配该轮实际持久化的结算记录。轮次未确认时不从原始终端文本推断状态。
- 右栏显示「轮次失败」「轮次已中断」或「轮次受阻」，可直接定位窗口并记已读。整个终端中断仍有独立标签。同一记录序号的轮次状态与终端状态可以同时保留。状态卡只展示状态，通过手动入口和后台自动建议均不能向模型发送状态卡。
- 本机实际安装的 Codex 0.166.0 在隔离合成模型中先跑失败轮，再跑成功轮。群聊收到一条不含详情的已确认失败和一条有 `provider_final_phase` 证明的最终回复。四次重复读均没有新增消息。工具中间过程、原始终端及错误详情均未入群，PTY 写入为零。见 `.omx/desktop-cockpit-acceptance/codex-cockpit-failure-status.json`。
- 生产投影继续默认使用原会话规则。新路径使用有界索引测试了三万条原始输出和游标续接。现有后台若不声明支持，收集器沿用原请求，等待后台升级后才能读取后续轮次状态。
- 打包后的收集器通过实际能力握手，接回原有六个来源并保留测试回执的已读状态。主工作区与两个本机工作区继续连接原进程。打包桌面验证了旧回执导航、输入就绪和底栏 10 个控件。实际群聊仍关闭自动建议，验收没有重发模型或提交终端命令。见 `.omx/desktop-cockpit-acceptance/turn-status-live-collector.json` 和 `.omx/desktop-cockpit-acceptance/turn-status-live-desktop.json`。
- 138 项 Python 定向、6 个子测试和 101 项 Node 测试通过，2 项平台专用检查跳过。Windows 本机候选归档在 `.omx/desktop-cockpit-acceptance/windows-turn-status/0.2.88`。

## 本机 Codex 旧记录目录缺失诊断

- 一条不可用的 rollout 路径此前会让整次 Codex 来源查询返回不可用。现在逐条处理，跳过缺失或无法核实的记录，有效的同目录根记录继续可选。数据库整体不可用时仍返回原错误。
- 本机主项目的精确工作目录有 166 条目录行，其中 11 条是可识别的根记录。支持的 0.166.0 与 0.167.0 两个根文件均缺失。在本机受信活动目录和归档目录中查找缺失项的精确文件名和线程 ID，没有发现可验证副本。当时主项目 9 条缺失或不可读，另外 2 条被旧路径校验判为目录之外。后续发布验收确认这 2 条属于等价 Windows 路径的误判。中央工作树的精确目录没有登记记录。程序只验证目录元数据和位于受信目录内的会话文件首行。
- 空的 Codex 来源选择器可显示本次根记录数、缺失或不可读数及身份校验未通过数。诊断区域不显示文件路径或会话 ID，通常的「新建可采集会话」入口保留。
- 最终打包版使用独立回环后台和真实目录通过浏览器验收，显示 11、9、2 三个计数。测试中记录绑定、终端命令和模型请求均为零，现有后台进程没有重启。59 项 Python 测试和 101 项 Node 测试通过，1 项 POSIX 专用测试在 Windows 跳过。126 项源码资产通过哈希核验。候选归档在 `.omx/desktop-cockpit-acceptance/windows-codex-catalog/0.2.88`。见 `.omx/desktop-cockpit-acceptance/codex-catalog-live.json`。

## 重新打开组合驾驶舱

- 本机入口为 `.omx/desktop-cockpit-acceptance/Open-Cockpit.cmd`。它使用 Windows 0.2.88 本机候选和本机私有 `cockpit-profile.json`。原工作区仍用标准原生连接。配置指定收集器、Local DeepSeek、Local Codex 的状态目录，以及六来源群聊和本机路由配置。
- 启动时核对占用端口的后台安装标识、所有者会话和收集范围，复用验证通过的后台。端口不符合配置时显示启动失败。缺少的本机后台按工作区、收集器的顺序启动，由原生窗口加载。调试参数 `--no-start` 要求所有后台已经存在。
- 清单只引用本机文件，沿用已有模型配置文件和受保护的 Token 文件路径。命令行不包含密钥。通过本机入口打开时，右侧群聊首次可用后自动展开，手动收起后继续按原有交互使用。
- 本机实际配置在清除临时环境变量后通过两次原生重开，再运行 `Open-Cockpit.cmd` 打开普通窗口。主后台、收集器、Local DeepSeek 与 Local Codex 的监听进程全部复用。六个来源、测试回执及其已读状态仍可用，群聊自动展开，底栏十个控件可见，自动建议仍关闭。见 `.omx/desktop-cockpit-acceptance/cockpit-profile-live-native.json` 和 `.omx/desktop-cockpit-acceptance/cockpit-profile-live-desktop.json`。
- 独立 Windows 夹具验证了冷启动以及正常和 `--no-start` 重开复用。配置指向使用相同测试 Token、安装标识不同的占用端口时启动被拒绝，原进程保留。最终打包程序另成功冷启动三项本机后台并两次重用，未创建终端或调用外部模型，测试进程已清理。见 `.omx/desktop-cockpit-acceptance/cockpit-profile-cold.json` 和 `.omx/desktop-cockpit-acceptance/cockpit-profile-cold.packaged-companions.json`。
- 54 项 Python、6 项子测试和 102 项 Node 回归通过。打包产物通过 127 项源码哈希核对。本机候选目录为 `.omx/desktop-cockpit-acceptance/windows-cockpit-profile/0.2.88`。

## Windows 0.2.88 安装与回滚验收

- 修正了 Windows 扩展 DOS 盘符路径和普通盘符路径对同一个受信目录的比较。只统一比较形式，文件仍用原始路径打开。目录边界、根记录元数据及链接校验继续执行。本机此前被误判的两条记录可以列出，当前 CLI 版本仍不支持绑定，选项禁用并保留新建可采集会话入口。
- 通用 Windows 安装包拒绝已知模型环境文件和工作区凭据文件，也按结构识别重命名的私有驾驶舱配置、来源和路由清单。本机 `Open-Cockpit.cmd` 及其私有配置独立于通用安装包。
- 使用现有本机开发签名生成了通用候选 `.omx/desktop-cockpit-acceptance/windows-release-audit/SuperMonoAgent-0.2.88-Setup.zip`。签名目录核验 185 个 ZIP 条目，不含个性化配置，构建产物核验了 127 项源码资产。临时安装目录完成 0.2.87 安装、篡改包拒绝、0.2.88 升级、0.2.87 回滚。两版可执行文件哈希一致，测试状态和配置逐文件保留，安装后的候选提供 `--cockpit-profile`。没有写入实际系统登记、快捷方式或安装目录。见 `.omx/desktop-cockpit-acceptance/windows-release-install-audit.json`。
- 同一打包版在本机回环测试读取真实 Codex 目录，11 条根记录中 9 条缺少文件，2 条通过身份校验但 CLI 版本尚不支持，界面已禁用绑定并保留托管入口。实测未提交绑定、命令或模型请求。见 `.omx/desktop-cockpit-acceptance/codex-catalog-release-audit.json`。
- 最终定向回归 84 项 Python、102 项 Node 通过，2 项 Python 按环境跳过。对照 v0.2.82 保留 109 个工作区界面 ID，并重新跑了原生终端结束、工作区、历史和文件打包相关回归。本地签名候选供安装验收，当前使用的组合启动入口仍指向先前已在现用后台验证的构建。

## 固定端口占满时重新打开组合驾驶舱

- 本机 6771 至 6788 的 18 个前端监听均存在。以同一批后台启动新版界面时，旧候选实际返回了无可用前端端口。
- 新版保留固定端口的兼容复用。固定端口占满时，由操作系统分配 IPv4 回环端口。启动确认核对新进程、监听身份和前端健康信息。再次打开时，私有登记文件只帮助查找同一后台、配置和程序版本的前端，过时或不匹配的登记不会被采用。
- 66 项 Python、6 项子测试和 102 项 Node 定向回归通过。覆盖同一范围重复启动、过时或错误的登记、不同冻结构建的隔离以及并发启动。新版通用签名安装包另通过隔离的 0.2.87 → 0.2.88 → 0.2.87 安装、升级和回滚，测试配置和状态保留，篡改负载被拒绝。见 `.omx/desktop-cockpit-acceptance/windows-capacity-install-audit.json`。
- 在现机端口占满时，最终打包程序获得动态端口并经隐藏窗口重开验证复用。六个来源和回执已读状态保持，测试回执仍可跳到对应终端并进入可输入状态，底栏 10 个控件可见。验收没有提交终端命令或模型请求。见 `.omx/desktop-cockpit-acceptance/cockpit-capacity-live-desktop.json`。
- 实机分配端口为 56211。重开继续使用同一前端进程，原 18 个前端和四个后台均保留。入口 `Open-Cockpit.cmd` 已切换并验证可打开新版窗口；旧入口保存在 `Open-Cockpit-previous.cmd`。128 项源码资产通过构建哈希核对。见 `.omx/desktop-cockpit-acceptance/cockpit-capacity-live-native.json`。本机签名候选位于 `.omx/desktop-cockpit-acceptance/windows-frontend-capacity/SuperMonoAgent-0.2.88-Setup.zip`。

## Codex 0.170.0 和 0.172.0 原生审核与本机记录工作区

- Windows 被动记录器和普通桌面托管会话增加对 Codex 0.170.0 和 0.172.0 的精确版本支持。后台在启动读程序前检查版本。0.170.0 校验官方归档和可执行文件哈希后放入驾驶舱私有运行目录，0.172.0 使用已有的官方缓存。私有路径只向选定工作区后台传递，Worker 仍使用 0.167.0。 [Codex 0.170.0 官方发行](https://github.com/openai/codex/releases/tag/rust-v0.170.0) · [Codex 0.172.0 官方发行](https://github.com/openai/codex/releases/tag/rust-v0.172.0)
- 两版在隔离目录以真实程序和本机合成模型分别测试被动记录和普通托管会话。每条路径均只归档一条确认的最终回复，排除绑定前已完成回复和中间输出。两条路径均使用生产版本校验。见 `.omx/desktop-cockpit-acceptance/codex-0170-passive-production.json`、`codex-0172-passive-production.json`、`codex-0170-managed-production.json` 和 `codex-0172-managed-production.json`。
- 最终打包版接读真实 Codex 目录的 11 条根记录，其中 2 条可选，另有 9 条缺失或无法读取。真实目录验收只核对元数据，未绑定现有记录或启动模型。本机新增 `Project Records` 独立工作区可用真实目录打开选择器。选择时需要确认具体会话，绑定后开始接收未来回复。见 `.omx/desktop-cockpit-acceptance/codex-records-packaged-catalog.json`。
- Python 定向回归 157 项通过，1 项平台检查跳过，JavaScript 定向回归 22 项通过。通用本机签名安装包完成 0.2.87 → 0.2.88 → 0.2.87 隔离安装与回滚，验证已安装命令行、篡改拒绝、配置和状态保留。通用包不含 Codex 可执行文件、私有配置或 Token。见 `.omx/desktop-cockpit-acceptance/windows-records-install-audit.json`。
- 实机使用原 Token 接回现有工作区，原终端进程和 18 个原前端监听继续运行。只替换了确认空闲的本机收集器，七来源配置从旧群聊保留了测试回执的已读状态。右栏点击回执会定位到原 DeepSeek 测试窗口并进入可输入状态。打包界面在 1440 和 1024 像素宽度确认底栏常用控件可滚动至视野内。窗口验收中未绑定原记录，未提交命令或模型请求，自动建议保持关闭。见 `.omx/desktop-cockpit-acceptance/cockpit-records-live-collector.json` 和 `cockpit-records-live-desktop.json`。
- `Open-Cockpit.cmd` 已指向 `windows-codex-records/0.2.88`，原生新窗口从该入口成功打开，重复验证复用同一个前端。上一入口留在 `Open-Cockpit-before-records.cmd`，复用上一入口前需重启空闲收集器并为它恢复六来源配置，上一来源数据库仍在。见 `.omx/desktop-cockpit-acceptance/cockpit-records-live-native.json`。

## 大日志首轮采集和旧后台重试

- 实际本机主后台的原 Token 握手和终端协议心跳约 1 毫秒。日志列表、日志状态和对话页曾在同一已授权连接上超时，格式错误的请求立即返回。旧后台的三个当前日志分别约有 25 万、59 万和 340 万个事件，且没有对话投影索引。只读核查只使用事件序号和索引元数据。旧版源码对原始事件逐条过滤，并在扫描期间持有共用存储锁。见 `.omx/desktop-cockpit-acceptance/cockpit-main-latency-diagnostic.json`。
- 新后台与收集器通过所有者能力协商开启分批采集。大型未索引日志每请求检查有限行数，空页也返回可保存的继续位置。已建立索引或规模较小的日志仍能使用索引。其他对话调用沿用先前协议。连续超时的收集间隔会逐步延长，一次正常响应会重置间隔。
- 新打包版处理 100 万条隔离合成原始事件，最长分页 184 毫秒，同一后台另一个窗口的状态查询最长 4 毫秒。跨越 61 个空页后收到一条确认回复，续接未产生重复。对照的旧版扫描方式在同一数据上耗时 8.744 秒。测试未建立大索引，也未提交模型请求、终端命令或绑定。见 `.omx/desktop-cockpit-acceptance/cockpit-bounded-packaged.json`。
- 133 项 Python 定向测试和 22 项 JavaScript 测试通过，2 项 Python 环境检查跳过。通用本机签名安装包通过隔离安装、升级、篡改拒绝及回滚。见 `.omx/desktop-cockpit-acceptance/windows-bounded-install-audit.json`。
- 本机 `Open-Cockpit.cmd` 切换到 `windows-bounded-journal/0.2.88`，并打开新原生窗口。升级仅重启已验证空闲的收集器。原终端后台与既有前端继续运行，七来源的收集配置及已读状态保留。实机仍能从群聊回到原 DeepSeek 测试窗口，底栏和两条 Codex 记录选项通过复验。主终端运行在旧后台，仍能交互，该后台的群聊日志读仍超时。见 `.omx/desktop-cockpit-acceptance/cockpit-bounded-live-collector.json`、`cockpit-bounded-live-desktop.json` 和 `cockpit-bounded-live-native.json`。

## 原主终端无需重启的本机日志采集

- 为旧后台增加本机兼容路径，私有来源配置可显式指定已授权回环后台的本机日志目录。读取前后核对活动连接的所有者身份，同时核对私有文件权限、安装 ID、日志所有者、会话和进程代次。SQLite 以只读模式分批读取，按原游标续接。只返回有证明的最终回复，不传输提示词、候选回复或原始终端输出。较新后台和中继来源沿用各自的协议。
- Windows 冻结版在旧写入端持续运行时，从一个只提供旧所有者握手的隔离来源收到恰好一条随后落盘的最终回复。中间输出和用户提示未入群，重复轮询未重发。回归覆盖读取期间授权撤销、不同日志所有者、错误进程代次和拒绝中继启用该路径。见 `.omx/desktop-cockpit-acceptance/cockpit-legacy-local-packaged.json`。
- 第一次实机检查同一笔记本的三个原终端，使用原 Token 通过握手并在约 0.8 秒读取首批。冻结版收集器部署后，三个会话的已验证位置一起推进 98,304 条，原终端进程、旧前端、七来源配置和群聊已读状态保留。见 `.omx/desktop-cockpit-acceptance/cockpit-legacy-local-live-collector.json`。
- 145 项 Python 定向测试和 266 项 JavaScript 测试通过，3 项 Python 环境检查跳过。通用本机签名安装包通过隔离安装、升级、篡改拒绝和回滚。见 `.omx/desktop-cockpit-acceptance/windows-legacy-local-install-audit.json`。
- 持续观察 108.2 秒后，原主终端三个日志均追到验收取样时的末尾，来源仍为已连接。两个窗口确认未绑定，另一个窗口的记录源状态未能确认。现有原终端日志没有可显示的确认回复。新版原生窗口通过启动入口打开，群聊跳转、已读状态和底栏复验通过。两项独立浏览器回归还验证了建议复制、切换对应窗口及保持输入就绪。见 `.omx/desktop-cockpit-acceptance/cockpit-legacy-local-live-catchup.json`、`cockpit-legacy-local-live-recordings-final.json`、`cockpit-legacy-local-live-desktop.json` 和 `cockpit-legacy-local-live-native.json`。

## 本机实际模型闭环与记录缺口

- 在 `Local DeepSeek` 的独立测试窗口提交一条合成输入。Claude Code + DeepSeek 返回的一条确认回复进入当前原生收集器的右栏。随后在实际打包桌面工作区预览并确认 `GLM 5.3 Flash` 建议，保存了真实模型结果。点击建议时，独立浏览器的剪贴板桥接精确收到建议正文，界面打开对应窗口并进入可输入状态，群聊保存已读。没有向原用户终端自动输入。见 `.omx/desktop-cockpit-acceptance/cockpit-real-model-loop.json`。
- 原主后台的三个窗口均可读到状态，旧后台为它们返回的可绑定 Codex 和 Claude 会话目录均为空。其中两窗在正常记录但未绑定，第三窗曾发生 `capture_gap`。新版右栏显示「记录有缺口」，可打开单独新建记录会话的确认界面。旧日志仍保留，产品不把缺失内容合成为模型回复。见 `.omx/desktop-cockpit-acceptance/cockpit-live-original-provider-catalog.json` 和 `cockpit-live-original-capture-status.json`。
- 更新的收集器读取到原来的真实测试回复、GLM 建议和已读状态。119 项 Python 定向和 266 项 JavaScript 全部通过，通用本机签名安装包通过隔离安装、升级、篡改拒绝、回滚。见 `.omx/desktop-cockpit-acceptance/cockpit-capture-gap-live-collector.json` 和 `windows-capture-gap-install-audit.json`。

## 从群聊定位到旧主后台的原终端

- 在实际旧后台上复现了「记录有缺口」能够读取，但无法打开新建记录确认窗的情况。桌面代理与旧后台使用不同回环端口，旧握手也没有安装 ID。窗口、会话和代次均能核对，失败发生在地址匹配。
- 同源桌面工作区目录提供主代理实际连接的本机地址。只有通过本机桌面代理访问主工作区时才使用此地址。仍需匹配窗口、会话和代次，已有安装 ID 时继续核对，附加工作区的安装 ID 要求保留。浏览器回归覆盖旧握手、不同端口、错误地址和错误代次，并确认打开新建界面及取消时没有创建会话。
- 使用原后台、原 Token 和打包前端完成无界面验收。由「记录有缺口」跳到原窗口，打开独立新建确认框并取消，终端输入和模型提交均为零。此前保存的实际 GLM 建议仍可显示，自动建议设置的写入次数为零。见 `.omx/desktop-cockpit-acceptance/cockpit-primary-route-live-desktop.json`。
- 61 项 Python 定向测试和 266 项 JavaScript 测试通过，Windows 本机包 0.2.88 通过签名验证、安装和回滚。启动入口 `Open-Cockpit.cmd` 已指向新构建，本次验收保留 25 个既有监听进程，没有额外打开可见窗口。见 `.omx/desktop-cockpit-acceptance/cockpit-primary-route-live-native.json` 和 `windows-primary-route-install-audit.json`。

## 桌面终端群聊界面

- 右栏按日期和时间排列消息。终端回复、状态和 AI 建议分别以消息气泡、状态行和建议气泡呈现。相邻短间隔消息沿用发送方，已读勾为绿色，未读勾为灰色，均有可访问名称。来源检查、刷新、模型和自动建议设定集中在「群聊设置」。
- 浏览器覆盖追加新消息时自动跟随、回看时维持原阅读位置、点击「回到最新」、长文本换行、已读、建议预览和取消旧窗口新建确认。1440 和 1024 宽度的预览使用合成内容。见 `.omx/desktop-cockpit-acceptance/cockpit-chat-preview.png` 和 `cockpit-chat-preview-1024.png`。
- 87 项 Python 和 266 项 JavaScript 测试通过。打包前端在原有七路来源完成终端定位、已读、历史建议、记录源检查及底部工具栏复验。`Open-Cockpit.cmd` 已指向 `windows-chat-room/0.2.88`，验收保留原终端监听且未打开额外可见窗口。见 `.omx/desktop-cockpit-acceptance/cockpit-chat-room-live-desktop.json` 和 `cockpit-chat-room-live-native.json`。

## 群聊历史分页

- 首屏显示最近消息，有更早记录时在时间线上方提供「查看更早消息」。分页沿用收集器的保留范围，插入历史页时维持当前可见消息的位置。每页沿用本机所有者校验，来源授权或主机安装身份变化时清除前端历史并拒收迟到分页。
- Windows 打包版的隔离测试使用 70 条合成消息。首屏 32 条，查看两页后共 70 条，原有一条已读标记保留。分页期间已读写入、终端和模型操作均为零。浏览器另验收了阅读位置及回到最新。见 `.omx/desktop-cockpit-acceptance/cockpit-chat-history-packaged.json`。
- 147 项 Python 和 267 项 JavaScript 测试通过，通用本机签名安装包通过隔离安装、升级和回滚。实机只重启确认空闲的收集器，七来源、历史建议、原终端进程及已开启的自动建议设置保留。见 `.omx/desktop-cockpit-acceptance/windows-chat-history-install-audit.json` 和 `cockpit-chat-history-live-collector.json`。
- 实机打包前端验证历史接口、原终端跳转、已读和底栏，启动入口已指向 `windows-chat-history/0.2.88`。见 `.omx/desktop-cockpit-acceptance/cockpit-chat-history-live-desktop.json` 和 `cockpit-chat-history-live-native.json`。

## 同一条群聊回复经直连和中继送达

- 已复现原逻辑只保留第一条路径造成的问题。新版在保留同一消息 ID、已读和建议的同时，记录独立收到且核对过的备用路径。备用路径必须与原消息匹配相同主机、日志、事件、窗口、会话、代次、状态和正文。早先已去重的记录需要重新收到相同事件，才会有备用路径。
- 前端使用当前可匹配的已授权路径定位同一个窗口。自动建议只对用户已选择且仍连接的来源生效，早于授权的历史不会因为从另一路抵达而重新提交。两路收到的同一事件共用原有的请求去重。
- 源码测试让同一台临时主机经直连和仓库的 Relay 同时送达。Windows 冻结版在隔离回环复现两路汇入后撤销直连授权，中继仍可读取同一条消息及已读。浏览器另验证备用路径的窗口代次核验。106 项 Python 和 267 项 JavaScript 测试通过。见 `.omx/desktop-cockpit-acceptance/cockpit-chat-relay-packaged.json`。
- 本机通用签名包验证隔离安装、升级和回滚。实机收集器在空闲时升级，原终端进程、已读、历史建议以及自动建议范围保持原样。见 `.omx/desktop-cockpit-acceptance/cockpit-chat-relay-live-collector.json` 和 `windows-chat-relay-install-audit.json`。
- 新版打包前端接入现有七路来源，验证群聊、历史、窗口跳转、已读和底栏。启动入口指向 `windows-chat-relay/0.2.88`，验收未额外打开可见窗口。见 `.omx/desktop-cockpit-acceptance/cockpit-chat-relay-live-desktop.json` 和 `cockpit-chat-relay-live-native.json`。

## 两路异步收取时补回较早回复

- 已复现旧存储先收到同一日志的第 4 条回复后，丢弃另一路随后补到的第 2 条回复。原收取器只记录整个日志所见的最大序号。新版分别跟踪每路进度，并记住已清理记录的序号边界。符合条件的迟到最终回复和轮次结论可补入原有时间顺序。
- 同一来源重复送达、已清理的历史以及过期的终端状态继续被抑制。升级已有数据库时，以先前所见的最大序号保留原回放边界，因旧规则漏掉的更早事件没有自动恢复。已读、建议与消息 ID 按原方式保留。
- 隔离的 Windows 冻结版验证先接到较新回执、再从中继补到较早回执。群聊最终按原时间顺序保留两条，中继重送较新回执时仍复用同一条，切换路线后已读保留。108 项 Python、267 项 JavaScript 定向测试及隔离安装和回滚通过。见 `.omx/desktop-cockpit-acceptance/cockpit-chat-late-packaged.json` 和 `windows-chat-late-install-audit.json`。
- 实机收集器在无模型请求执行时升级，真实历史、自动建议选择、现有终端和旧前端进程保留。见 `.omx/desktop-cockpit-acceptance/cockpit-chat-late-live-collector.json`。
- 实机打包前端验证七路群聊、历史、终端定位、已读和底栏。启动入口指向 `windows-chat-late/0.2.88`，未额外打开可见窗口。见 `.omx/desktop-cockpit-acceptance/cockpit-chat-late-live-desktop.json` 和 `cockpit-chat-late-live-native.json`。

## 已打开历史的多窗口同步

- 群聊已加载的旧消息随轮询同步同一所有者的已读和已保存建议。界面优先查当前可视消息，再轮询其余已加载条目。同步每批最多 32 条，只返回消息 ID、已读、建议和定位所需的已授权路由字段。其他所有者的已读与建议独立，权限变化会使旧批次失效。
- 浏览器复现并修正了上方旧气泡新增建议时的滚动偏移。两个隔离打包版视图从历史加载 70 条记录，第二个视图标记旧消息为已读并写入合成建议，两个视图随后都显示相同结果。验收无需重新加载，模型请求和自动标记已读均为零。见 `.omx/desktop-cockpit-acceptance/cockpit-chat-sync-packaged.json`。
- 151 项 Python 和 268 项 JavaScript 测试通过，本机签名安装包通过隔离安装和回滚。实机只升级确认空闲的收集器，原有已读、真实建议、自动建议设置和终端进程保留。实际本机同步接口已回读现有建议。见 `.omx/desktop-cockpit-acceptance/windows-chat-sync-install-audit.json` 和 `cockpit-chat-sync-live-collector.json`。
- 打包前端在现有七路来源验证群聊历史同步、窗口跳转、已读、真实建议和底栏。启动入口已指向 `windows-chat-sync/0.2.88`，没有额外打开可见窗口。见 `.omx/desktop-cockpit-acceptance/cockpit-chat-sync-live-desktop.json` 和 `cockpit-chat-sync-live-native.json`。

## 记录源检查继续处理超时窗口之后的窗口

- 实机一条中继来源能列出九个运行中窗口。旧检查在首个状态请求超时后结束，九个窗口当时均没有状态。新版遇到单项超时便丢弃该连接，重新完成所有者核验，对仍在运行且身份匹配的窗口继续检查。保留总时限以及最多四次重新连接；重新连线发现权限已撤销时，丢弃本次已读到的状态。
- 初次使用源码复验该中继来源读回八个窗口。安装后的本机收集器进一步读到两次不同结果，一次完整读回九窗，另一次读回五窗。九窗完全读回的检查耗时约 3.4 秒，九窗均显示尚未绑定。这里验证的是诊断可继续查询，链路结果仍有波动。见 `.omx/desktop-cockpit-acceptance/cockpit-inspection-route-readback.json`、`cockpit-recording-retry-live-collector.json` 和 `cockpit-recording-retry-live-recheck.json`。
- 109 项 Python 和 268 项 JavaScript 通过。通用本机签名包通过隔离安装、升级与回滚。原终端进程、群聊历史和自动建议设置在收集器更新中保留。另在本机用签名和版本命令确认 AGY 独立入口依然指向 Google 签名的 1.5.20。见 `.omx/desktop-cockpit-acceptance/windows-recording-retry-install-audit.json`。
- 实机打包前端复验七路来源、记录源检查、窗口切换、历史建议与底栏。启动入口已指向 `windows-recording-retry/0.2.88`，没有额外打开可见窗口。见 `.omx/desktop-cockpit-acceptance/cockpit-recording-retry-live-desktop.json` 和 `cockpit-recording-retry-live-native.json`。

## 桌面助手对话与底部工具栏

- 实测旧底栏在 1024 像素宽度时，文本高亮、接管尺寸和渲染选项需要横向滚动；850 像素还会裁掉 Agent 选项。新版让底栏输入跟随可用宽度，固定显示附件、历史、对话记录及窄窗口的「终端工具」入口。后者打开原 Agent、文本高亮、尺寸和渲染控件，可按 Escape 收起。1440、1024 和 850 像素均验收，浏览器检查控件真实可点击。
- 右侧可在「窗口动态」与「助手对话」之间切换。助手在当前窗口内显示连续问答，用现有模型配置预览实际发送正文。追问可以包含最近几轮前文，明确确认后才发送，终端输入仍在底栏。浏览器以合成提供方验证两轮、预览范围和零终端命令。预览图使用合成文本。见 `.omx/desktop-cockpit-acceptance/cockpit-assistant-preview.png`。
- 105 项 Python 定向测试和 268 项 JavaScript 通过。本机签名 0.2.88 通过安装和回滚。实际打包工作区验证预览及取消，未提交模型请求。入口指向 `windows-assistant-dock/0.2.88`，原终端、群聊历史和自动建议保留。见 `.omx/desktop-cockpit-acceptance/cockpit-assistant-dock-live-collector.json`、`cockpit-assistant-dock-live-desktop.json` 和 `cockpit-assistant-dock-live-native.json`。
- 同轮独立中继验收的一条合成问题得到真实 DeepSeek 最终回复。临时 WSS 房间重连后，收集器收到该回复，浏览器也能显示该消息。浏览器通过中继切换后的终端输入就绪等待超时，尚未验收通过。临时房间已确认下线。见 `.omx/desktop-cockpit-acceptance/cockpit-real-wan-loop.json`。

## 中继握手未完成时点击群聊消息

- 复现确认，持久群聊消息先显示时，浏览器仍在连接中继，尚无目标会话目录。旧界面第一次点击显示目标不可用；同一连接就绪后再次点击能打开目标并输入。见 `.omx/desktop-cockpit-acceptance/cockpit-synthetic-wan-repro.json`。
- 改为等待正在建立的已配置连接，最多八秒。收到目录后核对原连接身份、端点、房间、窗口、会话与代次，再执行打开。期间另一次操作会取消等待，成功打开才写已读。终端输入与模型调用均由原操作入口控制。
- Windows 打包版经真实 WSS 临时测试房间复验。延迟浏览器握手，连接中只点一次即可进入准确窗口并等到可输入；已读、群聊续读及单一回复保持，模型调用和终端写入为零。临时房间已确认下线。见 `.omx/desktop-cockpit-acceptance/cockpit-synthetic-wan-fixed.json`。
- 50 项定向 Python 和 270 项 JavaScript 测试通过。较大权限套件中一次临时日志初始化失败，单独重跑相应权限回执用例通过。签名安装包通过隔离安装与回滚。实机启动入口指向 `windows-wan-ready/0.2.88`，原终端和收集器继续运行，未额外打开可见窗口。见 `.omx/desktop-cockpit-acceptance/cockpit-wan-ready-live-native.json` 和 `windows-wan-ready-install-audit.json`。

## 助手问题重载后找回原请求

- 页面把待回复问题与确认标识保存在当前浏览器会话，重载后在同一所有者范围查询状态。已确认的后台请求可在当前桌面页面断开后继续，凭据变更会使原授权失效。只有服务端明确没有查到原请求才显示「重发原问题」，再次确认仍沿用原请求标识。历史已完成对话未新增持久化，本轮验收的是收集器继续运行时的页面重载。
- 浏览器使用模拟模型，等待一条问题已到达模型后重载桌面，随后从原确认记录找回回复。模型对该问题仅收到一个请求，远端路径不能调用此只读状态接口。57 项 Python 和 270 项 JavaScript 测试通过。新 Windows 本机包通过签名、隔离升级与回滚。见 `.omx/desktop-cockpit-acceptance/windows-assistant-recover-install-audit.json`。
- 空闲收集器已升级，实机验证一个未提交标识返回未收到状态，群聊历史、自动建议及原终端进程保留，验收未提交模型请求。见 `.omx/desktop-cockpit-acceptance/cockpit-assistant-recover-live-collector.json`。
- 打包前端在原有七路来源验证助手预览、只读状态查询、群聊、三种宽度的底栏和历史。启动入口已指向 `windows-assistant-recover/0.2.88`，未额外打开可见窗口。见 `.omx/desktop-cockpit-acceptance/cockpit-assistant-recover-live-desktop.json` 和 `cockpit-assistant-recover-live-native.json`。

## 已完成的助手回复在收集器重启后恢复

- 已确认的助手对话完成时，将模型结果摘要和完成状态原子写入本机私有运行库。恢复使用同一所有者和同一确认标识。摘要可在完成后 24 小时内通过状态接口恢复，到期后下次初始化或提交清理。提问及前文不写入此恢复记录，中心分析与窗口建议的保存逻辑沿用原有行为。
- 源码验证了原请求的重复查询、其他所有者隔离、到期和模型去重。Windows 打包收集器用一个新进程找回上一个进程生成的合成回复，原模型调用一次，新进程只查询状态，未调用模型。见 `.omx/desktop-cockpit-acceptance/cockpit-assistant-durable-packaged.json`。
- 44 项 Python 和 270 项 JavaScript 回归通过。通用本机包通过签名、隔离安装和回滚。实机升级前确认无活跃模型请求，升级后回读新字段并核对原有历史、已读、建议及自动建议选择。见 `.omx/desktop-cockpit-acceptance/windows-assistant-durable-install-audit.json` 和 `cockpit-assistant-durable-live-collector.json`。
- 打包前端验证了当前七路来源、助手预览、状态查询、窗口切换、历史和底栏。`Open-Cockpit.cmd` 已指向 `windows-assistant-durable/0.2.88`，未额外打开可见窗口。见 `.omx/desktop-cockpit-acceptance/cockpit-assistant-durable-live-desktop.json` 和 `cockpit-assistant-durable-live-native.json`。

## Windows 日常启动入口接入驾驶舱

- 实机普通「SuperMonoAgent」快捷方式原先启动 0.2.87。带可选驾驶舱配置的签名安装包通过隔离升级和回滚。已运行的驾驶舱只有在应用路径和配置路径都匹配时才复用。见 `.omx/desktop-cockpit-acceptance/windows-daily-launch-install-audit.json`。
- 本机普通快捷方式和应用列表已更新到 0.2.88，保留原配置、Token 和 0.2.87 回滚版本。验收直接从已安装的启动脚本取得启动参数。七路来源、已读保存、点击消息打开终端并可输入、助手预览和取消，以及 1440、1024、850 像素宽度的底栏均通过。六个已有服务监听继续运行。见 `.omx/desktop-cockpit-acceptance/cockpit-daily-launch-installed.json` 和 `.omx/desktop-cockpit-acceptance/cockpit-daily-launch-live.json`。

## 中继真实回复和连续点击

- Windows 家庭 WiFi 至阿里云 WSS 中继的隔离房间验收通过。Claude Code + DeepSeek 在房间断开期间生成一条确认回复，重连后群聊只收到一次。0.2.88 实际安装版在浏览器握手尚未完成时点一次消息即可进入准确终端并可输入，保存已读。没有向现有用户终端写入，临时房间已下线。见 `.omx/desktop-cockpit-acceptance/cockpit-installed-real-wan-loop.json`。
- 修复剪贴板调用结束较晚时将终端切回上一条建议所属窗口的问题。新版让后续操作取消前一次尚未执行的跳转。0.2.89 打包版通过真实中继的两终端合成用例，剪贴板桥收到原样建议，后选窗口保持可输入，已读保存，终端输入和模型提交均为零。271 项 JavaScript 和 18 项 Python 定向回归通过。见 `.omx/desktop-cockpit-acceptance/cockpit-packaged-chat-navigation.json`。
- 0.2.89 的本机签名包在隔离目录通过升级、篡改拒绝和回滚至 0.2.88，原驾驶舱配置关联和 WebRTC 响应器保留。见 `.omx/desktop-cockpit-acceptance/windows-chat-navigation-install-audit.json`。
- 本机桌面快捷方式与应用列表已升级至 0.2.89。安装版前端与通过测试的源码哈希一致，七路来源、原建议、历史、助手预览和 1440、1024、850 像素下的 10 个底栏控件通过无界面复验。保留原 Token、驾驶舱配置、六个服务监听和本机 0.2.88 回滚版本。见 `.omx/desktop-cockpit-acceptance/cockpit-chat-navigation-installed.json`。

## 旧终端按实际项目查找对话源

- 原始终端在 Shell 中切换目录后，默认目录仍是打开终端时的路径。0.2.90 增加「按项目目录查找」。所有者可以提交主机上的绝对路径，明确选择根会话。选项只可用于发起查询的终端及进程代次。用临时目录启动的打包主机读取本机实际 Codex 目录，默认查找返回零条，指定实际项目后显示两条可绑定记录，另外九条记录缺失或无法读取。现场验证只查看元数据。见 `.omx/desktop-cockpit-acceptance/cockpit-packaged-project-lookup.json`。
- 用真实 Codex 0.167.0 和本机合成模型运行两个轮次。显式查找实际项目并绑定后，群聊只收到绑定后的确认最终回复，终端写入为零。浏览器回归覆盖旧主机、后提交查询优先以及明确绑定。79 项 Python 定向测试通过，1 项平台用例跳过，271 项 JavaScript 回归通过。见 `.omx/desktop-cockpit-acceptance/cockpit-native-project-lookup-final.json`。
- 签名包在隔离目录通过 0.2.89 → 0.2.90 → 0.2.89、篡改拒绝、驾驶舱配置和 WebRTC 响应器保留。见 `.omx/desktop-cockpit-acceptance/windows-project-lookup-install-audit.json`。
- 本机普通快捷方式已更新到 0.2.90。安装版无界面验收通过七路来源、准确跳转和输入就绪、已读、历史、助手预览以及三种宽度下的 10 个底栏控件。原六个服务监听、Token、驾驶舱配置与 0.2.89 回滚版本均已保留。仍在运行的旧主机保持原进程，按项目查找入口由升级后的主机提供。见 `.omx/desktop-cockpit-acceptance/cockpit-project-lookup-installed.json`。

## 右侧助手切换本机模型和独立 AGY 入口

- 助手顶部增加「问答模型」，与群聊设置的「建议模型」同步。切换时保留草稿并清除旧预览，确认后的等待请求仍沿用原服务。并列的「AGY CLI」复用原菜单的独立启动逻辑。按钮请求不携带提问、群聊或终端上下文。
- 打包前端通过本机收集器依次提交 DeepSeek 和智谱 GLM 的合成问题，各收到一条对应的真实回复。AGY 按钮用测试桥核对零启动参数，1440、1024、850 像素三种宽度核对控件可见和底栏可操作。真实 Google 签名 AGY 1.5.22 在独立目录完成一次合成提问，只返回最终回复，工具调用为零。见 `.omx/desktop-cockpit-acceptance/cockpit-packaged-local-models.json` 和 `.omx/desktop-cockpit-acceptance/cockpit-agy-signed-probe.json`。 [AGY 无界面运行说明](https://antigravity.google/docs/cli/headless/)
- 11 项 Python 定向回归和 271 项 JavaScript 回归通过。签名包在隔离目录通过 0.2.90 → 0.2.91 → 0.2.90、篡改拒绝、驾驶舱配置和 WebRTC 响应器保留。见 `.omx/desktop-cockpit-acceptance/windows-local-models-install-audit.json`。
- 本机普通快捷方式已更新至 0.2.91。安装后的两个前端资产通过源码哈希核对，使用安装版启动参数复查了七路来源、群聊历史、助手预览和三种宽度下的底栏。原 Token、驾驶舱配置、六个服务监听和 0.2.90 回滚版本继续可用。见 `.omx/desktop-cockpit-acceptance/cockpit-local-models-installed.json`。

## 右侧助手直接使用本机 Antigravity

- 0.2.92 的「问答模型」增加独立 Antigravity 选项，沿用预览、确认、原请求恢复和重复确认去重。群聊建议和自动建议继续使用它们已有的模型选择。AGY 启动使用本机已登录账户，确认前无模型调用。
- 每次问答复核 Google 签名与已验收的 CLI 1.5.22，进程从空白私有配置目录启动，沿用本机登录。收到相同临时工作目录和严格权限模式的初始化记录后，才通过标准输入发送预览内容。禁用 slash 展开，阻止文件、命令、网页和 MCP 操作，工具和子代理事件会终止请求，界面只接收确认终态的文本。见 `.omx/desktop-cockpit-acceptance/cockpit-agy-isolated-home-probe.json`。 [AGY 无界面模式](https://antigravity.google/docs/cli/headless/) · [CLI 权限](https://antigravity.google/docs/permissions?tab=cli)
- 实际 Windows 打包前端与本机打包收集器通过一次真实 AGY 合成问答。旧请求回读和复用相同确认标识均返回原回复，自动建议拒绝使用该选项。65 项 Python 定向和 271 项 JavaScript 回归通过。见 `.omx/desktop-cockpit-acceptance/cockpit-packaged-agy-question.json`。
- 通用本机签名包通过隔离升级、篡改拒绝和回滚到 0.2.91。实机普通快捷方式已升级至 0.2.92，首次回读通过七路来源、群聊历史、助手预览与底栏。保留原 Token 和驾驶舱配置。见 `.omx/desktop-cockpit-acceptance/windows-agy-question-install-audit.json` 和 `.omx/desktop-cockpit-acceptance/cockpit-agy-question-installed.json`。
- 原专用收集器确认无待处理分析后切换到安装版。旧进程退出后，等待脚本遇到进程已消失的竞态，短暂中断后已从确定的停机点恢复并启动新收集器。七路来源、原已读、已保存建议和自动建议设置回读一致，其余五个监听继续运行。通过普通启动路径打开右栏、选择 Antigravity、预览并取消，现场未追加模型请求。见 `.omx/desktop-cockpit-acceptance/cockpit-agy-live-collector.json` 和 `.omx/desktop-cockpit-acceptance/cockpit-agy-daily-preview.json`。

## Claude Code + GLM Coding Plan 隔离候选

- 在受信的本机托管主机上，`SUPERMONO_MANAGED_GLM_CODING_ENV_FILE` 可指向包含 `GLM_CODING_PLAN_API_KEY` 的私有文件。桌面配置也可仅对指定本机工作区填写 `glm_coding_provider_file`。标准 GLM API 凭据不会启用套餐选项。新建记录窗口时，产品固定选用智谱 Anthropic 兼容端点、`glm-5.3-flash` 和套餐 Bearer 认证，只向本机回环所有者呈现该组合。 [智谱 Claude Code 接入指南](https://docs.bigmodel.cn/cn/coding-plan/tool/claude)
- 使用实际 Claude Code 2.1.310 对接本机模拟接口。收到一次正确的认证头和模型请求，工具关闭，群聊收到一条确认最终回复，原终端写入为零。Windows 打包版在标准 key 情况隐藏组合，注入模拟套餐凭据后显示并可选择该组合。验收没有向套餐服务发出请求。见 `.omx/desktop-cockpit-acceptance/managed-claude-glm-coding-loopback.json` 和 `.omx/desktop-cockpit-acceptance/cockpit-packaged-glm-coding-readiness.json`。
- 122 项 Python 定向与 271 项 JavaScript 回归通过。0.2.93 签名包通过隔离升级、篡改拒绝和回滚至 0.2.92。日常入口继续运行 0.2.92，真实套餐鉴权等待专用凭据。见 `.omx/desktop-cockpit-acceptance/windows-glm-coding-install-audit.json`。

## 本机助手问答记录恢复

- 0.2.94 对新确认的问答保存编辑器中的问题、确认最终回复和模型名。全部记录关联同一驾驶舱所有者，在本机保留最近 24 小时，显示最多 32 轮且受消息大小限制。组合后的预览全文仍只用于该请求。早期只保存回复回执的记录仍按原路径恢复。
- 关闭重开、刷新网页和重启收集器后，可以恢复已保存问答。恢复记录不触发模型请求。「清空记录」需要确认，已清空的问答不会通过旧回执或尚未完成的请求重新出现。群聊记录沿用自己的保存规则。
- 浏览器覆盖问答续接、等待中重载、取消清空与确认清空。打包版用两轮合成记录验证恢复、清空与再重启，真实模型请求为零。82 项 Python 定向、6 项子测试和 271 项 JavaScript 回归通过。见 `.omx/desktop-cockpit-acceptance/cockpit-packaged-assistant-history.json`。
- 签名安装包通过 0.2.92 → 0.2.94 → 0.2.92、篡改拒绝、驾驶舱配置和 WebRTC 响应器保留。见 `.omx/desktop-cockpit-acceptance/windows-assistant-history-install-audit.json`。
- 本机普通快捷方式已切至 0.2.94。专用收集器完成迁移并从短暂重连中恢复，原有七路来源、群聊已读、已存建议和自动建议设置回读一致，其余五个监听继续运行。日常入口实测历史接口、AGY 预览和三种宽度下的底栏。现场仅查看问答历史，没有清空用户记录或追加模型调用。见 `.omx/desktop-cockpit-acceptance/cockpit-assistant-history-live-collector.json` 和 `.omx/desktop-cockpit-acceptance/cockpit-assistant-history-daily-preview.json`。

## 群聊补收首页之后的已结束窗口

- 复现了短会话在两次轮询之间结束，且排在较新的运行窗口之后时漏报。0.2.95 使用目录游标继续读取后续页，每轮最多查一页，仍优先读取正在运行的窗口。短暂断线后复用目录游标，服务端明确拒绝游标时从首页重新核对。既有日志检查点格式继续可读。
- 打包收集器经真实阿里云 WSS 中继核对隔离房间。13 个较新窗口占满目录首页，下一页的已结束窗口只进入群聊一条确认最终回复。临时房间已确认下线，未调用外部模型或写入现有终端。见 `.omx/desktop-cockpit-acceptance/cockpit-packaged-wss-archive-tail.json`。
- 109 项 Python 定向和 271 项 JavaScript 回归通过，覆盖目录跨页、分页中断、游标失效和已收消息去重。签名包通过 0.2.94 → 0.2.95 → 0.2.94、篡改拒绝和保留 WebRTC 响应器。见 `.omx/desktop-cockpit-acceptance/windows-archive-tail-install-audit.json`。
- 本机普通快捷方式与群聊收集器已升级至 0.2.95。其余五个监听保持原进程，七个来源、原有消息及建议、助手历史与自动建议设置核对一致。安装版无界面复验了群聊跳转、输入就绪、已读和 10 个底栏控件。见 `.omx/desktop-cockpit-acceptance/cockpit-archive-tail-live-collector.json` 和 `.omx/desktop-cockpit-acceptance/cockpit-archive-tail-daily-cutover.json`。

## 从群聊打开已结束窗口的只读对话

- 0.2.96 点击群聊消息时优先打开仍在运行的准确终端。如果终端已结束，前端在原授权连接上读取对应对话，并核对主机、日志、窗口、会话及进程代次。核对且成功显示后才保存已读。该入口定位左栏电脑并保留现有终端，支持复制和对话分页。
- 浏览器覆盖了运行窗口切换、错误代次拒绝、已读保存、只读对话以及已有建议的原样复制。打包版在真实阿里云 WSS 独立房间中，从群聊打开被 13 个运行窗口挡在首页之后的已关闭窗口，确认回复准确显示且已读成功。终端输入和模型调用为零，临时房间已下线。见 `.omx/desktop-cockpit-acceptance/cockpit-packaged-wss-archive-open.json`。
- 58 项 Python 定向和 271 项 JavaScript 回归通过。签名包通过隔离升级、篡改拒绝和回滚至 0.2.95。见 `.omx/desktop-cockpit-acceptance/windows-archive-open-install-audit.json`。
- 本机普通快捷方式已升级到 0.2.96，三个前端资产与源码哈希一致。安装版复验七路来源、运行窗口跳转和输入就绪、历史及三种宽度的底栏。收集器及原有终端共六个监听保持原进程。见 `.omx/desktop-cockpit-acceptance/cockpit-archive-open-installed.json`。

## 从已连接电脑加入终端群聊

- 0.2.97 在已连接的中继电脑「···」菜单提供「加入终端群聊」。手动 Token 授权的 WSS 房间在确认后核对主机所有者权限及安装身份，旧主机缺少握手安装标识时使用一个已授权日志的身份信息核实。订阅及授权在本机私有数据库中按收集器所有者保存。原有配置文件继续作为基础来源，新增订阅可以从房间菜单或群聊设置停止。
- 新来源需要单独加入自动建议的授权范围。停止后收集器停止访问并移除本机保存的连接授权，群聊隐藏此来源的消息。电脑仍留在左栏，可以继续操作终端。
- 打包版用真实阿里云 WSS 隔离房间验证。菜单加入后收取第一条确认回复，收集器关闭期间产生的第二条在重启后补回，随后从群聊设置停止，再重启仍未恢复订阅。基础来源文件保持一致，原终端写入为零，临时房间已下线。见 `.omx/desktop-cockpit-acceptance/cockpit-packaged-source-enrollment.json`。
- 中继更新提示触发静默核验，提示浮层允许点击下方控件，手动更新面板继续可操作。129 项 Python 定向、6 项子测试和 272 项 JavaScript 回归通过。签名包通过隔离升级、篡改拒绝和回滚到 0.2.96。见 `.omx/desktop-cockpit-acceptance/windows-source-enrollment-install-audit.json`。
- 本机桌面入口与专用收集器均已切到 0.2.97。日常入口只读核对了来源管理能力，原七路来源、历史建议、助手历史、自动建议设置和另外五个监听均已保留。运行窗口跳转和底栏复验通过。见 `.omx/desktop-cockpit-acceptance/cockpit-source-enrollment-live-collector.json` 和 `.omx/desktop-cockpit-acceptance/cockpit-source-enrollment-daily-cutover.json`。

## 桌面重开时恢复左栏已保存的电脑

- 使用 0.2.97 打包版复现了两个已连接的电脑在更换本地启动端口后同时消失。桌面 0.2.98 改用本机状态目录中的私有数据库保存显式添加的电脑和中继配置。恢复在连接启动前完成，同一状态目录可以跨 WebView 起点使用。
- Token 只在明确记住且与同一房间或中继范围绑定时跨重开保存。临时 Token 仅在当前窗口使用；电脑名称、地址和房间仍会保存。已有已记住且绑定准确的浏览器记录可在首次启动导入，已初始化的本机清单具有最终优先权，删除后不会从旧缓存重现。
- 42 项 Python 定向、6 项子测试和 272 项 JavaScript 通过。签名包通过 0.2.97 → 0.2.98 → 0.2.97 隔离升级与回滚，篡改拒绝和 WebRTC 响应器保留均通过。旧版复现见 `.omx/desktop-cockpit-acceptance/cockpit-workspace-persistence-before.json`，安装验收见 `.omx/desktop-cockpit-acceptance/windows-workspace-persistence-install-audit.json`。
- 打包版更换前端端口和浏览器进程后，已记住 Token 的测试电脑重连，临时 Token 的电脑仍在左栏且等待重新授权。隐藏 WebView2 成功通过原生桥初始化本机连接库。本机普通快捷方式已升级至 0.2.98，安装版复查七路来源、终端跳转和底栏，原有六个服务监听继续运行。见 `.omx/desktop-cockpit-acceptance/cockpit-packaged-workspace-persistence.json` 和 `.omx/desktop-cockpit-acceptance/cockpit-workspace-persistence-installed.json`。

## 按提供方根会话 ID 精确查找记录

- 0.2.99 在支持该能力的主机上新增「绑定对话源 → 按会话 ID 查找」。Codex 使用目录中的精确 ID 查询，Claude Code 只检查相应文件名的根记录。该入口适用于终端启动目录与实际项目不同、项目列表超过上限或同项目包含多条会话的情况。只有明确选择后才绑定，仍按原终端代次、所有者、记录路径和 CLI 版本重新核对。
- 打包版以本机真实 Codex 目录试验，从启动目录无法列出记录的终端按已知 ID 查到唯一根会话。非法输入被拒绝，未知 ID 返回空，无原记录绑定或模型调用。另用真实 Codex 0.167.0 和本机合成模型完成两轮，先查找并绑定，群聊只收到绑定后的一条确认最终回复。见 `.omx/desktop-cockpit-acceptance/cockpit-packaged-session-lookup.json` 和 `.omx/desktop-cockpit-acceptance/cockpit-native-session-lookup-final.json`。
- 83 项 Python 定向和 272 项 JavaScript 通过，1 项平台用例跳过。签名包通过隔离升级、篡改拒绝和回滚到 0.2.98。见 `.omx/desktop-cockpit-acceptance/windows-record-session-lookup-install-audit.json`。
- 本机普通快捷方式已切到 0.2.99，打包前端通过哈希核验。日常工作区重验七路来源、终端跳转、已存建议、问答预览和底栏，原有六个服务监听继续运行。会话 ID 查找由已升级的记录主机提供。见 `.omx/desktop-cockpit-acceptance/cockpit-record-session-lookup-installed.json`。

## 自动建议状态与明确重试

- 0.2.100 在最终回复下显示自动建议生成中、失败或已中断。状态与领取记录一起持久化，同一所有者可在群聊历史中追踪。重启把未完成的领取标为中断，仍保留原请求身份，避免自动重复派发。历史旧领取兼容原格式。
- 「重新生成建议」需要重新预览和确认。本次确认使用独立请求标识，同一标识的重复提交仍返回原结果。测试用同一个模型先模拟一次拒绝，再手动重试成功，后台未重复请求。其他所有者无法看到此状态。
- 打包版恢复两条合成领取，在界面分别显示失败和中断，完成手动预览确认，外部模型调用为零。94 项 Python 定向和 273 项 JavaScript 回归通过。签名包通过 0.2.99 → 0.2.100 → 0.2.99、篡改拒绝和 WebRTC 响应器保留。见 `.omx/desktop-cockpit-acceptance/cockpit-packaged-auto-advice-feedback.json` 和 `.omx/desktop-cockpit-acceptance/windows-automatic-advice-feedback-install-audit.json`。
- 本机普通快捷方式与收集器均已升级到 0.2.100。现有七路来源、已保存建议、助手历史及自动建议范围保持一致，另外五个监听保持原进程。安装版实际入口复验了终端跳转、底栏、AGY 预览和新建议标识，实机未新增模型请求。见 `.omx/desktop-cockpit-acceptance/cockpit-automatic-advice-feedback-live-collector.json` 和 `.omx/desktop-cockpit-acceptance/cockpit-automatic-advice-feedback-daily-cutover.json`。

## Windows 用户登录后恢复驾驶舱

- 0.2.101 增加当前用户的驾驶舱登录启动选项。启动器读取本机已选择的私有配置，验证并启动其中列出的会话源与专用收集器。普通桌面快捷方式打开工作区，配置内已有的后台会被复用。安装及停用方法见 [Windows 安装说明](windows-oneclick-install.md#日常启动驾驶舱)。
- 签名包通过 0.2.100 至 0.2.101 的隔离升级及回退，篡改包被拒绝。两个并发登录启动命令从空进程开始，只启动了测试配置列出的两路会话源和一个收集器。后续启动复用同一组监听，测试工作区未创建。137 项 Python 定向、17 项子测试和 24 项驾驶舱 JavaScript 测试通过。
- 本机已安装 0.2.101 并启用当前用户登录快捷方式。手动执行该快捷方式命令后，原有六个监听和私有配置保持一致，未新增可见窗口。现场读取七路配置中有六路在线，三路中继来源中有两路在线。本次保留运行中的 0.2.100 收集器，未执行完整 Windows 注销登录。证据见 `.omx/desktop-cockpit-acceptance/cockpit-logon-cold.json`、`windows-cockpit-logon-install-audit.json`、`cockpit-logon-installed.json` 和 `cockpit-logon-live.json`。

## 群聊来源状态与中继断线补收

- 0.2.102 可在「终端群聊」的设置中展开来源状态，查看对应电脑及收集状态。缺少会话记录接口的电脑显示升级提示。收到明确的授权拒绝后，界面清除当前来源列表及消息。原来左栏的电脑连接、现有终端和底部工具栏继续使用同一套入口。
- 实机核对三路中继来源均能完成 WSS 连接，两路返回通过所有者核验的会话记录能力，另一路后台未声明会话记录接口。该远端主机升级前无法收取可核验的最终回复。见 `.omx/desktop-cockpit-acceptance/cockpit-relay-source-audit.json`。
- 在阿里云中继独立房间切断测试终端的连接。断线期间写入一条确认最终回复和一段合成中间输出，打包收集器在重连后只补收一次最终回复，原已读状态保留。测试房间已下线，终端写入和模型请求均为零。见 `.omx/desktop-cockpit-acceptance/cockpit-packaged-relay-backfill.json`。
- 86 项 Python 定向和 274 项 JavaScript 回归通过。签名安装包通过隔离升级、篡改拒绝和回退至 0.2.101。见 `.omx/desktop-cockpit-acceptance/windows-cockpit-source-state-install-audit.json`。
- 本机已安装 0.2.102，安装版群聊资源与经过测试的源码一致。当前用户登录项和私有配置保持一致，实际后台启动命令复用了原六个监听，未打开新窗口。见 `.omx/desktop-cockpit-acceptance/cockpit-source-state-installed.json`。

## 在助手问答中引用群聊最终回复

- 0.2.103 可在最终回复上选择「引用到助手」。一次最多选择三条，每条可在问答编辑器上方移除。确认前显示实际发送的提问、窗口名称和回复节选。授权变化后失效的引用需要重新选取。选择引用不会打开终端、发送输入或改变已读。
- 收集器在预览、确认和模型执行前后检查来源身份和当前授权。连接可通过已核对的同一主机镜像继续使用。问答历史只保存用户原始问题和结果，扩展后的引用文本不写入助手历史或页面重连凭证。
- 105 项后端测试、5 项浏览器测试和 274 项 JavaScript 回归通过。打包版用合成最终回复验证两条明确引用和一条未选中的排除项，复跑取得一条真实 DeepSeek 回复。签名包通过 0.2.102 至 0.2.103 的隔离升级、篡改拒绝和回退。见 `.omx/desktop-cockpit-acceptance/cockpit-packaged-assistant-evidence.json` 和 `windows-cockpit-assistant-evidence-install-audit.json`。
- 本机桌面入口与专用收集器均已切到 0.2.103。登录启动继续可用，现有七路来源配置、两条历史消息、助手历史及来源管理保持一致，其余五个终端监听保持原进程。用本地既有测试消息核对引用预览，未确认发送。见 `.omx/desktop-cockpit-acceptance/cockpit-assistant-evidence-installed.json`、`cockpit-assistant-evidence-live-collector.json` 和 `cockpit-assistant-evidence-cutover.json`。

## 群聊未读总数与较早未读入口

- 0.2.104 按当前所有者可见且仍保留的消息统计未读。直连与中继镜像只计一次，授权撤销和主机身份变化后的不可见消息从计数移除。快照在同一数据库读事务内计算未读数和近期页面，仍只返回最多 32 条近期消息。
- 点击右栏未读数打开未读视图，可用「查看较早未读」翻页，点「显示全部」回到正常时间线。筛选和翻页不写已读。成功打开准确终端或对应的只读历史后才更新勾和计数。
- 打包版用 71 条隔离记录验证。首页 32 条全已读，仍显示保留的 39 条未读。两页未读可打开较早消息的准确终端，收集器重启后保留 38 条未读。测试终端输入和模型调用均为零，底部工具栏可见。见 `.omx/desktop-cockpit-acceptance/cockpit-packaged-unread.json`。
- 117 项主进程与浏览器回归、275 项 JavaScript 回归通过。通用签名包通过 0.2.103 至 0.2.104 隔离升级、篡改拒绝和回退。见 `.omx/desktop-cockpit-acceptance/windows-cockpit-unread-install-audit.json`。
- 本机桌面入口和专用收集器均已升级到 0.2.104。已回读未读接口，当前授权保留消息的未读数为零。原七路来源配置、已保存消息、助手历史、登录项和其余五个监听保持一致。见 `.omx/desktop-cockpit-acceptance/cockpit-unread-installed.json`、`cockpit-unread-live-collector.json` 和 `cockpit-unread-cutover.json`。

## 始终可见的桌面直连设置

- 0.2.105 在工作区「菜单 → 直连设置」显示当前电脑使用本机、中继还是直连，并说明对端缺少能力或当前授权方式无法尝试时的状态。已有「尝试直连」和「切回中继」继续复用原协商、确认和 Relay 回退路径。
- Windows 安装版可保存「允许这台电脑的后台被直连」。开关保存在 `direct.json`，本机后台下次启动时应用，原连接配置及运行中的终端继续使用。原 `config.json` 未设置界面开关时仍有效。见 [Windows 安装说明](windows-oneclick-install.md#可选-webrtc-直连)。
- 在独立 Windows 安装目录用打包前端开启并关闭设置，按实际安装启动计划分别核对直连生效和恢复中继默认。测试从新设置页使用真实 Pion 建立 WebRTC 直连，再切回独立测试中继。目标终端在两个传输路径上均可打开并可输入，未发生终端写入，底栏可见。见 `.omx/desktop-cockpit-acceptance/cockpit-packaged-direct-settings.json`。
- 59 项 Python 和浏览器目标回归、275 项 JavaScript 回归通过。另有一项需要 Android QA 工件的跨端测试跳过。本版签名安装包通过隔离升级、篡改拒绝和回退至 0.2.104。见 `.omx/desktop-cockpit-acceptance/windows-cockpit-direct-settings-install-audit.json`。
- 本机普通桌面入口已升级至 0.2.105。安装后核对了前端资源、WebRTC 响应器、登录启动、私有配置与原六个监听。本机仍使用原来的中继设置。运行中的 0.2.104 收集器和终端保持原进程，没有新增可见窗口。见 `.omx/desktop-cockpit-acceptance/cockpit-direct-settings-installed.json`。

## 建议复制失败后的窗口跳转

- 0.2.106 单独处理复制和打开窗口的结果。剪贴板拒绝时仍按原身份核对打开对应终端或只读记录，成功后保存已读。右栏显示复制失败，建议正文可选中。已取消的旧操作结束后仍不能切换当前窗口。
- 打包前端经阿里云真实 WSS 的隔离房间验证了准确目标、复制失败提示、输入就绪及慢复制不抢焦点。剪贴板桥使用合成结果，原终端写入和外部模型调用均为零。测试房间已下线。见 `.omx/desktop-cockpit-acceptance/cockpit-packaged-clipboard-recovery.json`。
- 当前测试进程通过独立隐藏句柄打开剪贴板及创建专用测试窗口站均返回访问拒绝。现场检查未读取或写入交互式剪贴板内容，Windows 原生剪贴板写入仍需在具备访问权限的会话验收。见 `.omx/desktop-cockpit-acceptance/cockpit-clipboard-environment.json`。 [Windows 窗口站访问权限](https://learn.microsoft.com/en-us/windows/win32/winstation/window-station-security-and-access-rights)
- 三路已配置中继来源重新完成 WSS 连接。旧来源 `DESKTOP-LUVFN07` 的握手列出三个终端会话，仍缺会话记录接口，当前工作站没有为它配置可信维护入口。保持原会话运行。见 `.omx/desktop-cockpit-acceptance/cockpit-relay-source-audit.json`。
- 93 项 Python 与浏览器测试、276 项 JavaScript 回归通过。签名安装包通过隔离升级、篡改拒绝和回退至 0.2.105。本机已安装 0.2.106，现有六个服务监听、私有配置和登录启动保留，未开启新工作区窗口。见 `.omx/desktop-cockpit-acceptance/windows-cockpit-clipboard-recovery-install-audit.json` 和 `cockpit-clipboard-recovery-installed.json`。

## 0.2.106 实机闭环复验

- 从 `v0.2.82` 工作区源码模板提取的 107 个静态界面 ID 在当前模板均存在。安装版四个工作区资源与已测源码的哈希一致。日常启动入口实测七路来源、群聊跳转、已存建议、历史与十个底栏控件，覆盖 1440、1024 和 850 像素宽度。见 `.omx/desktop-cockpit-acceptance/cockpit-0.2.82-desktop-controls.json` 和 `cockpit-0.2.106-installed-daily.json`。
- 以当前安装版运行隐藏 WebView2 启动检查，并在两个独立前端地址间验证左栏恢复。保存的房间重连，一次性连接保留房间项但不会恢复临时 Token。见 `.omx/desktop-cockpit-acceptance/cockpit-0.2.106-native-persistence.json`。
- Windows 家庭 WLAN 经真实阿里云 WSS 的隔离房间复测通过。Claude Code + DeepSeek 在断线期间生成一条经验证的最终回复，重连后群聊只接到一次。当前安装版点击一次即可进入精确终端并可输入，已读跨收集器重启保留，测试房间已下线。见 `.omx/desktop-cockpit-acceptance/cockpit-0.2.106-real-wan-loop.json`。
- 实机只读记录检查返回六路接入、一路旧版。已枚举的 20 个会话中，2 个已核验为托管记录，14 个未绑定，1 个有记录缺口，另有 3 个未能读取记录状态。检查未提交模型请求或写入终端。后续版本的盘点单独留证。

## 标准 GLM 的群聊引用问答修复

- 旧版在两次使用标准 GLM 提交合成引用问答时收到无效结构。现场字段检查显示请求空结构化会话列表时，GLM 仍返回了非空会话条目，结果被服务器拒绝。0.2.107 为这类问答明确要求把回答放在摘要，并在发送给模型的输出结构中把会话条目限制为零。原有请求版本、证据归属及模型输出检查继续应用。 [智谱对话补全接口](https://docs.bigmodel.cn/api-reference/模型-api/对话补全.md)
- 合成用例通过本地真实 GLM 接口和打包 Windows 界面复验。两条明确引用进入预览，第三条未选中消息不进入请求。收到一条真实 GLM 回复，记录保存原提问，测试终端输入为零。69 项相关 Python 测试和 276 项 JavaScript 回归通过。见 `.omx/desktop-cockpit-acceptance/cockpit-0.2.107-glm-evidence.json` 和 `cockpit-glm-provider-diagnostic.json`。
- 签名包通过 0.2.106 至 0.2.107 的隔离升级、篡改拒绝和回退。本机桌面与专用收集器均已升级，使用实时来源完成 GLM 引用预览复验，未确认向模型发送。原有五个终端监听、群聊历史、配置和登录项保留。见 `.omx/desktop-cockpit-acceptance/windows-cockpit-glm-summary-install-audit.json`、`cockpit-glm-summary-installed.json` 和 `cockpit-glm-summary-live-collector.json`。
- 较广的 Python 回归在本次修复之前启动，运行中形成的结果单独保存。0.2.107 的发布证据使用重新运行的模型适配器、收集器和打包实机用例。

## 普通助手问答与群聊引用分离

- 0.2.108 修正普通问答访问群聊来源状态的问题。只有显式引用消息的问答才核对对应记录源，普通问答继续核对本地所有者、模型、预览和请求标识。相关 100 项 Python 测试通过。
- 打包版使用本机签名 Antigravity CLI 完成一次真实合成问答。用原确认标识复读得到同一结果，状态查询可恢复结果。独立 AGY 仍只出现在问答模型选项。见 `.omx/desktop-cockpit-acceptance/cockpit-0.2.108-agy-unscoped.json`。
- 0.2.108 签名包通过隔离升级、篡改拒绝和回退至 0.2.107。本机桌面与专用收集器已切换，已回读独立模型入口、GLM 引用预览、历史与未读接口。原五个终端监听、登录启动和配置保留。见 `.omx/desktop-cockpit-acceptance/windows-cockpit-assistant-unscoped-install-audit.json`、`cockpit-assistant-unscoped-installed.json` 和 `cockpit-assistant-unscoped-cutover.json`。
- 在前一版本开始的全量 Python 回归已结束，2,542 项通过、9 项失败、156 项跳过，另有 83 个子测试通过。该次运行在 0.2.108 修复前开始。最终报告见 `.omx/desktop-cockpit-acceptance/windows-0.2.106-python-regression.xml`。

## 0.2.108 对照当前驾驶舱目标

| 验收项 | 当前证据或缺口 |
| --- | --- |
| 本机持续群聊、最终回复和断线补收 | 安装版 WSS 和真实 Claude Code + DeepSeek 闭环通过，两条真实测试历史与原配置在 0.2.108 切换后保留。 |
| 灰绿已读勾、终端定位、可输入和建议 | 旧未读跨页及重启、完整地址和会话代次定位、建议复制失败后的继续跳转已通过。交互式 Windows 剪贴板真值测试仍需要可访问的测试会话。 |
| 本机模型与原窗口隔离 | 标准 GLM、DeepSeek 和 Antigravity 已完成合成问答。助手调用走本机，切换默认模型或普通问答不会提交终端输入。GLM Coding Plan 专用密钥未提供。 |
| 原工具与工作区 | v0.2.82 源模板静态 ID，通过日常入口测试的十个底栏控件、记住房间恢复和 WebView2 启动见 0.2.106 复验。0.2.108 的 Bot/Worker、托管会话和运行状态定向复跑 29 项通过。 |
| 现用来源的采集准备 | 0.2.108 枚举 19 个会话，2 个托管、10 个未绑定、1 个记录有缺口、6 个状态未读回。有一路中继只返回部分记录状态。旧主机仍缺会话记录接口。 |
| 启动和横跨版本的现场验收 | 本机签名升级、回滚、登录快捷方式及隔离冷启动已有证据。当前常驻耐久与真实 Windows 注销再登录各自独立验收。原计划中的 Android 和 Ewan 现场工作按桌面优先安排单列。 |

来源盘点见 `.omx/desktop-cockpit-acceptance/cockpit-0.2.108-live-recording-inventory.json`。原目标采用 [本机桌面优先决策](../../../../omx_wiki/antigravity-central-agent.md#当前决策-2026-12-02)。

对返回部分结果的中继来源，另开两个只读所有者连接复查两个未读回的会话。记录状态分别在 302 ms 和 321 ms 返回，主机和会话代次核对一致。现场结果说明一次整机检查缺项仍可通过重新读取核实。这两个样本不能确定初次整机检查缺项的原因。见 `.omx/desktop-cockpit-acceptance/cockpit-partial-source-probe.json`。

## 全量失败复跑与持续收集耐久测试

- 原九个失败用例在 0.2.108 源码联合复跑全部通过。普通问答修复已装机。其余用例现在通过可见的「终端工具」选择 Agent 模式，保留底栏几何和操作检查。原生测试核对完整接口清单、调用来源与页面导航后的迟到响应。链接测试等待终端尺寸和链接悬停就绪，再核对实际打开目标。见 `.omx/desktop-cockpit-acceptance/windows-0.2.108-prior-failures-retest.xml`。
- 0.2.108 的重新全量运行使用已更新的测试，2,552 项通过、156 项跳过，另有 83 项子测试通过，零失败。跳过项包括 Android 构建与签名夹具、Windows 签名测试夹具及平台专用检查。见 `.omx/desktop-cockpit-acceptance/windows-0.2.108-python-regression.xml`。
- 首轮 30 分钟真实 WSS 耐久试验在约 8 分钟时退出。最晚样本仍有十个本机读取端返回缓存结果，之后固定绑定的 WLAN 地址失效。第二轮的测试上联在重连时重新读取 WLAN 地址。实际 0.2.108 收集器运行 1,800.01 秒，十个本机读取端共取得 7,109 次有效快照，其中 251 次观察到来源暂时离线，原消息及已读标记始终可读。计时结束后断开一次测试上联，期间产生的最终回复在重连后只补回一条。原已读保留，测试房间已下线，终端写入和模型调用均为零。见 `.omx/desktop-cockpit-acceptance/cockpit-0.2.108-collector-soak-attempt1.json` 和 `cockpit-0.2.108-collector-soak.json`。

## 当前包冷启动与记录检查恢复候选

- 0.2.108 现用签名包重新通过独立冷启动。两个并发启动请求只创建配置列出的两个会话源和一个收集器，再次启动仍复用同一组监听。该试验通过实际登录快捷方式命令执行，Windows 用户未注销。见 `.omx/desktop-cockpit-acceptance/cockpit-0.2.108-logon-cold.json`。
- 0.2.109 隔离候选在首轮记录检查结束后，最多补查两个状态查询超时的窗口。补查使用重新认证的连接，继续核对主机安装标识和会话代次，沿用原有查询时限和重连上限。未找到状态或身份核对失败的条目保持原判定。
- 两个打包版本使用同一组隔离终端对照。0.2.108 首条状态超时后留下部分结果，0.2.109 查完第二条后回查第一条，两条返回的会话状态均为未绑定。102 项采集相关测试通过。签名候选通过 0.2.108 至 0.2.109 的升级、篡改拒绝和回退。见 `.omx/desktop-cockpit-acceptance/cockpit-packed-inspection-recovery.json`、`windows-cockpit-inspection-retry-install-audit.json`。
- 候选源码和打包目录在 `.omx/desktop-cockpit-acceptance/recording-inspection-retry-candidate/`。该副本的 5 项真实浏览器驾驶舱测试通过，构建清单内记录检查模块的哈希与冻结候选一致。该次全量回归在固定的 0.2.108 工作树运行至结束。
- 本机桌面入口和专用收集器均已升级至 0.2.109。保留原五个终端监听、登录启动、私有配置、四条群聊历史和两条未读。切换后现场只读检查读回了此前返回部分结果的中继来源全部九个会话的状态，本次六路有记录接口的来源共枚举二十个会话，17 个未绑定、2 个托管、1 个记录有缺口。另一路旧主机仍缺接口。见 `.omx/desktop-cockpit-acceptance/cockpit-inspection-retry-cutover.json` 和 `cockpit-0.2.109-live-recording-inventory.json`。

## 记录源定位等待与本机桌面 0.2.110

- 在下次来源目录抽样时有 16 个未绑定会话。按启动目录读回了 8 个，其中 7 个未找到可用来源，另 1 个有 4 个同项目候选。某一路中继的目录查询超时，相关条目仍待核对。同项目的候选不能证明属于正在运行的窗口。记录目录读取没有新建绑定、输入命令或调用模型。见 `.omx/desktop-cockpit-acceptance/cockpit-live-bindability-audit.json`。
- 在已授权且已配置的电脑仍连接中时，0.2.110 的记录检查定位、选择记录源和新建记录入口会等待原目标。关闭设置、另选动作及权限或目标变化可取消等待。实际打开记录源对话框后，仍通过原会话身份和代次核对允许的操作。
- 两个打包版使用同一隔离中继握手延迟夹具。0.2.109 在握手前点击不会出现记录源对话框，0.2.110 一次点击便在握手完成后打开对应窗口的对话框。连接完成前取消时不出现迟到的对话框。没有新建绑定、写入终端或改变已读标记。测试通过 287 项 JavaScript 测试，1 项跳过。签名包通过升级、篡改拒绝和回退到 0.2.109。见 `.omx/desktop-cockpit-acceptance/cockpit-packed-recording-navigation.json` 和 `windows-cockpit-recording-navigation-install-audit.json`。
- 本机桌面已安装 0.2.110，配置、登录启动和原六个服务监听保留。记录检查后端与已验收的 0.2.109 收集器源码相同，现场复用该进程。见 `.omx/desktop-cockpit-acceptance/cockpit-recording-navigation-installed.json`。
- 0.2.110 安装版通过隐藏 WebView2 启动和两个独立前端地址间的连接持久化检查。0.2.108 全量收齐后，将经过两次打包验证的三份产品源码与两份测试合入当前工作树。三份产品源码的哈希均与已安装包的构建清单一致。见 `.omx/desktop-cockpit-acceptance/cockpit-0.2.110-native-persistence.json`。
- 合入后在当前工作树重新运行采集、记录源、桌面工作区和保存连接用例，122 项 Python 测试与 288 项 JavaScript 测试通过。见 `.omx/desktop-cockpit-acceptance/windows-0.2.110-cockpit-regression.xml`。

## 独立记录会话入口 0.2.111

- 支持对话记录模式的后台在记录源选择器提供「新建可采集会话」。目录查询中、目录查询报错或返回多个候选时都可进入创建确认。已有记录仍由用户按确切根会话 ID 选择。新建窗口继续核对原终端身份、工作目录和所选提供方。
- 打包前端与打包收集器接入两个隔离终端。0.2.110 在目录查询中隐藏创建入口，0.2.111 在三种目录状态下均可选择新建。测试明确确认后创建一个独立记录窗口，通过合成提供方收取一条确认最终回复进入群聊。原终端保持原对象，测试没有新增绑定或向旧终端写入。见 `.omx/desktop-cockpit-acceptance/cockpit-recorded-entry-packaged.json`。
- 15 项 Python 记录与驾驶舱浏览器测试、288 项 JavaScript 测试通过。见 `.omx/desktop-cockpit-acceptance/windows-0.2.111-recording-entry.xml`。
- 0.2.111 签名包通过隔离升级、篡改拒绝和回退到 0.2.110。本机桌面已更新，原六个服务、登录启动和私有配置保留。安装版隐藏 WebView2 启动及左栏已保存连接恢复通过。见 `.omx/desktop-cockpit-acceptance/windows-cockpit-recorded-entry-install-audit.json`、`cockpit-recorded-entry-installed.json` 和 `cockpit-0.2.111-native-persistence.json`。

## 记录目录查询与新建会话版本检查隔离

- 本机及隔离中继均复现同连接排队。阻塞记录目录读取时，试验终端输入仍正常送达，而同一连接上的提供方版本检查在目录返回前等待。第二条已授权连接可立即完成版本检查。见 `.omx/desktop-cockpit-acceptance/cockpit-catalog-queue-probe.json`。
- 0.2.112 在可核对所有者身份的工作区，为记录源选择器打开一条临时目录连接。查询前核对原连接的端点、房间、主机安装标识、Journal、窗口、会话和代次。绑定、版本检查及明确的新建操作仍走主连接。关闭选择器或身份核对失败时关闭临时连接。无独立所有者证明的旧后台、账号委托和当前 WebRTC 视图沿用已有路径。
- 12 项记录浏览器测试、33 项群聊及协议测试、288 项 JavaScript 测试通过。新增对照用例验证本机同源回环连接沿用无 Token 的原授权方式，另一连接返回错误进程代次时不会读取目录。四个 Codex 版本验证了目录连接关闭后，原终端连接仍可在同一所有者及确切会话范围内明确确认绑定。见 `.omx/desktop-cockpit-acceptance/windows-0.2.112-catalog-isolation.xml`。
- 打包版在本机与隔离 Relay 的两种连接中阻塞目录线程。0.2.111 在放行目录后才收到版本检查，0.2.112 通过独立连接读取目录时，主连接完成版本检查。两种新版本场景均在目录仍被阻塞时经明确确认创建独立记录窗口，并在群聊收到一条合成最终回复。原终端保留。签名包通过 0.2.111 至 0.2.112 的隔离升级、篡改拒绝和回退。见 `.omx/desktop-cockpit-acceptance/cockpit-catalog-isolation-packaged.json`、`windows-cockpit-catalog-isolation-install-audit.json`。
- 本机桌面已更新至 0.2.112。原六个服务、私有配置和登录启动保留，安装过程未开新工作区窗口。当前安装版的隐藏 WebView2 启动和保存连接恢复复验通过。见 `.omx/desktop-cockpit-acceptance/cockpit-catalog-isolation-installed.json`、`cockpit-0.2.112-native-persistence.json`。

## 空工作区直接创建可采集会话 0.2.113

- 本机桌面以所有者连接到支持该功能的会话后台时，可从空工作区和应用菜单进入「新建可采集会话」。创建前显示默认启动目录、可用的 Codex 或 Claude Code，以及主机配置提供的可用选项。点击确认后直接使用原有记录会话生命周期，省去了先开一个普通终端的步骤。普通「新建终端」和旧终端绑定流程继续可用。
- 浏览器测试覆盖零终端创建、回执丢失后刷新并用同一请求恢复，以及目录变化后重新核对。后端验证普通远端及委托连接没有创建权限，重试只创建一次，提供方、启动目录或分组权限变化时旧确认不会启动新会话。通过 27 项会话浏览器用例、80 项协议与状态回归、21 项群聊和桌面功能回归、288 项 JavaScript 测试。
- 同一隔离工作区比较 0.2.112 和 0.2.113。0.2.113 从零终端开始，经确认创建一个记录窗口，打包收集器把一条合成提供方最终回复显示在驾驶舱群聊。见 `.omx/desktop-cockpit-acceptance/cockpit-empty-recorded-workspace.json`。
- 安装后用 0.2.113 的会话后台、前端和独立收集器再次在隔离工作区执行同一路径，使用本机真实 Codex CLI 0.166.0。只创建一个受管会话，右侧群聊收到一条真实模型最终回复。见 `.omx/desktop-cockpit-acceptance/cockpit-empty-recorded-workspace-fully-packed.json`。
- 签名包通过 0.2.112 至 0.2.113 的隔离升级、篡改拒绝与回退。本机已无窗口切换地安装 0.2.113，保留原六个服务进程、登录启动和私有配置。安装版本的隐藏 WebView2 和保存连接恢复检查通过。见 `.omx/desktop-cockpit-acceptance/windows-cockpit-empty-recorded-install-audit.json`、`cockpit-empty-recorded-installed.json` 和 `cockpit-0.2.113-native-persistence.json`。
- 现场检查时，三个本机会话来源都还有活动终端并继续使用原后台。新入口要等相应后台加载本轮版本后才出现在该工作区。本轮未重启这些后台。见 `.omx/desktop-cockpit-acceptance/cockpit-local-producer-readiness.json`。

## 并行接入本机记录工作区 0.2.114

- 本机所有者可直接从支持记录的工作区房间菜单选择「新建可采集会话」。确认框持续显示目标工作区与启动目录。另一个工作区仍有打开的终端时，也可从房间菜单在该目标后台创建记录会话。
- 桌面配置可为同一收集器指定原来源清单。启动前核对新增清单完整覆盖原有来源的 ID、端点、房间和凭据。群聊保留历史、已读、建议和检查点。原来明确授权且仍指向原来源的自动建议保留原模型、来源和授权时间。新增来源不进入该范围，隐式全选和无效授权保持停用。
- 签名 Windows 运行时从带有旧群聊记录的隔离配置启动，新工作区完成一次真实 Codex 会话。打包收集器收到这条最终回复，迁移前的两条消息及各自已读状态一致。原库字节一致，新增来源未获自动建议授权。首次试验的临时目录受文件锁影响，试验进程已退出。见 `.omx/desktop-cockpit-acceptance/cockpit-parallel-recorded-workspace.json`。
- 87 项群聊存储、迁移和配置测试，5 项会话浏览器回归，288 项 JavaScript 测试通过。签名包完成 0.2.113 至 0.2.114 的隔离升级、篡改拒绝以及回退。本机安装时原六个监听、快捷方式和私有配置均保留。见 `.omx/desktop-cockpit-acceptance/windows-cockpit-parallel-recorded-install-audit.json`、`cockpit-parallel-recorded-installed.json`。
- 现场只替换没有活动终端和待处理模型请求的专用收集器，并启动新的本机记录后台。原四个终端监听保留，三个已配置的会话后台复查仍有 3、1、1 个会话。群聊中原四条消息和已读状态、助手问答历史及原自动建议范围在切换前后核对一致。新增来源已连接，创建能力已确认，现场没有输入测试提示词。见 `.omx/desktop-cockpit-acceptance/cockpit-parallel-recorded-live.json` 和 `cockpit-parallel-recorded-live-sessions.json`。
- 默认桌面入口已加载第四个本机工作区「本机记录会话」。安装版隐藏 WebView2 启动及再次加载本机工作区清单通过。已有窗口无需关闭。打开新版桌面入口后可以在新增工作区的房间菜单使用「新建可采集会话」。见 `.omx/desktop-cockpit-acceptance/cockpit-parallel-recorded-native.json` 和 `cockpit-parallel-recorded-installed-catalog.json`。

## 0.3.1 正式发布（实时窗口丝滑化与桌面驾驶舱验收）

- 在 `0.2.115`–`0.2.120` 迭代基础上将版本号升至 `0.3.1`（`pyproject.toml`、`src/supermonoagent/__init__.py`、`android/AndroidManifest.xml` `versionCode=96`）。保留底栏常驻 10 项控件与显眼「直连设置」入口，升级「实时窗口」面板为 Keyed DOM 复用（展开「查看终端最近画面」和文本选择不再被后台刷新打断）、当前活动窗口高亮、未读/已读状态勾、`全部 / 需关注 / 运行中 / 未读` 快捷筛选、总结进度计数、无闪屏「重新总结」、单卡失败重试及本机多工作区名称区分。
- 292 项 JavaScript 测试、11 项 Python 浏览器及桌面关键回归（`test_cockpit_feed_browser.py`、`test_workspace_empty_focus.py`、`test_desktop_footer_status.py`）全部通过。
- 签名安装包 `SuperMonoAgent-0.3.1-Setup.zip`（185 项条目，SHA-256 `dd40226a703fab5b69214dc70ba9794c9d16d73273b209a24ae1a7ce2229d26d`）通过 `0.2.119 → 0.3.1 → 0.2.119` 隔离升级、篡改拒绝与回滚审计，并保留 WebRTC 响应器。候选包与本机安装版 `0.3.1` 均在 1440、1024、850 像素宽度（含开驾驶舱及分屏）通过 `--require-inline` 底栏可见与居中命中复验。见 `.omx/desktop-cockpit-acceptance/windows-release-0.3.1-install-audit.json`、`cockpit-footer-0.3.1-candidate.json` 和 `cockpit-footer-0.3.1-installed.json`。
- 本机安装指针已切至 `0.3.1`（`previous.json` 保留 `0.2.119`，`cockpit.json` 与既有运行中的服务及终端未中断）。阿里云 Windows stable 已发布 `0.3.1`（`sequence=1796333445972597`），公网 `manifest.json`（SHA-256 `15927ba3f87605b747982328645387f28f656ed56dc86759fbf5323db16e0b99`）与安装包校验一致，Relay 健康检查返回 HTTP 200。Android UI stable 保持原已验收版本，未在缺少真机复验时强行推进。

