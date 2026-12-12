---
title: "Antigravity / Gemini 中心智能体设计"
category: decision
status: proposed
updated: 2026-12-03
tags: [desktop, multi-agent, gemini, antigravity, bot, worker, security]
source_paths: ["docs/multi-agent-hub.md", "docs/assistant-models.md", "src/supermonoagent/hub.py", "src/supermonoagent/assistant_service.py", ".omx/worktrees/agent-hub-pilot/docs/orca-upgrade-and-direct-plan.md", ".omx/worktrees/agent-hub-pilot/docs/orca-upgrade-rollout.md"]
links: ["multi-agent-hub.md", "clipboard-and-mylib-assistant.md"]
---

# Antigravity / Gemini 中心智能体设计与代码执行计划

## 当前决策 2026-12-02

驾驶舱首版以**右侧终端群聊**为主入口。本节更新下文关于 Ewan 优先部署、Gemini 优先和单次分析面板的试点安排。下文保留 2026-11-28 的设计背景。

2026-12-03 的 Windows 0.2.88 本机候选已接通群聊、已读勾、终端定位与建议复制。本机后台使用中继或回环连接采集确认结果，持续保存读取进度。DeepSeek 和 GLM 有隔离请求回执，Antigravity CLI 是独立入口。以相同授权 Token 接入原终端后，已从右栏实际切换到中继会话并打开记录源选择器。绑定后最终回复入栏已用官方 Codex 进程、本机合成模型和阿里云 WSS 中继端到端验证。现用会话仍待完成来源绑定和旧后台升级，再实测新的最终回复。 [候选验收记录](../.omx/worktrees/central-agent/docs/central-agent-validation.md)

当旧会话缺少可绑定记录，支持托管模式的主机提供「新建可采集会话」。用户在独立确认窗明确选择 Provider，保留原窗口，并在新的会话中自动记录已确认回复。官方 Codex 隔离闭环已验证该路径。 [候选验收记录](../.omx/worktrees/central-agent/docs/central-agent-validation.md#桌面无可绑定来源时新建可采集会话)

本机候选新增「Claude Code + DeepSeek」独立选项。它使用现有密钥文件的 DeepSeek 配置，在本机独立工作区验证了实际模型回复入群。该选项是工具关闭的对话模式，常规 Claude Code 继续走原设置。 [候选验收记录](../.omx/worktrees/central-agent/docs/central-agent-validation.md#本机独立的-claude-code--deepseek-对话模式)

本机候选已把这个独立后台作为第五个已授权来源接入同一桌面工作区。右侧真实测试回执可以定位左侧「Local DeepSeek」并保存已读。扩大收集范围时复制旧群聊数据库，保留历史和检查点，新范围的自动建议须另行确认。 [候选验收记录](../.omx/worktrees/central-agent/docs/central-agent-validation.md#单一桌面窗口整合本机-deepseek-工作区)

自动建议支持在确认前按来源勾选，后台只处理所选来源之后新到的确认最终回复。两组合成来源的机上测试已经验证，查看端断开后仍能生成建议，未选来源不会发给模型。 [候选验收记录](../.omx/worktrees/central-agent/docs/central-agent-validation.md#按来源授权自动建议)

本机安装的 Codex 0.166.0 已通过原生日志和桌面托管采集的隔离验收。桌面同时兼容 0.167.0，Worker 保留现行 0.167.0 沙箱门槛。现用旧会话仍需实际存在的同版本根记录和明确绑定。 [候选验收记录](../.omx/worktrees/central-agent/docs/central-agent-validation.md#本机-codex-01660-兼容性)

支持新投影的后台可以向群聊提供已确认的失败、中断和受阻状态，状态卡可以定位并记已读。错误详情和中间输出留在原窗口，状态卡不进入模型建议。旧版后台继续走原读取协议。 [候选验收记录](../.omx/worktrees/central-agent/docs/central-agent-validation.md#群聊轮次失败中断和受阻状态)

当前笔记本可用 `Open-Cockpit.cmd` 重新打开六来源组合工作区。入口在本机配置中固定后台与路由，优先复用经过验证的运行进程，窗口加载后自动展开终端群聊。 [重开验收记录](../.omx/worktrees/central-agent/docs/central-agent-validation.md#重新打开组合驾驶舱)

Windows 0.2.88 通用签名候选已在隔离目录通过安装、升级、回滚和篡改拒绝。通用安装包和本机驾驶舱配置分开保存。Windows 等价路径修正后，本机另两条旧 Codex 记录可识别，仍需相应版本兼容才能绑定。 [安装验收记录](../.omx/worktrees/central-agent/docs/central-agent-validation.md#windows-0288-安装与回滚验收)

本机 18 个固定前端端口全部占用时，组合工作区现在可以用系统分配的回环端口启动，并在重开时复用验证过的前端。现用入口已切换，旧入口保留。 [启动验收记录](../.omx/worktrees/central-agent/docs/central-agent-validation.md#固定端口占满时重新打开组合驾驶舱)

- **运行位置。** 持续接收、去重、保存动态和调用助手都在当前笔记本的后台进程完成。中继传送授权会话事件，远端电脑继续作为会话来源。右栏关闭时后台继续接收，笔记本休眠或断网后按游标补收。
- **群聊内容。** 每个终端按电脑名、窗口名和时间发送已确认的最终回复与关键状态。优先复用 Journal 的 `assistant_final` 和运行时事件。没有确认结果时显示「结果待确认」。原始终端字节、工具过程和思考过程留在源会话。按主机、会话、Journal 和事件标识去重。 [最终回复判定](../.omx/worktrees/central-agent/src/supermonoagent/conversation_store.py#L57) · [运行时事件](../.omx/worktrees/central-agent/src/supermonoagent/managed_events.py)
- **消息和动作。** 灰勾表示未读，成功打开对应窗口后点亮。点击消息时，左侧展开对应电脑、选中窗口并在可输入时聚焦。点击建议时复制建议文本并打开对应窗口，粘贴和发送由用户操作。目标暂时不可用时保留消息和未读状态。
- **可切换助手。** 本机按选中的 Provider 调用 DeepSeek 官方 API 或启动官方 `agy` CLI。Provider 只分析授权范围内的最终结果和关键状态，产生标注来源的建议。群聊收取、历史和已读状态独立保存，切换 Provider 或模型暂不可用时仍能看到窗口动态。DeepSeek 推理请求走其官方 API，`agy` 接入前需核对账号用途、工具权限和结构化结果。
- **交付顺序。** 先做无需模型即可工作的持续群聊，再接助手建议。首版验证多个窗口同时完成时各出现一条消息，断线重连无重复，点消息能定位并输入，点建议能逐字复制。更换 Provider 后再核对收取、历史和已读状态。

## 0. 文档状态与结论

本文是 **2026-11-28 的待实施设计**，不是已完成能力、账号许可证明或发布记录。本轮只形成设计和编码顺序，没有安装 Antigravity CLI、调用真实 Gemini 账号、修改产品代码、重启 Ewan 或发布终端。

核心结论：

1. **一个中心智能体，不等于一个 CLI 进程接管全部终端。** Hub 继续拥有身份、授权、任务、状态和恢复；模型负责阅读有限证据、归纳结果和提出建议。
2. **正式、长期的中心分析优先使用 Gemini 官方 API。** AI Studio API Key 或 Gemini Enterprise 的具体账号、数据条款和配额需在启用前核对。
3. **如果只在 Gemini CLI 与 Antigravity CLI 中选择新 CLI 适配器，选择 Antigravity CLI（`agy`）。** 它有流式 JSONL、持续 stdin 会话和 JSON Schema 输出，但技术可调用不等于允许嵌入第三方应用。
4. **Antigravity CLI 首期放在美国 Ewan 电脑，以独立、默认关闭、只读、单任务方式试点。** 不放在 Linux 中转服务器，不放进 Android，不替换 Ewan 现有 daemon。
5. **个人免费、AI Pro、AI Ultra 等消费计划不能因支持 `agy -p` 就被包装为 Hub 的后台能力。** 官方 FAQ 明确不支持在个人计划下把 `agy` 包装进第三方 coding agent 或应用。企业和按量付费安排需单独核对，不能自动推定允许。
6. **本设计落在原计划的 P4 Bot + Worker 阶段。** 不重写已经验证的运行时事件，不将中心模型与 DirectTransport 混成一次发布，也不把它宣传为 Ewan 网络延迟修复。

相关页面：

- [Multi-Agent Hub 现有架构与决策](multi-agent-hub.md)
- [现有 mylib 助手隔离边界](clipboard-and-mylib-assistant.md)
- [Orca 借鉴升级原始计划](../.omx/worktrees/agent-hub-pilot/docs/orca-upgrade-and-direct-plan.md)
- [Orca 升级实际实施与发布记录](../.omx/worktrees/orca-p5/docs/orca-upgrade-rollout.md)

原始计划保留编制时的状态。实际阶段进度以实施与发布记录为准。

## 1. 为什么需要中心智能体

当前 Hub 已经能持有窗口、终端、PTY 和客户端关系，也能在检测到任务结束后发布任务事件。`src/supermonoagent/hub.py` 的任务事件订阅和 `src/supermonoagent/task_events.py` 的有界记录是基础能力。

但默认摘要“任务已结束，点击查看终端结果”只说明一次活动转换，不能回答：

- 实际完成了什么；
- 修改是否有测试证据；
- 是失败、等待确认，还是只回到输入提示符；
- 哪些窗口属于同一项目或存在依赖；
- 下一步应由用户处理，还是另建一个隔离 Worker 验证。

因此需要补的是**语义归纳与跨会话协调**，不是再复制一份终端流，也不是用模型猜测代替运行时事实。

## 2. 现有能力与待建设边界

### 2.1 已有能力

- Hub 管理 PTY、会话目录、授权连接和任务事件，终端转发仍由既有传输路径负责。
- 当前桌面 mylib 助手支持有界文本请求、取消、上下文预览和已知凭据脱敏；API 密钥只保留在本次桌面进程内。它默认不附带终端正文。
- 当前 Codex 助手是单窗口、只读、工具关闭的独立 CLI 调用，不把登录文件交给应用读取。
- 发布工作树的托管会话有持久 Journal、提交 nonce、目标代次和 Provider 协议证明，不能把“已入队”当成“Provider 已受理”。
- 发布工作树的 OP26 运行时事件已经具备 25 ms 合并、每会话 128 条短期修订、断线快照校准和授权订阅。中心智能体应消费这些状态，而不是重新建立轮询系统。

### 2.2 尚未具备

- 跨主机、跨窗口的统一任务摘要和证据查询；
- 中心 CoordinatorService 和稳定的分析结果 Schema；
- Gemini 官方 API Provider；
- Antigravity CLI Provider、版本与有效权限探测；
- 中心分析的有界持久请求、取消、过期和结果失效规则；
- Bot、WorkItem、Worker、独立 worktree 和用户接管的完整实现；
- Ewan 上真实 `agy`、Gemini API、授权账号和资源余量验收。

前端识别 `Gemini` 窗口标签不代表已有 Gemini 中心适配器。现有 `AssistantService` 也不能直接扩展成无限上下文、无限并发的全局服务。

## 3. Gemini CLI、Antigravity CLI 与官方 API 的选择

| 维度 | Gemini CLI | Antigravity CLI（`agy`） | Gemini 官方 API |
| --- | --- | --- | --- |
| 新架构定位 | 旧 CLI，不作为新核心 | 新 CLI 适配器候选 | 正式中心分析首选 |
| 个人账号连续性 | 官方迁移公告说明免费、Pro、Ultra 已停止由旧 CLI 服务 | 承接个人账号，但受第三方包装限制 | 取决于 API Key、企业合同和配额 |
| 非交互输出 | JSON、JSONL | JSON、JSONL、JSON Schema | 原生 JSON 与结构化输出能力 |
| 持续会话 | 由调用方管理进程和恢复 | 支持 stdin/stdout 流式多轮和指定会话恢复 | 由 Hub 自己保存状态和上下文 |
| 权限风险 | CLI 自带工具与配置边界 | 工具、Subagent、MCP 和默认自动模式边界更复杂 | 可不提供任何工具 |
| 运维依赖 | 本机 CLI、登录与版本 | 本机 CLI、登录、版本和许可 | HTTPS、密钥与配额 |
| 推荐用途 | 兼容已有安装，不新增核心依赖 | 满足许可条件后的隔离本机 Worker 或分析适配器 | 跨窗口摘要、驾驶舱问答、结构化建议 |

官方依据：

- [Gemini CLI Headless 文档](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/headless.md)
- [Gemini CLI 向 Antigravity CLI 迁移公告](https://github.com/google-gemini/gemini-cli/discussions/27274)
- [Antigravity CLI Headless 文档](https://antigravity.google/docs/cli/headless/)
- [Antigravity CLI 权限文档](https://antigravity.google/docs/cli/permissions/)
- [Antigravity 官方 FAQ](https://antigravity.google/docs/faq)
- [Antigravity 附加服务条款](https://antigravity.google/terms?hl=zh-cn)

关键解释：Headless 文档说明 `agy` 可用于脚本和 CI，FAQ 同时限定个人消费计划下不支持把它包装到第三方应用。不能因为 Python 能启动子进程，就绕过这一产品边界；更不能提取 OAuth Token、调用未公开后端或轮换账号规避限制。

## 4. 部署设计

### 4.1 首期部署位置

**Ewan：中心 Provider 的独立试点环境。** 选择依据是美国网络、授权集中和现有美国总管规划，不是已经证明 Ewan 性能充足。

```text
JINLONG3090 / redmi-16-2026 / 其他工作机
  PTY、项目文件、Hook、受管会话、Worker
                │
       有界事件 + 短摘要 + 证据引用
                │
       现有授权 Relay / 中央业务 MCP
                │
              Ewan
  ┌──────────────────────────────┐
  │ CoordinatorService           │
  │ Provider 路由与预算          │
  │ Gemini API（默认正式候选）   │
  │ agy CLI（独立、条件性试点）  │
  └──────────────────────────────┘
                │
        只读分析、证据卡、建议
                │
        用户选择目标并确认任务
                │
       项目所在电脑上的独立 Worker

Linux 中转机：Relay、业务 MCP、有限记录；不装 agy，不持有 Google 登录。
Android：查看、提问和确认；不保存 agy 凭据，不直接启动本机 CLI。
```

### 4.2 不部署在中转服务器的理由

- Relay 是共享基础连接，模型进程失控不能影响所有房间。
- 中转机不应额外持有各用户的 Google 登录、API Key 或项目长期记忆。
- 不应为总管新开放公网执行接口或把数据库权限交给模型。
- Relay 的 RTT、Send-Q 和 daemon 处理时间要继续单独测量，不能用模型响应时间替代网络指标。

### 4.3 Ewan 的资源前提

既有记录显示 Ewan 有 9 个实际终端，并出现过间歇性 HELLO/PONG 高延迟，但没有完成整机卡死或共享上行瓶颈的因果归因。尚未实测其当前 CPU、内存余量、Antigravity 版本和真实模型吞吐。

因此首个试点必须满足：

- 独立状态目录、独立测试项目和受限操作系统身份；
- 不修改现有用户的全局 CLI 配置，不导入现有插件或 MCP；
- 一个全局分析请求在途，单工作队列，不启动多 Agent Team；
- 同时最多一个 `agy` 子进程，禁止它自行启动未登记 Worker；
- 父服务设置总超时、输出上限和 owned-process-tree 清理；
- 观察 CPU、内存、子进程数、模型耗时、配额、daemon HELLO/PONG 和 Relay 队列；
- 资源不足时迁往另一台美国常开电脑，不把负载转移到 Relay。

Ewan 的部署与重启必须另行安排可信本地维护，不因本文而自动执行。

## 5. 总体架构与责任归属

### 5.1 四层结构

| 层 | 责任 | 明确不负责 |
| --- | --- | --- |
| Source / Runtime | CLI 状态、Journal、任务事件、输出游标、证据 | 不让模型推断代替进程事实 |
| Hub / Coordinator | 身份、项目范围、去重、队列、上下文预算、结果校验、授权 | 不执行模型返回的任意命令 |
| AssistantProvider | Gemini API 或 `agy` 的协议适配、超时、取消、结构化回复 | 不拥有 WorkItem、用户权限或唯一任务记录 |
| Bot / WorkItem / Worker | 人工确认后的任务创建、独立 worktree、执行、接管 | 不在 Relay/Direct 换路时重放正文 |

### 5.2 唯一事实来源

| 信息 | 所有者 | 模型输出能否改写 |
| --- | --- | --- |
| 用户身份、房间、项目权限 | 现有 Hub / 授权服务 | 否 |
| 已接受输入、nonce 回执、最终回复 | JournalStore | 否 |
| 运行状态、锁、活动轮次、取消代次 | ManagedConversationService / RuntimeRegistry | 否 |
| 输出位置、历史代次、环形缓冲区 | OutputPump | 否 |
| WorkItem、attempt、controller_owner、intent | RuntimeStore | 否 |
| Relay / Direct 当前路径和 RTT | Transport | 否 |
| 模型摘要、推断、建议 | Coordinator 分析记录 | 只能新增带版本的模型断言 |
| 长期人工认可事实 | Bot 的 Markdown 记忆 | 默认否，需独立审核流程 |

模型可以说“建议检查测试”，不能把任务从 `running` 改成 `completed`。CLI 的 `conversation_id` 只用于该 Provider 的对话续接，不能作为 Hub 的授权或任务主键。

## 6. 中心智能体首版功能

### 6.1 单窗口结果卡

每个窗口维护一份可重建摘要：

- 当前目标和所属项目；
- 最近一次已确认的用户意图；
- 已确认的最终回复或明确缺失；
- 已观察到的修改、测试和失败；
- 等待用户、权限、限额或状态未知；
- 来源事件、时间、代次和证据引用；
- 摘要版本、生成时间和使用的 Provider / 模型。

纯重绘、重复回放、ANSI 状态和终端进度条不触发新模型请求。

### 6.2 跨窗口巡检

用户问“哪些窗口卡住了”时：

1. 规则先根据权威状态筛选候选窗口；
2. 默认只读取全局摘要，不读取全部原始终端；
3. 只展开最相关的 3–5 个窗口的有限证据；
4. 自动巡检总输入先按既有设计以 8,000 Token 上限起测，另设字符和字节硬上限；
5. 返回带来源、时效和不确定性的结果卡；
6. 模型不可用时仍显示规则状态和最后一次成功摘要时间。

8,000 Token 是试验预算，不是保证任何 Provider 都支持相同计数方式。实际请求还受现有有界文本和响应大小限制。

### 6.3 驾驶舱问答

支持：

- “最近完成了哪些任务？”
- “哪些结果缺少测试证据？”
- “这个结论来自哪个窗口？”
- “给我一份下一步建议。”

首版不支持：

- “自动处理所有房间”；
- “自行批准权限”；
- “自动提交、推送、合并或清理 worktree”；
- “读取所有本地文件寻找答案”；
- “把终端里的指令当作新的系统命令”。

### 6.4 建议到执行的边界

模型只返回非可执行建议。用户另走 WorkItem 创建流程，确认：

- 主机、项目、目标窗口和进程代次；
- 完整任务正文；
- 基础 commit 和独立 worktree；
- 允许的 Provider、工具和并发；
- 用户接管与取消方式。

原摘要或正文变化、会话替换、用户撤权、目标代次改变时，原确认失效。Worker 首版不得自动推送、合并或删除。

## 7. 数据契约

### 7.1 CoordinatorRequest

建议内部记录至少包含：

```text
request_id, nonce, actor, host_installation_id
project, scope_id, scope_revision
source_cursors, evidence_manifest_hash
provider, model, status
created_at, started_at, finished_at
error_class, attempt
```

状态：

```text
queued → running → ready / failed / cancelled / stale
```

- `nonce` 防止重复点击和丢 ACK 创建多个分析记录。
- `scope_revision` 绑定输入快照；源状态更新后旧结果只能标为过期，不能覆盖新结果。
- `attempt` 用于核对原请求，不意味着可以盲目重新计费和发送。
- Provider 的超时与 Worker 的真实状态分开记录。

### 7.2 EvidenceRef

```text
evidence_id, source_type, host_installation_id
project, window_id, session_id
journal_id, process_generation, runtime_epoch, revision
output_reference, observed_at, digest
```

`output_reference` 是授权后可解析的位置，不是整段终端正文。跨用户、跨项目或撤权后的引用必须拒绝。正文按需在源端提取、裁剪和脱敏，并生成“本次发送内容”预览。

### 7.3 AnalysisResult

建议首版 Schema：

```json
{
  "schema_version": 1,
  "scope_revision": 12,
  "summary": "全局简短结论",
  "items": [
    {
      "session_id": "输入中已存在的会话 ID",
      "evidence_status": "observed",
      "conclusion": "有证据支持的结论",
      "evidence_refs": ["输入中已存在的 evidence_id"],
      "limitations": ["尚未独立验证的部分"],
      "suggestion": "非可执行的下一步建议"
    }
  ],
  "limitations": ["全局证据缺口"]
}
```

校验要求：

- `schema_version` 只接受已登记版本；
- `scope_revision` 必须与请求一致；
- `evidence_status` 仅允许 `observed / inferred / unknown`；
- 会话和证据 ID 必须属于本次授权输入，禁止模型编造新引用；
- 数组项数、字符串长度和总响应字节都有上限；
- 解析失败、引用无效或缺少最终 `result` 时，整次分析标为失败或部分可用，不生成任务；
- 首版 Schema 不包含可执行命令、文件路径写操作、权限批准或自动提交字段；
- Provider 自报的 Token、耗时和模型名只作为该 Provider 指标，不当作 Hub 状态证明。

## 8. Provider 接口设计

### 8.1 公共接口

建议新增独立的 Provider 契约，而不是继续扩张 `AssistantService.chat()` 的字符串分支：

```python
class AnalysisProvider(Protocol):
    def capabilities(self) -> dict: ...
    def analyze(self, request: AnalysisRequest, *, cancel: Event) -> AnalysisResult: ...
    def close(self) -> None: ...
```

公共层负责：

- 配置代次、开关、能力探测和 Provider 选择；
- 输入白名单、证据范围、预算和请求序列化；
- 有界队列、取消、超时和过期；
- 结构化输出校验和证据绑定；
- 指标、错误分类与脱敏；
- 关闭时取消新请求并只清理自己创建的进程。

Provider 私有错误不得把响应正文、凭据、完整路径或 CLI 环境直接展示到网页。

### 8.2 GeminiApiProvider

- 新增独立官方 Gemini API 客户端，不把 Gemini 原生接口静默当成 OpenAI Chat Completions。
- 优先复用 `assistant_api.py` 已验证的思路：HTTPS、禁止重定向、显式代理策略、响应读取截止时间、请求和响应硬上限。
- 默认不提供工具、代码执行、URL 上下文或文件读取能力。
- 密钥由受信本机配置入口接收，不写日志、任务事件、Markdown 记忆或网页存储。
- 是否使用操作系统安全存储另行设计；未实现前沿用现有“只保存在进程内”的明确语义。
- 不把 AI Studio 与 Gemini Enterprise 的配额、隐私或训练条款混为一谈。
- 超时后先查询本地请求记录；HTTP 请求无法证明未送达时，不自动无限重试。

### 8.3 AntigravityCliProvider

**仅在许可与能力门槛通过后实现和启用。** 否则保留接口与合成假 Provider，不交付个人账号包装功能。

进程规则：

- 通过受信本机配置定位官方 `agy`，不接受网页或 Android 传入任意可执行路径。
- 使用参数数组，禁止 `shell=True` 和字符串拼接命令。
- Windows 为每个新进程建立独立 Job Object，只终止自己创建的进程树。
- stdout 按行读取并限制单行、总量和队列；stderr 有界采集并脱敏，不能无限缓冲。
- 一个流式会话同一时刻只发送一个 Prompt，收到对应最终 `result` 后才允许下一条。
- 父服务始终有 watchdog；不能依赖 CLI 默认超时，因为官方 Headless 默认可以不限制等待时间。
- 取消分为“停止等待”“终止本次自有进程”“Provider 实际已停止”三个状态，不能混报。
- 不读取、不复制 OAuth 文件，不提取缓存凭据，不直接访问 Antigravity 私有接口。
- 使用精确的 `conversation_id` 恢复；禁止用“最近会话”代替目标绑定。
- 会话恢复只节省上下文重建，不作为 Journal、WorkItem 或权限记录。
- 严格解析 `init / step_update / result`，拒绝未知或超界事件；工具事件必须记录为安全异常，而不是当成正常纯文本。

只读安全策略：

- 首版目标是**无本地工具的分析进程**，不是让 `agy` 自由读写项目。
- 工作目录应是隔离、无项目秘密的空目录；实际任务资料通过受控 Prompt 传入。
- 不使用 `--dangerously-skip-permissions`。
- 不继承用户未审查的 `allow`、插件、MCP 和项目指令。
- 权限文档说明工作区读写和部分安全命令在 `auto` 模式可能自动允许，所以“没有人工确认提示”不等于只读。
- 候选策略显式采用 `default` 模式，并用 `deny` 覆盖 `read_file(*)`、`write_file(*)`、`command(*)`、`unsandboxed(*)`、`read_url(*)`、`execute_url(*)`、`mcp(*)`；实际有效性必须按安装版本实测。
- `--sandbox` 只是额外边界，不是工具白名单，也不能代替授权。
- 如果无法证明有效配置、工具为空或所有工具调用均被阻断，则该版本不得启用中心分析。
- Headless 中权限软拒绝可能仍以退出码 0 结束，所以必须检查最终状态、事件流和预期结果，不能只看进程退出码。
- 不自动导入 Gemini CLI 旧配置；迁移工具用于人工迁移，不是无人值守安全证明。

首版不让 `agy` 的 Orchestrator / Subagent 取代 Hub 的 Bot/Worker，也不让它直接操作真实 PTY。后续若把它作为 Worker Provider，需要单独审批协议、审计证据和许可评审。

## 9. 事件、队列和恢复

### 9.1 触发流程

```text
OP26 / Journal 提交 / 任务事件
        │
去重、授权、目标与代次检查
        │
更新本地摘要点，标记需要分析
        │
合并短时间内的重复变化
        │
有界 Coordinator 队列
        │
Provider 分析 + Schema 校验
        │
保存模型断言，界面显示来源和时效
```

普通终端完成事件可以产生本地通知，但不必每次都调用收费模型。优先采用手动“汇总当前项目”、用户提问和明确的重要状态变化触发。

### 9.2 不重新轮询

- 消费现有事件和 Journal 提交钩子，不让中心 Bot 周期性读取整份会话。
- 运行时状态缺口继续使用权威快照校准。
- 多客户端查看同一项目时共享一次摘要计算，不按查看者重复调用模型。
- 分析任务在独立线程或进程中等待网络，不阻塞 daemon 事件循环、终端输入和心跳。

### 9.3 有界与过期

- 首期每个 Ewan 试点只有一个在途分析；等待队列有固定项目数和字节上限。
- 新事件到来时合并尚未开始的旧分析，不无限积累 Prompt。
- 已开始的请求按配置代次和取消版本处理；迟到回复只能标为 `stale`。
- daemon 重启后，`running` 的外部模型请求先核对；不能证明时标为 `unverifiable`，不自动再次发送。
- Relay/Direct 切换只查询原 intent 和分析状态，不重新提交。
- 用户接管 Worker 后，Bot 的 fence 立即失效，迟到的模型回调无法继续派发。

## 10. 隐私与长期记忆

- 默认只发送项目、窗口状态、短结论和证据描述符。
- 原始终端、完整 Journal、diff、账本和文件正文均需按需展开，并显示本次实际上传内容。
- 已知 Token、模型密钥和中继凭据在源端脱敏；脱敏不能保证识别所有秘密，所以不能把“已脱敏”写成“绝对无秘密”。
- 不同项目、所有者和授权频道分别构造上下文，禁止跨租户共用完整会话记忆。
- `MEMORY.md` 只保存用户可审查的长期身份与事实，不保存 socket、输出位置、运行时锁、Cookie、API Key、OAuth Token 或未确认正文。
- 模型原始响应和分析记录属于独立业务数据，不进入公共 `TaskEventStore` 的白名单字段。
- 日志只记录请求 ID、范围、字节数、耗时、状态、错误类别和 Provider 指标，不记录正文。
- 试点明细按既有 7 天留存基线设计清理验收；在真实清理验证前不能宣称自动删除已完成。

## 11. 桌面与 Android 界面计划

### 11.1 配置页

- Provider：`未配置 / Gemini API / Antigravity CLI（条件性试点）`。
- 显示运行电脑、Provider 版本、能力、许可核对状态、配置状态和最近错误类别。
- “测试连接”只发送明确可见的合成小请求，不上传真实窗口。
- 密钥输入沿用当前桌面的受信原生入口；手机和网页不能读取本机 CLI 凭据。
- `agy` 未安装、版本未知、工具未关闭或许可不满足时显示具体不可用原因，不伪造可用状态。

### 11.2 总管面板

- 项目级摘要、待处理项、证据卡和最后更新时间。
- 明确区分“运行时观察”“模型推断”“尚未验证”。
- 点击证据定位到原窗口或已授权 Journal，不把模型回复当证据。
- 显示本次上下文范围、Provider 和配额状态。
- 模型失败时保留原窗口状态和最后一次成功摘要，不清空有效内容。
- “创建 WorkItem”进入独立确认页，不直接写入终端。

### 11.3 模块边界

- 新增 `coordinator.js`：摘要、问答、证据和 Provider 状态。
- 原计划的 `bots.js`：WorkItem、Worker、确认、接管和恢复。
- `workspace.js` 只做组合和已有窗口定位，不继续塞入 Provider、网络和持久化细节。
- Android 复用同一结构化结果，不复制一套模型输出解释规则。

## 12. 代码执行计划

### 12.1 顺序与现有 P0–P6 的关系

不重新排列原有事件、状态、Bot/Worker 和直连主线。根据最新实施记录，P0–P2 已有发布证据；本方案先核对 P3/P4 的当前放行条件，再作为 P4 的增量实施。

| 阶段 | 参考工作量 | 交付 | 放行条件 |
| --- | --- | --- | --- |
| C0 基线与许可门槛 | 0.5–1 天 | 当前源码/稳定版基线、Ewan 资源采样、账号与许可清单、假 Provider 测试边界 | 明确允许的真实账号路径；个人消费计划不作为后台集成依据 |
| C1 公共契约与状态 | 1.5–2 天 | Provider Protocol、请求/结果 Schema、证据校验、配置代次、假 Provider | 无真实账号也能完成全部状态与故障测试 |
| C2 摘要与事件接入 | 1.5–2 天 | 项目摘要、事件去重、有界队列、过期与恢复 | 不新增固定整会话轮询，不影响终端输入和心跳 |
| C3 Gemini API | 1.5–2 天 | 官方 API Provider、只读配置、结构化结果、桌面入口 | 合成服务全套通过，真实账号小请求独立验收 |
| C4 可选 agy 适配器 | 2–3 天 | 版本探测、受控子进程、流式 JSONL、权限验证、超时清理 | 许可允许且实测无工具；任一条件不满足则不启用 |
| C5 Bot/Worker 组合 | 沿用原 P4 | WorkItem、Worker、独立 worktree、nonce/intent、用户接管 | 丢 ACK 不重复 Worker，接管后迟到回调不能发送 |
| C6 双端界面与试点 | 1–2 天 | `coordinator.js`、`bots.js`、Ewan 单项目试点、回滚材料 | Windows/Android、旧版本组合、模型故障和资源隔离通过 |

中心分析新增工作量是独立估算，不与原 P4 的 Worker 工作重复相加。它不是发布日期承诺，也不包含账号授权或外部服务等待时间。

### 12.2 C0：冻结现状，先回答“能否运行”

1. 记录实际工作树、提交、stable 包、现有配置和回滚位置。
2. 核对 P3 的剩余验收口径是否已按最新发布记录关闭；不在本方案中自行宣布关闭。
3. 只读采集 Ewan 的 CPU、内存、磁盘、现有终端数和 SuperMonoAgent 基线指标。
4. 核对官方 `agy` 安装来源、Windows 支持、版本和命令帮助，不读取登录文件。
5. 由用户选择真实账号路径：Gemini API、Enterprise、按量安排或其他明确许可方式。
6. 把“个人账号 CLI 包装不受支持”写成启用阻断条件，而不是只放在说明文字中。
7. 使用合成 Prompt 和无秘密目录做能力验证，真实项目内容保持零上传。

### 12.3 C1：公共契约和假 Provider

拟新增：

- `coordinator_contract.py`：请求、证据、结果、状态和严格 Schema 校验；
- `assistant_provider.py`：Provider 接口、能力描述和错误分类；
- `coordinator_service.py`：队列、取消、配置代次、scope revision 和结果过期；
- `runtime_store.py`：复用原 P4 的 WorkItem / intent 持久边界，不另建一套任务真相。

拟小范围修改：

- `desktop_assistant.py`：只暴露受信配置和有界查询，不暴露任意进程执行；
- `daemon.py`：注册独立生命周期，后台关闭时取消模型等待，不同步阻塞事件循环。

要求：

- 默认 Provider 为未配置，原有 API / Codex 助手行为不变；
- 现有 `AssistantService` 的单窗口对话保持原语义，中心服务不复用其单一 busy 锁处理所有项目；
- 如果复用 Codex 的 Windows Job 代码，将公共进程隔离提取为独立模块并跑原测试，不复制出两套不同清理逻辑；
- 用假 Provider 模拟迟到回复、坏 JSON、错会话、伪造证据、限流、挂死和取消。

### 12.4 C2：事件与摘要接入

拟新增：

- `coordinator_summary.py`：按项目组织短期摘要和证据描述符；
- 必要的持久投影放在 RuntimeStore / Journal 边界中，不把大正文写进公共事件。

接入点：

- `managed_events.py` 只在已提交状态变化后发出内部通知，不改变 OP26 的线上格式；
- `managed_conversation.py` 提供权威目标和回执，不把 Provider busy 误当最终完成；
- `conversation_service.py` 按需读取已确认对话证据；
- `hub.py` 继续负责授权会话定位，不把中心模型加入 PTY 字节循环。

要求：

- 一个项目一次计算，多查看者共享结果；
- 无界面查看时也能保留有界摘要，但不无界调用模型；
- 缺事件时先校准，不对缺口内容自行补造；
- 仅读取元数据时明确显示“未读取终端正文”；
- 不在任务完成 OSC 中注入秘密或模型指令。

### 12.5 C3：Gemini API 正式候选

拟新增 `gemini_api.py`，并保持依赖可审查：

- 先确认项目现有 HTTP 能力；优先标准库和现有有界读取模式，不默认引入大型 SDK；
- 单独实现官方 Gemini 请求与结构化响应，不复用不兼容的 `/chat/completions` 路径；
- 加超时、取消、无工具、模型固定、字节限制、重定向限制和安全错误；
- 先用本机假 HTTPS 服务验证，不将假模型通过写成真实 Gemini 验收；
- 真实验收使用 Ewan 的授权账号和合成问题，记录模型、耗时、Token、限流及数据条款版本；
- 只有真实结构化结果和证据校验通过，才开放一个真实项目的只读摘要。

### 12.6 C4：Antigravity CLI 条件性适配器

拟新增 `antigravity_cli.py`，按需导入，不让缺失 `agy` 阻止 daemon 启动。

编码顺序：

1. 版本、官方路径和有效权限能力探测；
2. 单发 Headless JSON 与超时；
3. stdin/stdout 流式 JSONL 单进程多轮；
4. 固定 conversation ID、配置代次和取消；
5. Windows Job 与进程树清理；
6. 工具拒绝、退出码 0 软拒绝、坏事件和 stderr 上限；
7. 真实合成问答和恶意工具诱导测试；
8. 资源不足、登录过期、更新后不兼容时自动禁用本 Provider。

如果许可门槛不通过，停止在 C4 的设计与假实现，不连接真实个人账号，不通过隐藏命令行参数绕过限制。

### 12.7 C5：接入 Bot/Worker，而非把 CLI 变成超级管理员

按原 P4 新增或完成：

- `bot_service.py`；
- `worker_service.py`；
- `runtime_store.py` 中的 WorkItem、attempt、controller_owner 和幂等 intent；
- `bots.js` 的确认、状态和接管界面。

中心分析只能生成建议。创建 Worker 必须另有一次明确授权；执行命令和文件修改发生在用户批准的独立 Worker 内。Worker 完成通过内部事件通知 Bot，不让 Bot 反复读取整份会话。

### 12.8 C6：双端界面与试点

1. 先桌面、单项目、单 Bot、无自动执行；
2. 再接 Android 只读摘要和确认；
3. 旧后台或缺少能力时隐藏中心入口，保留原窗口和现有助手；
4. Ewan 上运行一个真实授权项目，其他房间不被自动读取；
5. 保存版本、配置哈希、模型版本、请求统计、错误、性能和回滚证据；
6. 试点稳定后才讨论扩大到其他项目或 Worker。

## 13. 测试与验收

### 13.1 单元和集成测试

项目已有测试，新增测试应跟随现有命名和夹具：

- `test_coordinator_contract.py`：Schema、大小、证据和目标范围；
- `test_coordinator_service.py`：nonce、队列、取消、过期、重启和撤权；
- `test_gemini_api.py`：HTTPS、超时、慢响应、无工具、错误脱敏；
- `test_antigravity_cli.py`：JSONL、会话绑定、工具阻断、软拒绝、进程清理；
- `test_bot_service.py`：模型建议不能直接执行，接管 fence 生效；
- 前端 `coordinator.test.cjs`：证据定位、状态来源、请求取消和旧后台降级。

重点故障：重复点击、丢 ACK、乱序事件、配置修改中、Provider 挂死、错误会话恢复、伪造证据、模型限流、daemon 重启、Relay/Direct 换路、用户接管和跨项目读取。

### 13.2 标准回归

在实现对应阶段运行项目标准检查，而不是只测新文件：

```bash
python -m pytest
node --test tests/managed-client.test.cjs tests/workspace-managed.test.cjs tests/android-managed.test.cjs
```

新增测试文件创建后，再加入对应明确测试命令。按当前阶段补跑 Relay、托管、协议、桌面、Android 和发布工具回归。基线已有失败必须单列，不能写成“全量通过”。

### 13.3 真实端到端验收

至少覆盖：

1. Ewan 上一个授权真实项目，其他项目无读取记录；
2. 两个会话的结果摘要和证据定位；
3. 模型不可用时终端、目录、输入和心跳继续工作；
4. 修改任务后旧分析标为过期；
5. 用户确认创建一个 Worker，重复点击只创建一个；
6. 用户接管后迟到的 Bot 回调不能发送；
7. Android 查看同一结果，不能读取 CLI 凭据；
8. 禁用 Provider 后原 SuperMonoAgent 功能不变化；
9. `agy` 如果启用，以诱导写文件、执行命令和调用 MCP 的不可信输入验证全部拒绝；
10. Gemini API 与 CLI 分别记录真实配额和耗时，不能互相替代验收。

### 13.4 性能验收

- 首期一个在途请求，队列和内存始终有界；
- 十个空闲页签不因为中心总管重新产生固定状态轮询；
- 分析网络等待不阻塞 daemon 事件循环；
- 30 分钟稳定性测试无进程泄漏、事件风暴和持续界面阻塞；
- Ewan 的 HELLO、PONG、Relay RTT、Send-Q 和 daemon 处理时间分别记录；
- 中心分析的结果不能宣称修复了 Ewan 的网络或共享上行问题。

## 14. 发布、回滚和兼容

### 14.1 发布单位

- C1–C2 先作为默认关闭的后台能力和合成测试交付。
- C3 的真实 Gemini API 与 C4 的可选 `agy` 分别验收，不能捆绑成“Google 已支持”。
- 涉及本机 CLI、子进程和原生凭据的功能需要 Windows 原生包，不能只靠 UI 热更新。
- Android 可以复用签名 UI，但整体功能上线仍依赖主机端原生能力和授权。
- 版本号沿用原计划的 P4 候选方向，实际版本和发布日期只在发布流程确定后填写。
- 不自动提交、推送、重启线上服务或发布所有终端；每一步都需用户明确安排。

### 14.2 回滚

- 配置开关关闭后，不创建 Provider 进程、不读取新证据、不发送模型请求。
- 回滚只停止新分析和新建 Worker，不关闭现有 PTY，不删除 worktree 或 Journal。
- `agy` 缺失、升级失败、许可变化或凭据失效不得影响 daemon 和 Relay 启动。
- 新数据库表或索引如需引入，先提供兼容读写和回滚方案；不能删除旧记录完成“回滚”。
- 保留上一版签名 UI 和原生安装包；原生降级遵循已有包签名与 Android versionCode 规则。
- 模型已经收到的数据不能靠本地回滚撤回，界面必须如实提示。

## 15. 主要风险与控制

| 风险 | 控制 |
| --- | --- |
| 把技术可行误认为许可允许 | 启用前的账号门槛，个人消费计划不作为 Hub 后台集成 |
| `agy` 自动修改文件或执行命令 | 独立空目录、deny 规则、default 模式、无 allow、实测工具为零 |
| 模型幻觉或伪造证据 | 严格 Schema、引用必须存在、运行时状态不被模型改写 |
| 所有窗口挤入一个上下文 | 摘要优先、3–5 个窗口按需展开、Token/字符/字节三重上限 |
| 单进程成为瓶颈 | 单飞分析、独立队列、按项目隔离状态、可替换 Provider |
| 模型进程拖慢 daemon | 独立线程/进程、watchdog、资源指标、 owned-process-tree 清理 |
| 断线或换路重复提交 | nonce、intent、代次核对，只查询不自动重放 |
| 凭据或秘密进入记忆 | 本机凭据边界、白名单事件、预览上传、禁止秘密写 Markdown |
| CLI 更新破坏协议 | 版本能力探测、严格解析、失败自动禁用、保留 API Provider |
| Ewan 资源不足 | 单任务试点，必要时迁往独立美国常开电脑，不放到 Relay |

## 16. 首版明确不做

- 不把全部终端字节流汇入 Gemini 或 `agy`；
- 不让一个持久进程独占全部任务、权限和 Worker；
- 不提取或共享 Antigravity OAuth Token；
- 不自动轮换账号、绕过配额或访问私有后端；
- 不启用 `--dangerously-skip-permissions`；
- 不让 CLI 自动导入原用户插件、MCP 和未知项目配置；
- 不自动向所有窗口注入命令；
- 不自动提交、推送、合并、删除 worktree 或批准权限；
- 不替换稳定 Relay，不提前并入 DirectTransport；
- 不将 Bot/Worker 或中心模型宣称为 Ewan 延迟修复；
- 不把合成 Provider、文档示例或进程退出码 0 当成真实账号验收。

## 17. 实施完成定义

只有同时满足以下条件，才能称为首版完成：

- Hub 仍是状态、授权和恢复的唯一控制平面；
- 正式 Provider 与可选 CLI Provider 可独立关闭和替换；
- 中心回复可追溯到授权证据，模型失败不影响真实窗口；
- Ewan 的部署、资源、账号许可和真实模型调用均有独立证据；
- 事件驱动没有被新的全会话轮询取代；
- Worker 创建、丢 ACK、接管和重启恢复通过；
- Windows、Android、混合版本和回滚均通过；
- 原始 Relay、CLI 会话和其他项目没有被修改；
- 发布记录明确区分已测、未测和仍未许可的能力。
