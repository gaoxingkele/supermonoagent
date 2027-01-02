'use strict';
(function(root){
  const doc=root.document;
  const labels={completed:'已完成',confirmed:'已完成',final:'已完成',
    idle:'空闲',running:'运行中',busy:'处理中',ready:'就绪',starting:'启动中',
    waiting_user:'等待用户输入',waiting_permission:'等待权限确认',ended:'已结束',error:'出错',failed:'失败',
    interrupted:'终端已中断',turn_failed:'轮次失败',turn_interrupted:'轮次已中断',turn_blocked:'轮次受阻',
    unknown:'结果待确认',unverifiable:'结果待确认'};
  const stateDescriptions={
    ended:'会话已结束（点击可打开窗口或查看历史记录）',
    interrupted:'终端进程已中断（点击可打开窗口检查）',
    turn_failed:'本轮执行失败（点击可打开窗口查看报错详情）',
    turn_interrupted:'本轮执行已中断（点击可打开窗口继续处理）',
    turn_blocked:'本轮执行受阻（等待确认或环境受限，点击打开窗口处理）',
    waiting_permission:'正在等待权限确认（点击打开窗口审批）',
    waiting_user:'正在等待用户输入（点击打开窗口回复）',
    failed:'执行失败（点击可打开窗口检查）',
    error:'运行出错（点击可打开窗口检查）',
    running:'正在运行中',busy:'正在处理中',idle:'当前空闲',ready:'窗口已就绪',starting:'正在启动中'
  };
  const localSourceNames={'recorded-workbench':'本机记录会话','deepseek-pilot':'本机 DeepSeek',
    'codex-pilot':'本机 Codex','project-records':'本机项目记录'};
  const sourceStates={connecting:'正在连接',connected:'已接入',offline:'离线',access_unknown:'待重连',slow:'记录读取慢',unsupported:'旧版后台',unauthorized:'授权异常'};
  const inspectionStates={...sourceStates,partial:'部分窗口未查完',available:'检查完成',supported:'检查完成',ready:'检查完成',
    timeout:'检查超时',timed_out:'检查超时',unavailable:'记录源不可用'};
  const recordingStates={unbound:'尚未绑定记录',bound:'已核实绑定',managed:'已核实托管',
    unverified:'记录待核实',unavailable:'记录不可用',capture_gap:'记录有缺口'};
  const providerNames={codex_cli:'Codex CLI',agy_cli:'Antigravity',deepseek_api:'DeepSeek',kimi_api:'Kimi',kimi_coding_api:'Kimi 编程模型',doubao_api:'豆包',glm_api:'智谱 GLM',
    qwen_api:'千问 Qwen',minimax_api:'MiniMax',gemini_api:'Gemini'};
  const messageLimit=512;
  const pendingQuestionKey='sma.workspace.cockpit.pending-question';
  const automaticUnconfirmed='自动建议设置尚未确认，正在刷新。';
  const styles=`
.cockpit-feed-layout{position:relative;display:flex;flex:1;min-height:0;min-width:0}
.cockpit-feed-layout>#stage{flex:1;min-width:0;min-height:0}
.cockpit-feed{--chat-panel:#171d25;--chat-toolbar:#1b232d;--chat-background:#141a22;--chat-bubble:#252f3c;--chat-border:#33404f;--chat-ink:#e7eef7;--chat-muted:#a7b5c6;--chat-advice:#252d4c;position:absolute;top:0;right:0;bottom:0;width:var(--cockpit-dock-width,min(clamp(320px,42%,460px),calc(100% - 12px)));max-width:calc(100% - 8px);z-index:30;display:flex;flex-direction:column;min-width:0;min-height:0;border-inline-start:1px solid var(--chat-border);background:var(--chat-panel);color:var(--chat-ink);box-shadow:-12px 0 36px rgba(0,0,0,.55)}
.cockpit-feed-resizer{position:absolute;top:0;bottom:0;left:-3px;width:6px;cursor:col-resize;z-index:8;touch-action:none}
.cockpit-feed-resizer::after{content:"";position:absolute;top:0;bottom:0;left:2px;width:2px;background:transparent;transition:background .12s ease}
.cockpit-feed-resizer:hover::after,.cockpit-feed-layout[data-resizing] .cockpit-feed-resizer::after{background:#5e8de6}
.cockpit-feed-layout[data-resizing]{user-select:none;cursor:col-resize}
.cockpit-feed [hidden],.cockpit-feed[hidden]{display:none}
.cockpit-feed-toolbar,.cockpit-feed-controls{display:flex;align-items:center;gap:8px;padding:9px 12px}
.cockpit-feed-toolbar{min-height:49px;background:var(--chat-toolbar);border-bottom:1px solid var(--chat-border)}
.cockpit-feed-toolbar h2{font-size:15px;white-space:nowrap;margin:0;font-weight:650}
.cockpit-feed-badge{font-size:11px;min-height:24px;padding:2px 6px;border-radius:12px;background:#2d3b52;color:#cbdcff;white-space:nowrap}
.cockpit-feed-badge[aria-pressed=true],.cockpit-feed-badge:enabled:hover{background:#415879}
.cockpit-feed-badge:disabled{opacity:1}
.cockpit-feed-toolbar-actions{display:flex;gap:4px;margin-inline-start:auto}
.cockpit-feed-toolbar button,.cockpit-feed-settings button,.cockpit-feed-actions button,.cockpit-feed-latest{font-size:12px}
.cockpit-feed-toolbar button[aria-expanded=true]{background:#344155;color:#e0ebff}
.cockpit-feed-modes{display:flex;gap:6px;padding:4px 10px;background:var(--chat-panel);border-bottom:1px solid var(--chat-border)}
.cockpit-feed-modes button{font-size:12px;color:var(--chat-muted);padding:3px 10px}
.cockpit-feed-modes button[aria-pressed=true]{background:#2d3b52;color:#e1eaff}
.cockpit-feed-settings{max-height:42vh;overflow:auto;border-bottom:1px solid var(--chat-border);background:var(--chat-toolbar)}
.cockpit-feed-settings button,.cockpit-feed-controls select,.cockpit-feed-review button{border:1px solid var(--chat-border);border-radius:6px;min-height:27px}
.cockpit-feed-settings .cockpit-feed-status{margin:4px 0 9px}
.cockpit-feed-settings>.cockpit-feed-refresh{margin:4px 12px 10px}
.cockpit-feed-controls select{min-width:0;flex:1}
.cockpit-feed-inspection{padding:8px 12px;min-height:0;overflow-wrap:anywhere}
.cockpit-feed-inspection-results{max-height:min(230px,32dvh);overflow:auto}
.cockpit-feed-inspection p,.cockpit-feed-inspection h3{margin:5px 0;font-size:12px}
.cockpit-feed-inspection button{border:1px solid var(--border,#333);font-size:12px;text-align:start}
.cockpit-feed-inspection li{display:flex;align-items:baseline;gap:5px;flex-wrap:wrap}
.cockpit-feed-inspection li+li{margin-top:4px}
.cockpit-feed-inspection ul{list-style:none;padding:0;margin:0}
.cockpit-feed-inspection summary{cursor:pointer}
.cockpit-feed-inspection summary+ul{margin-top:5px}
.cockpit-feed-automatic{display:grid;gap:7px;padding:8px 12px;border-bottom:1px solid var(--chat-border);overflow-wrap:anywhere}
.cockpit-feed-automatic p{margin:0}
.cockpit-feed-automatic button{border:1px solid var(--border,#333);font-size:12px}
.cockpit-feed-auto-sources{margin:6px 0;padding:4px 7px;border:1px solid var(--border,#333);font-size:12px}
.cockpit-feed-auto-sources label{display:flex;gap:5px;align-items:center}
.cockpit-feed-status{padding:0 12px;margin:7px 0;color:var(--chat-muted);font-size:12px;overflow-wrap:anywhere}
.cockpit-feed-status:empty{display:none}
.cockpit-feed-transcript{flex:1;display:flex;position:relative;min-height:0;background:var(--chat-background)}
.cockpit-feed-list{width:100%;position:relative;overflow:auto;overflow-anchor:none;min-height:0;padding:8px 12px 14px;outline-offset:-2px}
.cockpit-feed-date{display:table;margin:14px auto 12px;padding:3px 9px;color:var(--chat-muted);background:#232d39;border-radius:20px;font-size:11px}
.cockpit-feed-history{display:block;margin:5px auto 9px;padding:3px 10px;min-height:27px;border:1px solid var(--chat-border);border-radius:14px;color:#bbd3ff;font-size:12px}
.cockpit-feed-history:hover{background:#263851}
.cockpit-feed article{display:grid;gap:3px;margin:12px 0 0;overflow-wrap:anywhere}
.cockpit-feed article[data-continuation]{margin-top:5px}
.cockpit-feed-author{display:flex;align-items:center;gap:6px;min-width:0;font-size:12px;color:var(--chat-muted)}
.cockpit-feed-author strong{color:var(--chat-ink);font-weight:620;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cockpit-feed-sender-label{display:flex;flex-wrap:wrap;align-items:center;gap:4px 6px;min-width:0;flex:1}
.cockpit-feed-avatar{flex:0 0 24px;height:24px;display:grid;place-items:center;border:1px solid hsl(var(--chat-sender-hue) 27% 44%);border-radius:7px;background:hsl(var(--chat-sender-hue) 27% 29%);color:#f0f5ff;font-size:12px;font-weight:700}
.cockpit-feed-avatar svg{width:15px;height:15px;display:block}
.cockpit-feed-avatar[data-tool=claude]{background:#3a241d;border-color:#9e5940;color:#f3a384}
.cockpit-feed-avatar[data-tool=codex]{background:#18332c;border-color:#2c7a63;color:#6ce0b8}
.cockpit-feed-avatar[data-tool=gemini]{background:#1d2c46;border-color:#446db0;color:#8bbcff}
.cockpit-feed-avatar[data-tool=deepseek]{background:#1b2b4a;border-color:#3f6cc2;color:#7fb0ff}
.cockpit-feed-avatar[data-tool=grok]{background:#252a33;border-color:#5a6578;color:#e2e8f0}
.cockpit-feed-avatar[data-tool=kimi]{background:#242646;border-color:#565cb0;color:#a9b0ff}
.cockpit-feed-avatar[data-tool=cursor]{background:#232c38;border-color:#546782;color:#cfe0f5}
.cockpit-feed-avatar[data-tool=terminal]{background:#1e2631;border-color:#425268;color:#b8c7dc}
.cockpit-feed-message{justify-self:start;max-width:calc(100% - 33px);margin-inline-start:33px;min-width:min(155px,calc(100% - 33px));border:1px solid var(--chat-border);border-radius:5px 12px 12px 12px;background:var(--chat-bubble);padding:8px 10px 6px;text-align:start;display:grid;gap:5px;white-space:normal;color:var(--chat-ink)}
.cockpit-feed-message:hover{background:#303e50;border-color:#627794}
.cockpit-feed-head{display:flex;align-items:center;justify-content:space-between;gap:8px;min-width:0}
.cockpit-feed-state-badge{display:inline-flex;align-items:center;padding:1px 7px;border-radius:10px;font-size:11px;font-weight:600;background:#29384a;color:#cbe0ff;border:1px solid #3f5570}
.cockpit-feed-state-badge[data-tone=ok]{background:#1d3a2c;color:#9be7b9;border-color:#2f6348}
.cockpit-feed-state-badge[data-tone=warn]{background:#3d321c;color:#f5d58b;border-color:#69542b}
.cockpit-feed-state-badge[data-tone=err]{background:#422328;color:#f7a6b0;border-color:#733b44}
.cockpit-feed-meta{display:flex;align-items:center;justify-content:flex-end;gap:6px;color:var(--chat-muted);font-size:11px;margin-inline-start:auto}
.cockpit-feed-read{font-size:14px;line-height:1;color:#a2a9b4}
.cockpit-feed-read[data-read]{color:#85d4a7}
.cockpit-feed-text,.cockpit-feed-review{white-space:pre-wrap;line-height:1.5;overflow-wrap:anywhere}
.cockpit-feed-text{font-size:13px}
.cockpit-feed article[data-state] .cockpit-feed-message{background:#1c2530;border-color:#2e3c4d;color:#d6e2f0}
.cockpit-feed article[data-state] .cockpit-feed-message:hover{background:#283545;border-color:#536a86}
.cockpit-feed-raw{margin:2px 0 0 33px;padding:4px 8px;border:1px solid var(--chat-border);border-radius:7px;background:#18202a;font-size:12px;color:var(--chat-muted);max-width:calc(100% - 33px)}
.cockpit-feed-raw summary{cursor:pointer;user-select:none;color:#9fc0f5;font-size:11px}
.cockpit-feed-raw p{margin:6px 0 2px;color:var(--chat-ink);font-size:12px}
.cockpit-live-section{flex:1;display:flex;flex-direction:column;min-height:0;background:var(--chat-background)}
.cockpit-live-tabrow{flex:none;display:flex;align-items:stretch;min-height:34px;border-bottom:1px solid var(--chat-border);background:var(--chat-toolbar)}
.cockpit-live-tab-actions{flex:none;display:flex;align-items:center;gap:2px;padding:0 5px 0 2px;margin-inline-start:auto;border-inline-start:1px solid #263140}
.cockpit-live-icon-btn{width:26px;height:26px;min-height:26px;padding:0;display:inline-flex;align-items:center;justify-content:center;border-radius:6px;border:1px solid transparent;background:transparent;color:var(--chat-muted);font-size:14px;line-height:1}
.cockpit-live-icon-btn:hover{background:#ffffff12;color:var(--chat-ink)}
.cockpit-live-icon-btn[aria-expanded=true]{background:#344155;color:#e0ebff}
.cockpit-live-bar{flex:none;display:flex;align-items:center;justify-content:space-between;gap:8px;padding:4px 10px;border-bottom:1px solid var(--chat-border);background:var(--chat-panel);font-size:11px;color:var(--chat-muted)}
.cockpit-live-bar button{border:1px solid var(--chat-border);border-radius:6px;min-height:22px;font-size:11px;padding:1px 8px;flex:none}
.cockpit-live-filters{position:relative;flex:1;min-width:0;display:flex;align-items:flex-end;flex-wrap:nowrap;overflow-x:auto;overflow-y:hidden;scrollbar-width:none;gap:2px;min-height:34px;box-sizing:border-box;padding:5px 6px 0;background:transparent}
.cockpit-live-filters::-webkit-scrollbar{display:none}
.cockpit-live-filters button{flex:none;white-space:nowrap;max-width:180px;overflow:hidden;text-overflow:ellipsis;font-size:12px;line-height:18px;padding:4px 12px;min-height:28px;margin-bottom:-1px;border-radius:8px 8px 0 0;border:1px solid transparent;border-bottom:none;background:transparent;color:var(--chat-muted)}
.cockpit-live-filters button:hover{background:#ffffff0d;color:var(--chat-ink)}
.cockpit-live-filters button[aria-pressed=true]{background:var(--chat-background);border-color:var(--chat-border);color:#e6f0ff;box-shadow:inset 0 2px 0 #6ea8fe}
.cockpit-live-filters button[data-alert]{color:#f7b5be}
.cockpit-live-filters button[data-alert][aria-pressed=true]{color:#ffe6ea;box-shadow:inset 0 2px 0 #e06c75}
@keyframes cockpit-live-breathe{0%,100%{border-color:#5e8de6;box-shadow:0 0 0 1px #5e8de655,0 0 8px #4f86f738}50%{border-color:#8ec0ff;box-shadow:0 0 0 2px #7cb3ffaa,0 0 16px #5d9bff88}}
@keyframes cockpit-live-avatar-breathe{0%,100%{box-shadow:0 0 0 0 #6ea8fe66}50%{box-shadow:0 0 0 5px #6ea8fe00}}
.cockpit-feed article[data-live-active] .cockpit-feed-message{border-color:#5e8de6;background:#26364c;box-shadow:inset 3px 0 0 #6ea8fe}
.cockpit-feed article[data-live-streaming] .cockpit-feed-message{border-color:#6ea8fe;background:#243854;animation:cockpit-live-breathe 1.8s ease-in-out infinite}
.cockpit-feed article[data-live-streaming][data-live-active] .cockpit-feed-message{box-shadow:inset 3px 0 0 #8ec0ff,0 0 12px #5d9bff66}
.cockpit-feed article[data-live-streaming] .cockpit-feed-avatar{animation:cockpit-live-avatar-breathe 1.8s ease-in-out infinite}
@media (prefers-reduced-motion:reduce){.cockpit-feed article[data-live-streaming] .cockpit-feed-message,.cockpit-feed article[data-live-streaming] .cockpit-feed-avatar{animation:none}}
html[data-page-hidden] .cockpit-feed article[data-live-streaming] .cockpit-feed-message,html[data-page-hidden] .cockpit-feed article[data-live-streaming] .cockpit-feed-avatar{animation-play-state:paused!important}
.cockpit-feed article[data-live-tone=ok] .cockpit-feed-author strong{color:#8ee8b3}
.cockpit-feed article[data-live-tone=warn] .cockpit-feed-author strong{color:#ffd479}
.cockpit-feed article[data-live-tone=err] .cockpit-feed-author strong{color:#ff9aa6}
.cockpit-feed article[data-live-tone=info] .cockpit-feed-author strong{color:#9ec5fe}
.cockpit-feed-text[data-summary-state=updating]{color:#8d9aaa}
.cockpit-feed-text[data-summary-state=settled]{color:#f3f7fc}
.cockpit-live-active-tag{display:inline-flex;align-items:center;padding:0 5px;border-radius:8px;font-size:10px;background:#233959;color:#9fc5ff;border:1px solid #3f669e}
.cockpit-live-card-tools{display:flex;align-items:flex-start;justify-content:space-between;gap:6px;margin:2px 0 0 33px;max-width:calc(100% - 33px)}
.cockpit-live-card-tools .cockpit-feed-raw{margin:0;flex:1;min-width:0;max-width:none}
.cockpit-live-retry{flex:none;border:1px solid var(--chat-border);border-radius:6px;min-height:23px;padding:1px 7px;font-size:11px;color:#a9c7fc;background:#18202a}
.cockpit-live-retry:hover{background:#243347;border-color:#536a86}
.cockpit-live-suggest{flex:none;border:1px solid #49679c;border-radius:6px;min-height:23px;padding:1px 8px;font-size:11px;font-weight:600;color:#e6f0ff;background:#263b5e}
.cockpit-live-suggest:hover:enabled{background:#324d7a;border-color:#6d94d6}
.cockpit-live-suggest:disabled{opacity:.65}
.cockpit-live-advice{margin:5px 0 0 33px;padding:8px 10px;border:1px solid #3d4971;border-radius:9px;background:var(--chat-advice);font-size:12px;line-height:1.5;max-width:calc(100% - 33px);display:grid;gap:6px}
.cockpit-live-advice-head{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:11px;color:#b8c8fd}
.cockpit-live-advice-head-right{display:flex;align-items:center;gap:6px;margin-inline-start:auto}
.cockpit-live-advice-close{border:1px solid transparent;border-radius:5px;min-width:20px;height:20px;padding:0 5px;font-size:14px;line-height:1;color:#b8c8fd;background:transparent;cursor:pointer}
.cockpit-live-advice-close:hover{background:#344369;border-color:#556591;color:#ffffff}
.cockpit-live-advice-text{margin:0;white-space:pre-wrap;color:#ebf0ff;user-select:text}
.cockpit-live-advice-actions{display:flex;gap:6px;flex-wrap:wrap}
.cockpit-live-advice-actions button{border:1px solid #556591;border-radius:6px;min-height:23px;padding:1px 8px;font-size:11px;background:#303d61;color:#ebf0ff}
.cockpit-advice-backdrop{position:fixed;inset:0;z-index:95;display:flex;align-items:center;justify-content:center;padding:16px;background:rgba(6,10,18,.72);backdrop-filter:blur(3px)}
.cockpit-advice-backdrop[hidden]{display:none}
.cockpit-advice-dialog{width:min(760px,94vw);max-height:88vh;display:flex;flex-direction:column;background:#161d27;color:#e7eef7;border:1px solid #3c4f69;border-radius:12px;box-shadow:0 24px 64px rgba(0,0,0,.65);overflow:hidden}
.cockpit-advice-head{flex:none;display:flex;align-items:center;justify-content:space-between;gap:10px;padding:12px 16px;background:#1b2432;border-bottom:1px solid #314157;flex-wrap:wrap}
.cockpit-advice-head-title{min-width:0;flex:1}
.cockpit-advice-head-title h3{margin:0;font-size:15px;font-weight:650;color:#eef4ff}
.cockpit-advice-head-title p{margin:2px 0 0;font-size:11px;color:#9eb0c9;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cockpit-advice-head-tools{display:flex;align-items:center;gap:6px;flex:none}
.cockpit-advice-head-tools select,.cockpit-advice-head-tools button{border:1px solid #3e526e;border-radius:7px;background:#222e40;color:#e7eef7;font-size:12px;min-height:29px;padding:3px 9px}
.cockpit-advice-head-tools button:hover:enabled{background:#2d3e57;border-color:#5f83b5}
.cockpit-advice-close{min-width:30px;font-size:16px;line-height:1;padding:0 7px}
.cockpit-advice-status-wrap{flex:none;padding:8px 16px 0}
.cockpit-advice-status-box{padding:6px 10px;border:1px solid #304159;border-radius:8px;background:#101620;height:4.9em;min-height:4.9em;max-height:4.9em;overflow-y:auto;scroll-behavior:smooth}
.cockpit-advice-status-box[data-state=loading]{border-color:#4b74b8;background:#111a2b}
.cockpit-advice-status-box[data-state=ok]{border-color:#2f6348}
.cockpit-advice-status-box[data-state=err]{border-color:#8a434d;background:#241619}
.cockpit-advice-status-log{display:flex;flex-direction:column;gap:2px;font-size:11px;line-height:1.45;color:#b8c7dc}
.cockpit-advice-status-line{display:flex;align-items:flex-start;gap:6px;overflow-wrap:anywhere}
.cockpit-advice-status-line.is-active{color:#dbeafe;font-weight:500}
.cockpit-advice-status-line.is-ok{color:#9be7b9}
.cockpit-advice-status-line.is-err{color:#fca5a5}
.cockpit-advice-dot{flex:none;width:6px;height:6px;margin-top:5px;border-radius:50%;background:#60a5fa}
@keyframes cockpit-advice-pulse{50%{opacity:.25}}
.cockpit-advice-status-box[data-state=loading] .cockpit-advice-status-line:last-child .cockpit-advice-dot{background:#5edc8b;animation:cockpit-advice-pulse .9s ease-in-out infinite}
.cockpit-advice-status-line.is-ok .cockpit-advice-dot{background:#5edc8b}
.cockpit-advice-status-line.is-err .cockpit-advice-dot{background:#f87171}
.cockpit-advice-body{flex:1;min-height:0;overflow-y:auto;padding:10px 16px 14px;display:grid;gap:10px;align-content:start}
.cockpit-advice-card{border:1px solid #2e3d52;border-radius:9px;background:#1b2431;padding:9px 11px;display:grid;gap:6px}
.cockpit-advice-card label{font-size:11px;color:#9eb0c9;font-weight:600}
.cockpit-advice-title-row{display:flex;align-items:center;gap:8px}
.cockpit-advice-title-row input{flex:1;min-width:0;padding:6px 9px;border:1px solid #3a4c66;border-radius:6px;background:#111720;color:#eef4ff;font-size:13px}
.cockpit-advice-title-row button{flex:none;min-height:31px;padding:4px 12px;border:1px solid #4a689c;border-radius:6px;background:#263b5e;color:#e6f0ff;font-size:12px;font-weight:600}
.cockpit-advice-title-row button:hover:enabled{background:#314d7b}
.cockpit-advice-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
@media (max-width:620px){.cockpit-advice-grid{grid-template-columns:1fr}}
.cockpit-advice-kv{border:1px solid #2c3a4e;border-radius:8px;background:#151d28;padding:7px 9px;display:grid;gap:3px}
.cockpit-advice-kv.is-wide{grid-column:1/-1}
.cockpit-advice-kv.is-discussion{border-color:#445a82;background:#1a2436}
.cockpit-advice-kv strong{font-size:11px;color:#9ec5fe;font-weight:600}
.cockpit-advice-kv p{margin:0;font-size:12px;line-height:1.5;color:#e8eff9;white-space:pre-wrap;overflow-wrap:anywhere;user-select:text}
.cockpit-advice-research summary{cursor:pointer;font-size:12px;font-weight:600;color:#b8d7ff}
.cockpit-advice-list{margin:6px 0 0;padding-left:18px;display:grid;gap:5px;font-size:12px;line-height:1.45;color:#dce8f7}
.cockpit-advice-list li{overflow-wrap:anywhere;user-select:text}
.cockpit-advice-list strong{color:#f3f7ff}
.cockpit-advice-list a{color:#8cc2ff;text-decoration:underline}
.cockpit-advice-prompt-box{display:grid;gap:5px}
.cockpit-advice-prompt-box label{font-size:12px;color:#b6c6dc;font-weight:600}
.cockpit-advice-prompt-box textarea{width:100%;min-height:120px;max-height:30vh;resize:vertical;padding:8px 10px;border:1px solid #3d506b;border-radius:8px;background:#101620;color:#eef4ff;font:13px/1.55 inherit;box-sizing:border-box}
.cockpit-advice-foot{flex:none;display:flex;align-items:center;justify-content:flex-end;gap:8px;padding:10px 16px;background:#1b2432;border-top:1px solid #314157;flex-wrap:wrap}
.cockpit-advice-foot button{min-height:33px;padding:5px 14px;border-radius:7px;border:1px solid #485e7e;background:#243349;color:#e8f0ff;font-size:12px;font-weight:600}
.cockpit-advice-foot button:hover:enabled{background:#2f4463}
.cockpit-advice-foot .cockpit-advice-send{background:#d8eadf;color:#11261a;border-color:#b5d6c1}
.cockpit-advice-foot .cockpit-advice-send:hover:enabled{background:#c5e1d0}
.cockpit-advice-foot button:disabled,.cockpit-advice-head-tools button:disabled,.cockpit-advice-title-row button:disabled{opacity:.55}
.cockpit-feed-actions{display:flex;flex-wrap:wrap;gap:5px}
.cockpit-feed-message-action{justify-self:start;margin-inline-start:33px;padding:2px 4px;min-height:23px;color:#a9c7fc;font-size:11px}
.cockpit-feed-advice{justify-self:end;max-width:calc(100% - 20px);background:var(--chat-advice);border:1px solid #3d4971;border-radius:12px 5px 12px 12px;padding:8px 10px;line-height:1.5}
.cockpit-feed-advice p{margin:3px 0 6px;user-select:text}
.cockpit-feed-advice strong{font-weight:600;font-size:11px;color:#b8c8fd}
.cockpit-feed-advice button{font-size:11px;min-height:25px;border:1px solid #556591;background:#303d61;color:#ebf0ff;padding:3px 6px}
.cockpit-feed-review{margin:5px 0 0 33px;padding:8px;background:var(--chat-toolbar);border:1px solid var(--chat-border);border-radius:8px;font-size:12px}
.cockpit-feed-review p{margin:0 0 6px}
.cockpit-feed-latest{position:absolute;inset:auto 16px 13px auto;border:1px solid #56729d;border-radius:16px;background:#293c57;color:#ebf2ff;box-shadow:0 2px 8px #10141c90;z-index:1;min-height:31px}
.cockpit-feed-latest:hover{background:#354e70}
.cockpit-feed-empty{margin:24px 0;text-align:center;color:var(--chat-muted);font-size:12px}
.cockpit-assistant{display:flex;flex:1;flex-direction:column;min-height:0;background:var(--chat-background)}
.cockpit-assistant-tools{padding:6px 10px;border-bottom:1px solid var(--chat-border)}
.cockpit-assistant-tools>div{display:flex;align-items:center;gap:6px}
.cockpit-assistant-tools label,.cockpit-assistant-tools button{flex:none;font-size:11px}
.cockpit-assistant-tools select{flex:1;min-width:0;font-size:11px}
.cockpit-assistant-tools button{border:1px solid var(--chat-border);min-height:27px}
.cockpit-assistant-tools>.cockpit-feed-status{padding:0;margin:5px 0 0}
.cockpit-assistant-log{overflow:auto;flex:1;min-height:0;padding:10px 14px;display:flex;flex-direction:column;gap:12px}
.cockpit-assistant-log .cockpit-feed-empty{margin:auto 0;padding:15px 0}
.cockpit-assistant-bubble{max-width:92%;white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.55;font-size:13px}
.cockpit-assistant-bubble p{margin:3px 0 0}
.cockpit-assistant-bubble strong{font-size:11px;color:#c1cff1}
.cockpit-assistant-user{align-self:flex-end;padding:8px 11px;background:#293952;border:1px solid #425676;border-radius:12px 5px 12px 12px}
.cockpit-assistant-reply{align-self:flex-start;padding:7px 0;color:var(--chat-ink)}
.cockpit-assistant-compose{padding:9px 10px;background:var(--chat-toolbar);border-top:1px solid var(--chat-border)}
.cockpit-assistant-evidence{display:flex;gap:4px 8px;flex-wrap:wrap;margin:0 0 6px;padding:0;list-style:none}
.cockpit-assistant-evidence li{display:flex;align-items:center;gap:5px;font-size:11px;overflow-wrap:anywhere}
.cockpit-assistant-evidence button{min-height:24px;color:var(--chat-muted)}
.cockpit-assistant-compose textarea{display:block;width:100%;min-height:64px;max-height:140px;resize:vertical;color:var(--chat-ink);background:var(--chat-background);border:1px solid #53647d;border-radius:8px;padding:8px;line-height:1.45}
.cockpit-assistant-compose textarea:focus-visible{outline:2px solid #99bcff;outline-offset:1px}
.cockpit-assistant-actions{display:flex;justify-content:flex-end;align-items:center;gap:6px;margin-top:5px;font-size:11px;color:var(--chat-muted)}
.cockpit-assistant-actions .cockpit-assistant-clear{margin-inline-end:auto}
.cockpit-assistant-actions .primary{background:#b6ccfa;color:#152740;font-size:12px;min-height:28px}
.cockpit-assistant-review,.cockpit-assistant-clear-review{margin:5px 0;padding:7px;max-height:25vh;overflow:auto;border:1px solid var(--chat-border);border-radius:7px}
.cockpit-assistant-review p,.cockpit-assistant-clear-review p{font-size:11px;white-space:pre-wrap;overflow-wrap:anywhere;margin:4px 0}
.cockpit-feed button:focus-visible,.cockpit-feed select:focus-visible{outline:2px solid #99bcff;outline-offset:1px}
@media(max-width:800px){.cockpit-feed-toolbar,.cockpit-feed-controls,.cockpit-feed-inspection,.cockpit-feed-automatic{padding-inline:8px}.cockpit-feed-list{padding-inline:8px}.cockpit-feed-toolbar h2{font-size:14px}}
`;

  function node(tag,content,className){
    const el=doc.createElement(tag);
    if(content!==undefined)el.textContent=content;
    if(className)el.className=className;
    return el;
  }

  function button(text,run){
    const el=node('button',text);el.type='button';el.addEventListener('click',run);return el;
  }

  function profileLabel(profile){
    const name=providerNames[profile.provider]||profile.provider;
    return [name,profile.model].filter(Boolean).join(' · ');
  }

  function automaticSourceIds(values){
    if(!Array.isArray(values)||!values.length||values.length>16||
       !values.every(value=>typeof value==='string'&&/^[A-Za-z0-9_-]{1,64}$/.test(value))||
       new Set(values).size!==values.length)return null;
    return [...values].sort();
  }

  function sameAutomaticSources(left,right){
    return JSON.stringify(left??null)===JSON.stringify(right??null);
  }

  function automaticState(value){
    if(typeof value?.enabled!=='boolean'||value.enabled&&(typeof value.provider!=='string'||!value.provider))return null;
    const model=value.enabled&&typeof value.model==='string'&&value.model?value.model:null;
    const sources=value.enabled&&Object.hasOwn(value,'sources')?automaticSourceIds(value.sources):undefined;
    if(sources===null)return null;
    return {...(sources?{sources}:{}),enabled:value.enabled,provider:value.enabled?value.provider:null,model};
  }

  function sameAutomaticProfile(state,profile){
    return !!profile&&state.provider===profile.provider&&(!state.model||state.model===profile.model);
  }

  function messageTime(value){
    if(typeof value==='number')return value<1e12?value*1000:value;
    return typeof value==='string'?Date.parse(value)||0:0;
  }

  function orderedMessages(items){
    const ids=new Set(), events=new Set();
    return (Array.isArray(items)?items:[]).filter(item=>{
      if(typeof item?.id!=='string'||!item.id||ids.has(item.id)||!['final','state'].includes(item.kind))return false;
      const key=item.event_id?JSON.stringify([item.host_installation_id,item.journal_id,item.seq,item.event_id]):null;
      if(key&&events.has(key))return false;
      ids.add(item.id);
      if(key)events.add(key);
      return true;
    }).sort((left,right)=>messageTime(left.timestamp)-messageTime(right.timestamp)).slice(-messageLimit);
  }

  function selectTarget(message,hosts){
    if(!['endpoint','window_id','session_id','generation'].every(key=>
      typeof message[key]==='string'&&message[key])||typeof message.room!=='string')return null;
    const targets=hosts.filter(host=>host.targets.some(target=>target.window_id===message.window_id&&
      target.session_id===message.session_id&&target.generation===message.generation));
    const matches=targets.filter(host=>host.endpoint===message.endpoint&&host.room===message.room&&
      (!host.installation||!message.host_installation_id||host.installation===message.host_installation_id));
    if(matches.length)return matches.find(host=>host.active)||(matches.length===1?matches[0]:null);
    return targets.find(host=>host.localAlias&&host.installation&&host.installation===message.host_installation_id)||null;
  }

  function install({stage,menu,target,waitForTarget,openTarget,openArchive,bindTarget,copy,fit,openLocalAgy,
    liveWindows,openLiveWindow,collectLiveDialogue,renameLiveWindow,setLiveMonitoring,refreshLiveWindows,
    initiallyOpen=false,native=()=>root.pywebview?.api}){
    const hasLiveMode=typeof liveWindows==='function'&&typeof openLiveWindow==='function';
    const toggle=button('终端群聊',()=>setOpen(dock.hidden));
    toggle.id='menu-cockpit-feed';
    toggle.hidden=true;
    toggle.setAttribute('role','menuitem');
    toggle.setAttribute('aria-expanded','false');
    toggle.setAttribute('aria-controls','cockpit-feed');
    menu.append(toggle);
    const railToggle=doc.getElementById?.('rail-cockpit-chat')||null;
    const railDot=railToggle?.querySelector?.('.rail-dot')||null;
    if(railToggle){
      railToggle.addEventListener('click',()=>setOpen(dock.hidden));
      railToggle.hidden=true;
    }

    const layout=node('div',undefined,'cockpit-feed-layout');
    const dock=node('aside',undefined,'cockpit-feed');
    dock.id='cockpit-feed';dock.hidden=true;dock.setAttribute('aria-label','终端群聊');
    const resizer=node('div',undefined,'cockpit-feed-resizer');
    resizer.setAttribute('role','separator');
    resizer.setAttribute('aria-orientation','vertical');
    resizer.setAttribute('aria-label','拖动调整右侧栏宽度');
    resizer.title='左右拖动调整宽度（双击恢复默认）';
    const dockWidthStorageKey='sma.workspace.cockpit.dock-width.v1';
    const applyDockWidth=px=>{
      if(typeof px==='number'&&Number.isFinite(px)&&px>=240){
        layout.style?.setProperty?.('--cockpit-dock-width',Math.round(px)+'px');
      }else{
        layout.style?.removeProperty?.('--cockpit-dock-width');
      }
    };
    try{
      const savedWidth=Number(root.localStorage?.getItem(dockWidthStorageKey));
      if(Number.isFinite(savedWidth)&&savedWidth>=240&&savedWidth<=1200)applyDockWidth(savedWidth);
    }catch{}
    let resizePointerId=null;
    const stopResize=()=>{
      if(resizePointerId===null)return;
      resizePointerId=null;
      layout.removeAttribute('data-resizing');
      fit();
    };
    resizer.addEventListener('pointerdown',event=>{
      if(event.button!==undefined&&event.button!==0)return;
      event.preventDefault?.();
      resizePointerId=event.pointerId??0;
      layout.setAttribute('data-resizing','');
      resizer.setPointerCapture?.(resizePointerId);
    });
    resizer.addEventListener('pointermove',event=>{
      if(resizePointerId===null)return;
      const rect=layout.getBoundingClientRect?.();
      if(!rect||!rect.width)return;
      const maxW=Math.max(280,Math.floor(rect.width*0.82));
      const nextW=Math.max(240,Math.min(maxW,Math.round(rect.right-event.clientX)));
      applyDockWidth(nextW);
      try{root.localStorage?.setItem(dockWidthStorageKey,String(nextW));}catch{}
    });
    resizer.addEventListener('pointerup',stopResize);
    resizer.addEventListener('pointercancel',stopResize);
    resizer.addEventListener('dblclick',()=>{
      applyDockWidth(null);
      try{root.localStorage?.removeItem(dockWidthStorageKey);}catch{}
      fit();
    });
    const heading=node('h2','终端群聊');
    const unreadBadge=button('',()=>toggleUnread());unreadBadge.className='cockpit-feed-badge';unreadBadge.hidden=true;
    unreadBadge.setAttribute('aria-pressed','false');
    const settings=node('section',undefined,'cockpit-feed-settings');settings.id='cockpit-feed-settings';settings.hidden=true;
    settings.setAttribute('aria-label','群聊设置');
    const settingsButton=button('设置',()=>setSettings(settings.hidden));
    settingsButton.setAttribute('aria-label','群聊设置');settingsButton.setAttribute('aria-controls',settings.id);
    settingsButton.setAttribute('aria-expanded','false');
    const refreshButton=button('刷新',()=>void refresh());
    refreshButton.className='cockpit-feed-refresh';
    const close=button('收起',()=>{setOpen(false);doc.getElementById('app-menu-toggle')?.focus();});
    const toolbarActions=node('div',undefined,'cockpit-feed-toolbar-actions');toolbarActions.append(settingsButton,close);
    const toolbar=node('div',undefined,'cockpit-feed-toolbar');toolbar.append(heading,unreadBadge,toolbarActions);
    const modes=node('div',undefined,'cockpit-feed-modes');modes.hidden=true;
    const liveMode=hasLiveMode?button('实时窗口',()=>{userPickedView=true;setView('live');}):null;
    const activityMode=button('窗口动态',()=>{userPickedView=true;setView('feed');});
    const assistantMode=button('助手对话',()=>{userPickedView=true;setView('assistant');});
    if(liveMode){liveMode.setAttribute('aria-pressed','false');modes.append(liveMode);}
    activityMode.setAttribute('aria-pressed','true');assistantMode.setAttribute('aria-pressed','false');
    if(hasLiveMode){activityMode.hidden=true;assistantMode.hidden=true;}
    modes.append(activityMode,assistantMode);
    const models=node('select');models.id='cockpit-feed-provider';
    const modelLabel=node('label','建议模型');modelLabel.htmlFor=models.id;
    const controls=node('div',undefined,'cockpit-feed-controls');controls.append(modelLabel,models);controls.hidden=true;
    const automaticPanel=node('section',undefined,'cockpit-feed-automatic');
    automaticPanel.id='cockpit-feed-automatic';automaticPanel.hidden=true;
    automaticPanel.setAttribute('aria-label','自动建议');
    const automaticLabel=node('p');automaticLabel.setAttribute('role','status');
    const automaticAction=button('启用自动建议',reviewAutomatic);
    const automaticOff=button('关闭自动建议',()=>void saveAutomatic(false));
    const automaticActions=node('div',undefined,'cockpit-feed-actions');
    automaticActions.append(automaticAction,automaticOff);
    const automaticConfirm=node('div',undefined,'cockpit-feed-review');automaticConfirm.hidden=true;
    const automaticDisclosure=node('p');
    const automaticScope=node('fieldset',undefined,'cockpit-feed-auto-sources');automaticScope.hidden=true;
    const automaticScopeOptions=node('div');
    automaticScope.append(node('legend','生效来源'),automaticScopeOptions);
    const automaticApprove=button('确认启用自动建议',()=>void saveAutomatic(true));
    const automaticCancel=button('取消',()=>{automaticReview=null;render();});
    const automaticReviewActions=node('div',undefined,'cockpit-feed-actions');
    automaticReviewActions.append(automaticApprove,automaticCancel);
    automaticConfirm.append(automaticDisclosure,automaticScope,automaticReviewActions);
    automaticPanel.append(automaticLabel,automaticActions,automaticConfirm);
    const inspection=node('section',undefined,'cockpit-feed-inspection');
    inspection.id='cockpit-feed-inspection';inspection.hidden=true;
    inspection.setAttribute('aria-label','记录源检查');
    const inspectAction=button('检查记录源',()=>void inspectSources());
    inspectAction.id='cockpit-feed-inspect';
    const inspectionBody=node('div');inspectionBody.hidden=true;
    inspectionBody.id='cockpit-feed-inspection-details';
    inspectAction.setAttribute('aria-expanded','false');
    inspectAction.setAttribute('aria-controls',inspectionBody.id);
    const inspectionStatus=node('p');inspectionStatus.setAttribute('role','status');
    const inspectionScope=node('p','仅检查本机已配置、已授权的记录来源。');
    const inspectionResults=node('div',undefined,'cockpit-feed-inspection-results');
    inspectionResults.setAttribute('aria-label','记录源检查结果');
    const inspectionClose=button('收起检查',closeInspection);
    inspectionBody.append(inspectionScope,inspectionStatus,inspectionResults,inspectionClose);
    inspection.append(inspectAction,inspectionBody);
    const sources=node('details',undefined,'cockpit-feed-inspection');sources.hidden=true;
    const sourceSummary=node('summary');
    const sourceList=node('ul');
    sourceList.setAttribute('aria-label','群聊来源状态');
    sources.append(sourceSummary,sourceList);
    const enrolledPanel=node('section',undefined,'cockpit-feed-inspection');enrolledPanel.hidden=true;
    enrolledPanel.setAttribute('aria-label','已加入的群聊来源');
    const enrolledList=node('ul');
    const enrolledStatus=node('p');enrolledStatus.setAttribute('role','status');
    enrolledPanel.append(node('h3','已加入的群聊来源'),enrolledList,enrolledStatus);
    const status=node('p',undefined,'cockpit-feed-status');status.setAttribute('role','status');
    const transcript=node('div',undefined,'cockpit-feed-transcript');
    const items=node('div',undefined,'cockpit-feed-list');items.tabIndex=0;
    items.setAttribute('role','list');items.setAttribute('aria-label','窗口消息');
    const loadEarlier=button('查看更早消息',()=>void loadHistory());
    loadEarlier.className='cockpit-feed-history';loadEarlier.hidden=true;
    const latest=button('回到最新',()=>{items.scrollTop=items.scrollHeight;updateLatest();items.focus?.();});
    latest.className='cockpit-feed-latest';latest.hidden=true;
    transcript.append(items,latest);
    const assistant=node('section',undefined,'cockpit-assistant');assistant.hidden=true;
    assistant.setAttribute('aria-label','助手对话');
    const questionModels=node('select');questionModels.id='cockpit-assistant-provider';
    const questionModelLabel=node('label','问答模型');questionModelLabel.htmlFor=questionModels.id;
    const agyButton=button('AGY CLI',()=>void launchAgy());
    agyButton.title='打开本机 Antigravity CLI';agyButton.hidden=true;
    const agyStatus=node('p',undefined,'cockpit-feed-status');agyStatus.setAttribute('role','status');
    const modelRow=node('div');modelRow.append(questionModelLabel,questionModels,agyButton);
    const assistantTools=node('div',undefined,'cockpit-assistant-tools');assistantTools.append(modelRow,agyStatus);
    const exchange=node('div',undefined,'cockpit-assistant-log');exchange.setAttribute('role','log');
    exchange.setAttribute('aria-label','问答记录');
    const compose=node('div',undefined,'cockpit-assistant-compose');
    const evidenceList=node('ul',undefined,'cockpit-assistant-evidence');evidenceList.hidden=true;
    evidenceList.setAttribute('aria-label','引用的群聊消息');
    const question=node('textarea');question.maxLength=1000;question.placeholder='输入你的问题';
    question.setAttribute('aria-label','询问驾驶舱助手');
    const assistantStatus=node('p',undefined,'cockpit-feed-status');assistantStatus.setAttribute('role','status');
    const askButton=button('预览发送',()=>void prepareQuestion());askButton.className='primary';
    const askRecover=button('检查回复',()=>void recoverQuestion());askRecover.hidden=true;
    const clearHistory=button('清空记录',()=>{questionReview=null;clearReview=true;updateQuestion();});
    clearHistory.className='cockpit-assistant-clear';clearHistory.hidden=true;
    const questionActions=node('div',undefined,'cockpit-assistant-actions');questionActions.append(clearHistory,askRecover,askButton);
    const clearBox=node('div',undefined,'cockpit-assistant-clear-review');clearBox.hidden=true;
    const clearConfirm=button('确认清空',()=>void clearAssistantHistory());
    const clearCancel=button('取消清空',()=>{clearReview=false;updateQuestion();});
    clearBox.append(node('p','清空本机保存的助手问答？'),clearConfirm,clearCancel);
    const questionReviewBox=node('div',undefined,'cockpit-assistant-review');questionReviewBox.hidden=true;
    const questionReviewTitle=node('p'),questionPreview=node('p');
    const askConfirm=button('确认发送问题',()=>void sendQuestion());
    const askCancel=button('返回编辑',()=>{questionReview=null;updateQuestion();question.focus?.();});
    questionReviewBox.append(questionReviewTitle,questionPreview,askConfirm,askCancel);
    compose.append(questionReviewBox,clearBox,evidenceList,question,assistantStatus,questionActions);
    assistant.append(assistantTools,exchange,compose);
    const style=node('style',styles);doc.head.append(style);
    const liveSection=node('section',undefined,'cockpit-live-section');liveSection.hidden=true;
    liveSection.setAttribute('aria-label','实时窗口状态');
    const liveBarText=node('span','');
    const liveRefreshBtn=button('重新总结',()=>forceRefreshLiveSummaries());
    const liveBar=node('div',undefined,'cockpit-live-bar');liveBar.append(liveBarText,liveRefreshBtn);
    const liveFilterBar=node('div',undefined,'cockpit-live-filters');
    liveFilterBar.setAttribute('role','tablist');liveFilterBar.setAttribute('aria-label','按电脑分组的实时窗口');
    let liveMachineTabs=new Map();
    // Browser-style tab strip: hidden scrollbar, mouse wheel scrolls tabs sideways.
    liveFilterBar.addEventListener('wheel',event=>{
      if(!event||Math.abs(event.deltaY||0)<=Math.abs(event.deltaX||0))return;
      liveFilterBar.scrollLeft+=event.deltaY;event.preventDefault?.();
    },{passive:false});
    const liveTabRow=node('div',undefined,'cockpit-live-tabrow');
    const liveSettingsBtn=button('⚙',()=>setSettings(settings.hidden));
    liveSettingsBtn.className='cockpit-live-icon-btn';
    liveSettingsBtn.setAttribute('aria-label','群聊设置');
    liveSettingsBtn.setAttribute('aria-controls',settings.id);
    liveSettingsBtn.setAttribute('aria-expanded','false');
    liveSettingsBtn.title='群聊设置';
    const liveCloseBtn=button('×',()=>{setOpen(false);(railToggle||doc.getElementById('app-menu-toggle'))?.focus?.();});
    liveCloseBtn.className='cockpit-live-icon-btn';
    liveCloseBtn.setAttribute('aria-label','收起');
    liveCloseBtn.title='收起终端群聊';
    const liveTabActions=node('div',undefined,'cockpit-live-tab-actions');
    liveTabActions.append(liveSettingsBtn,liveCloseBtn);
    liveTabRow.append(liveFilterBar,liveTabActions);
    const liveList=node('div',undefined,'cockpit-feed-list');liveList.tabIndex=0;
    liveList.setAttribute('role','list');liveList.setAttribute('aria-label','实时工作窗口');
    liveSection.append(liveTabRow,liveBar,liveList);
    settings.append(controls,automaticPanel,inspection,sources,enrolledPanel,refreshButton);
    dock.append(resizer,toolbar,modes,settings,status,liveSection,transcript,assistant);

    let timer, refreshing=false, dirty=false, openVersion=0, enabled=false, snapshot, fingerprint='';
    let currentView='feed', userPickedView=false, liveSummarizerBusy=false, liveFingerprint='', liveSettleTimer=0;
    let liveMachine='', liveMachinePicked=false, livePrioritySid='', liveSummarizingSid='';
    const liveSummaryStorageKey='sma.workspace.cockpit.live-summaries.v1';
    const liveSummaryCache=new Map(), lastSummaryBySid=new Map(), failedLiveKeys=new Set();
    const liveAdviceCache=new Map(), liveAdviceBusySids=new Set(), liveAdviceErrors=new Map();
    const liveSeenHash=new Map(), liveOpenRawDetails=new Set(), liveCardNodes=new Map(), liveDayNodes=new Map();
    try{
      const savedSummaries=JSON.parse(root.localStorage?.getItem(liveSummaryStorageKey)||'{}');
      if(savedSummaries&&typeof savedSummaries==='object'){
        for(const [k,v] of Object.entries(savedSummaries).slice(-128)){
          if(v&&typeof v.summary==='string'){liveSummaryCache.set(k,v);if(typeof v.sid==='string')lastSummaryBySid.set(v.sid,v);}
        }
      }
    }catch{}
    let enrollment=null,enrollmentVersion=0,sourceBusy=false,enrolledFingerprint='';
    let pendingNavigation=null;
    let openWhenAvailable=initiallyOpen;
    let confirmation=null;
    let automaticReview=null,automaticBusy=false,automaticVersion=0;
    let inspectionVersion=0,inspecting=false,inspectionBridge=null,inspectionNavigation=null;
    let renderedRows=new Map(), arrivalCount=0, showLatestOnRender=true;
    let sourceFingerprint='';
    let historyEpoch=null, historyBefore=null, historyLoaded=false, historyBusy=false, prependHistory=false, historyVersion=0;
    let historySync=null, historySyncOffset=0;
    let unreadOnly=false,unreadLoaded=false,unreadBefore=null;
    const unreadEntries=new Map();
    const turns=[];
    const evidence=new Map();
    let evidenceFingerprint='';
    let assistantOpen=false, questionBusy=false, questionReview=null, modelRevision=0;
    let agyCheck=0, agyBusy=false;
    let assistantScope=null, questionPending=null, questionRecovering=false;
    let assistantHistoryScope=null, assistantHistoryVersion=0, assistantHistoryRead=null, clearReview=false, clearBusy=false;
    const earlier=new Map();
    let profiles=new Map(),questionProfiles=new Map();
    const active=new Set();
    const read=new Set();
    const suggestions=new Map();
    const bridge=()=>{
      const api=native();
      return typeof api?.cockpit_feed_snapshot==='function'&&typeof api?.cockpit_feed_read==='function'?api:null;
    };

    function updateMenu(){
      toggle.hidden=!enabled;
      if(railToggle)railToggle.hidden=!enabled;
      if(toggle.hidden&&!dock.hidden)setOpen(false);
    }

    const sourceRows=value=>Array.isArray(value)?value.filter(item=>item&&typeof item==='object'):[];
    function setEnrollment(api,value,version){
      if(version!==enrollmentVersion||bridge()!==api||sourceBusy)return;
      if(value?.enabled===true&&value.source_enrollment===1&&typeof api.cockpit_feed_enroll_source==='function'&&
        typeof api.cockpit_feed_remove_source==='function'){
        enrollment={api,baseline:sourceRows(value.sources),added:sourceRows(value.enrolled_sources)};
      }else enrollment=null;
      renderEnrolled();
    }

    function sourceEnrollment(endpoint,room){
      if(!enrollment||enrollment.api!==bridge())return null;
      const sameRoute=source=>{
        if(source?.room!==room||typeof source.endpoint!=='string')return false;
        try{
          const url=new URL(source.endpoint);
          if(room&&url.pathname==='/')url.pathname='/ws';
          return url.href===endpoint;
        }catch{return false;}
      };
      if(enrollment.baseline.some(sameRoute))return {kind:'baseline',busy:sourceBusy};
      const existing=enrollment.added.find(sameRoute);
      return existing?{kind:'enrolled',source_id:existing.source_id,busy:sourceBusy}:{kind:'available',busy:sourceBusy};
    }

    async function changeEnrolledSource(action,params,current=()=>true){
      const api=bridge();
      if(!api||!enrollment||enrollment.api!==api||sourceBusy||!current())return null;
      sourceBusy=true;enrollmentVersion++;renderEnrolled();
      try{
        const result=await api[action](params);
        if(bridge()!==api)return null;
        if(result?.ok===true)enrollment=null;
        return result;
      }catch{return null;}
      finally{
        sourceBusy=false;enrollmentVersion++;renderEnrolled();
        void (dock.hidden?configure():refresh());
      }
    }

    function enrollSource(params,current){
      if(sourceEnrollment(params.endpoint,params.room)?.kind!=='available')return null;
      return changeEnrolledSource('cockpit_feed_enroll_source',params,current);
    }

    function removeSource(source_id){
      if(!enrollment?.added.some(source=>source?.source_id===source_id))return null;
      return changeEnrolledSource('cockpit_feed_remove_source',{source_id});
    }

    function renderEnrolled(){
      const rows=enrollment?.added||[];
      enrolledPanel.hidden=!rows.length;
      const signature=JSON.stringify([sourceBusy,rows]);
      if(signature===enrolledFingerprint)return;
      enrolledFingerprint=signature;
      enrolledList.replaceChildren(...rows.map(source=>{
        const label=source.machine||source.room||source.source_id;
        const item=node('li');
        const stop=button('停止监听',async()=>{
          if(sourceBusy||!root.confirm?.('停止在群聊中监听「'+label+'」？'))return;
          const result=await removeSource(source.source_id);
          if(result?.ok===true){enrolledStatus.textContent='';status.textContent='已停止群聊监听。';}
          else enrolledStatus.textContent='暂时无法停止监听，请重试。';
        });
        stop.disabled=sourceBusy;stop.setAttribute('aria-label','停止监听 '+label);
        item.append(node('span',label+' · '+(sourceStates[source.status]||'状态未知')),stop);
        return item;
      }));
    }

    async function configure(){
      const api=bridge();
      if(!api||!dock.hidden)return;
      const version=openVersion,sourceVersion=enrollmentVersion;
      try{
        const value=await api.cockpit_feed_snapshot();
        if(version!==openVersion||bridge()!==api)return;
        setEnrollment(api,value,sourceVersion);
        if(typeof value?.enabled==='boolean')enabled=value.enabled;
        updateMenu();
        if(enabled&&openWhenAvailable){
          openWhenAvailable=false;
          setOpen(true);
        }
      }catch{updateMenu();}
    }

    function hashLiveText(value){
      let h1=0x811c9dc5,h2=0x01000193;
      for(let i=0;i<value.length;i++){
        const c=value.charCodeAt(i);
        h1=Math.imul(h1^c,0x01000193)>>>0;
        h2=Math.imul(h2^(c+(i&255)),0x85ebca6b)>>>0;
      }
      return h1.toString(16).padStart(8,'0')+h2.toString(16).padStart(8,'0');
    }

    function normalizeLiveScreen(text){
      return String(text||'')
        .replace(/\b\d+(?:\.\d+)?s\b/g,'')
        .replace(/[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏✻✽✶✢]/g,'')
        .replace(/[ \t]+/g,' ')
        .trim();
    }

    function saveLiveSummaryCache(){
      try{
        const entries=[...liveSummaryCache.entries()].slice(-128);
        root.localStorage?.setItem(liveSummaryStorageKey,JSON.stringify(Object.fromEntries(entries)));
      }catch{}
    }

    function inferLocalLiveStatus(item){
      if(!item.connected)return {label:'连接已断开',tone:'err'};
      if(item.replaying&&!String(item.screenText||'').trim())return {label:'正在同步画面',tone:'info'};
      if(item.streaming)return {label:'正在运行',tone:'warn'};
      const tail=String(item.screenText||'').split('\n').slice(-6).join('\n');
      if(!tail.trim())return {label:'等待输入',tone:'info'};
      if(/\b(?:Allow|Approve|Proceed|Yes\/No|Do you want to)\b|\[y\/n\]|\[Y\/n\]|是否(?:允许|继续|确认)|请确认/i.test(tail))
        return {label:'等待确认',tone:'warn'};
      if(/\b(?:Traceback|Unhandled|FATAL|ERROR|FAILED)\b|(?:执行失败|运行出错)/.test(tail))
        return {label:'出现报错',tone:'err'};
      return {label:'已完成 · 等待指令',tone:'ok'};
    }

    function liveHostLabel(item){
      const machine=typeof item.machine==='string'?item.machine.trim():'';
      const hostName=typeof item.hostName==='string'?item.hostName.trim():'';
      const room=typeof item.room==='string'?item.room.trim():'';
      if(item.isLocal&&hostName&&hostName.toLowerCase()!==machine.toLowerCase())return `${hostName} (本机)`;
      if(machine&&room)return machine.toLowerCase()===room.toLowerCase()?machine:`${machine} (${room})`;
      if(machine)return item.isLocal?`${machine} (本机)`:machine;
      if(hostName)return item.isLocal?`${hostName} (本机)`:hostName;
      if(room)return room;
      return item.isLocal?'本机':'未知电脑';
    }

    function liveSpeakerTitle(item){
      return [liveHostLabel(item),(item.window||'').trim()||'未命名窗口'].filter(Boolean).join(' · ');
    }

    function detectToolBrand(agentText){
      const a=String(agentText||'').toLowerCase();
      if(/claude|anthropic/.test(a))return 'claude';
      if(/codex|openai|chatgpt/.test(a))return 'codex';
      if(/gemini|antigravity|\bagy\b/.test(a))return 'gemini';
      if(/deepseek/.test(a))return 'deepseek';
      if(/grok/.test(a))return 'grok';
      if(/kimi/.test(a))return 'kimi';
      if(/cursor/.test(a))return 'cursor';
      return 'terminal';
    }

    const toolIconPaths={
      // Anthropic / Claude 8-ray sunburst
      claude:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round"><path d="M12 3v18M3 12h18M5.6 5.6l12.8 12.8M18.4 5.6L5.6 18.4"/></svg>',
      // OpenAI / ChatGPT interlocking hex-knot
      codex:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3.5a4.2 4.2 0 0 1 3.7 2.2l2.9 5a4.2 4.2 0 0 1 0 4.2l-2.9 5a4.2 4.2 0 0 1-3.7 2.1 4.2 4.2 0 0 1-3.7-2.1l-2.9-5a4.2 4.2 0 0 1 0-4.2l2.9-5A4.2 4.2 0 0 1 12 3.5Z"/><circle cx="12" cy="12" r="2.7"/></svg>',
      // Gemini / Antigravity 4-point star
      gemini:'<svg viewBox="0 0 24 24" fill="currentColor"><path d="M12 2.5c1.2 5.4 4.1 8.3 9.5 9.5-5.4 1.2-8.3 4.1-9.5 9.5-1.2-5.4-4.1-8.3-9.5-9.5 5.4-1.2 8.3-4.1 9.5-9.5Z"/></svg>',
      // DeepSeek wave/spark
      deepseek:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M3.5 14.5c2.2-4.5 5.2-7 8.5-7 3.8 0 6.5 2.4 8.5 5.5-2.5 3.6-5.5 5.5-9 5.5-3.2 0-5.8-1.4-8-4Z"/><circle cx="14.5" cy="11.5" r="1.2" fill="currentColor" stroke="none"/></svg>',
      // Grok diagonal ring
      grok:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round"><circle cx="12" cy="12" r="7.5"/><path d="M6.5 17.5L18 6"/></svg>',
      // Kimi K-star
      kimi:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M7 5v14M17 5l-7 7 7 7"/></svg>',
      // Cursor cube
      cursor:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linejoin="round"><path d="M12 3l8 4.5v9L12 21l-8-4.5v-9L12 3Z"/><path d="M12 12l8-4.5M12 12v9M12 12L4 7.5"/></svg>',
      // Generic terminal prompt >_
      terminal:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M5 7l5 5-5 5M12.5 17H19"/></svg>',
    };

    function applyToolAvatar(el,agentText){
      const tool=detectToolBrand(agentText);
      el.setAttribute('data-tool',tool);
      el.title=String(agentText||'终端').trim()||'终端';
      if(el.dataset?.renderedTool!==tool){
        if(el.dataset)el.dataset.renderedTool=tool;
        el.innerHTML=toolIconPaths[tool]||toolIconPaths.terminal;
      }
    }

    function fallbackLivePreview(text){
      const lines=String(text||'').split('\n').map(l=>l.trim())
        .filter(l=>l&&!/^[─═━\-_=╭╰┌└❯>$#]{1,4}$/.test(l)&&!/^[─═━\-_=]{6,}$/.test(l));
      return lines.slice(-3).join('\n').slice(0,220);
    }

    function parseLiveAnswer(raw){
      const text=String(raw||'').trim();
      if(!text)return null;
      const mStatus=text.match(/当前状态[：:]\s*([^\r\n]+)/u);
      const mSummary=text.match(/(?:情况总结|最新情况|最新结果)[：:]\s*([\s\S]+)/u);
      const summary=(mSummary?mSummary[1]:text.replace(/^当前状态[：:][^\r\n]+\r?\n*/u,'')).trim();
      const statusLabel=mStatus?mStatus[1].trim().slice(0,20):'';
      return summary?{statusLabel,summary}:null;
    }

    function scheduleLiveSettleCheck(){
      clearTimeout(liveSettleTimer);
      if(dock.hidden||currentView!=='live'||!hasLiveMode)return;
      liveSettleTimer=setTimeout(()=>{
        liveSettleTimer=0;
        if(!dock.hidden&&currentView==='live'){renderLivePanel();void pumpLiveSummaries();}
      },2500);
    }

    function onLiveWorkspaceChanged(){
      if(dock.hidden||currentView!=='live')return;
      renderLivePanel();
      void pumpLiveSummaries();
      scheduleLiveSettleCheck();
    }

    function liveMachineKey(item){
      const machine=typeof item.machine==='string'?item.machine.trim().toLowerCase():'';
      if(machine)return 'm:'+machine;
      const hostName=typeof item.hostName==='string'?item.hostName.trim().toLowerCase():'';
      if(hostName)return 'h:'+hostName;
      return 'id:'+String(item.hostId||item.room||(item.isLocal?'local':'unknown'));
    }

    function liveMachineName(item){
      const machine=typeof item.machine==='string'?item.machine.trim():'';
      const hostName=typeof item.hostName==='string'?item.hostName.trim():'';
      const room=typeof item.room==='string'?item.room.trim():'';
      return machine||hostName||room||(item.isLocal?'本机':'未知电脑');
    }

    function setLiveMachine(next){
      liveMachine=next;liveMachinePicked=true;
      liveFingerprint='';
      renderLivePanel();
    }

    function forceRefreshLiveSummaries(){
      if(!hasLiveMode)return;
      liveSummaryCache.clear();failedLiveKeys.clear();
      liveFingerprint='';
      refreshLiveWindows?.();
      renderLivePanel();
      void pumpLiveSummaries();
    }

    function retryLiveSummary(sid,cKey){
      if(!hasLiveMode||!sid)return;
      if(cKey){liveSummaryCache.delete(cKey);failedLiveKeys.delete(cKey);}
      livePrioritySid=sid;
      liveFingerprint='';
      renderLivePanel();
      void pumpLiveSummaries();
    }

    function classifyLiveItem(item,cKey){
      const exactCached=cKey?liveSummaryCache.get(cKey):null;
      const fallbackCached=lastSummaryBySid.get(item.sid);
      const localState=inferLocalLiveStatus(item);
      const badgeText=item.streaming?'正在运行 · 实时输出中':(exactCached?.statusLabel||fallbackCached?.statusLabel||localState.label);
      const badgeTone=item.streaming?'warn':((exactCached?.statusLabel||fallbackCached?.statusLabel)?(
        /报错|失败|异常|中断|断开/.test(exactCached?.statusLabel||fallbackCached?.statusLabel)?'err':
        /等待确认|等待审批|受阻|处理中|运行|重新连接/.test(exactCached?.statusLabel||fallbackCached?.statusLabel)?'warn':'ok'
      ):localState.tone);
      const needsAttention=!item.connected||badgeTone==='err'||/等待确认|等待审批|受阻|报错|失败|异常|中断|断开|重新连接/.test(badgeText);
      const isRunning=Boolean(item.streaming)||/正在处理|正在运行|处理中|运行中/.test(badgeText);
      if(!liveSeenHash.has(item.sid)||item.active)liveSeenHash.set(item.sid,cKey);
      const isUnread=Boolean(cKey&&!item.active&&liveSeenHash.get(item.sid)!==cKey);
      return {exactCached,fallbackCached,localState,badgeText,badgeTone,needsAttention,isRunning,isUnread};
    }

    // Default group-chat decision order: local Codex CLI first, then Antigravity CLI, then API fallbacks.
    // Respects the user's explicit selection in 群聊设置 → 建议模型.
    const decisionProviderStorageKey='sma.workspace.cockpit.decision-provider.v1';
    const defaultProviderOrder=['codex_cli','agy_cli','qwen_api','glm_api','deepseek_api'];
    let savedDecisionProvider='';
    try{savedDecisionProvider=String(root.localStorage?.getItem(decisionProviderStorageKey)||'');}catch{}
    function preferredProviders(includeQuestion=false,respectSelected=true){
      const has=key=>profiles.has(key)||(includeQuestion&&questionProfiles.has(key));
      const picked=respectSelected&&models.value&&has(models.value)?[models.value]:[];
      const rest=[...profiles.keys(),...(includeQuestion?questionProfiles.keys():[])]
        .filter(k=>includeQuestion||!questionProfiles.get(k)?.question_only);
      return [...new Set([...picked,...defaultProviderOrder.filter(has),...rest])];
    }

    async function pumpLiveSummaries(){
      if(liveSummarizerBusy||dock.hidden||currentView!=='live'||!hasLiveMode)return;
      const api=bridge();
      if(typeof api?.cockpit_feed_ask!=='function')return;
      const providerKey=preferredProviders(true)[0];
      if(!providerKey)return;
      const rows=(liveWindows()||[]).slice().sort((a,b)=>{
        if(livePrioritySid){
          if(a.sid===livePrioritySid&&b.sid!==livePrioritySid)return -1;
          if(b.sid===livePrioritySid&&a.sid!==livePrioritySid)return 1;
        }
        if(Boolean(a.active)!==Boolean(b.active))return a.active?-1:1;
        return (b.timestamp||0)-(a.timestamp||0);
      });
      let candidate=null,candKey='';
      for(const item of rows){
        const norm=normalizeLiveScreen(item.screenText);
        if(!norm)continue;
        const cKey=item.sid+':'+hashLiveText(norm);
        if(liveSummaryCache.has(cKey)||failedLiveKeys.has(cKey))continue;
        if(item.streaming&&lastSummaryBySid.has(item.sid)&&item.sid!==livePrioritySid)continue;
        candidate=item;candKey=cKey;break;
      }
      if(!candidate){
        livePrioritySid='';
        if(rows.some(r=>r.streaming))scheduleLiveSettleCheck();
        return;
      }
      if(candidate.sid===livePrioritySid)livePrioritySid='';
      liveSummarizerBusy=true;
      liveSummarizingSid=candidate.sid;
      liveFingerprint='';renderLivePanel();
      try{
        const speaker=liveSpeakerTitle(candidate);
        const header=
          '请根据下面这个正在工作的终端窗口最新屏幕内容，用简明自然的简体中文汇报它的最新情况（只写入 summary，items 和 limitations 留空，不要提证据编号或免责声明）。严格按两行输出：\n'+
          '当前状态：<4到8个字概括，如：已完成等待指令 / 正在处理任务 / 等待用户确认 / 运行出现报错>\n'+
          '情况总结：<1到2句通俗中文讲清这个窗口正在干什么、最新得出了什么结果或卡在哪里，80字以内>\n'+
          `窗口：${speaker}\n画面内容：\n`;
        const budget=Math.max(120,1160-header.length);
        const prompt=sanitizePromptText(header+sanitizePromptText(candidate.screenText,budget),1180);
        const prev=await api.cockpit_feed_ask({question:prompt,provider:providerKey,approve:false});
        if(prev?.ok!==true||!Number.isSafeInteger(prev.revision))throw Error('preview_failed');
        const nonce='live-'+hashLiveText(candKey+':'+providerKey);
        const ans=await api.cockpit_feed_ask({question:prompt,provider:providerKey,approve:true,revision:prev.revision,nonce});
        const parsed=ans?.ok===true?parseLiveAnswer(ans.answer):null;
        if(!parsed)throw Error('answer_failed');
        const record={sid:candidate.sid,statusLabel:parsed.statusLabel,summary:parsed.summary,
          provider:ans.provider?profileLabel(ans.provider):providerNames[providerKey]||providerKey,updatedAt:Date.now()};
        liveSummaryCache.set(candKey,record);
        lastSummaryBySid.set(candidate.sid,record);
        saveLiveSummaryCache();
      }catch{
        failedLiveKeys.add(candKey);
      }finally{
        liveSummarizerBusy=false;
        liveSummarizingSid='';
        liveFingerprint='';
        if(!dock.hidden&&currentView==='live'){
          renderLivePanel();
          setTimeout(()=>void pumpLiveSummaries(),120);
        }
      }
    }

    function ensureLiveCard(sid){
      let card=liveCardNodes.get(sid);
      if(card)return card;
      const article=node('article');article.setAttribute('role','listitem');
      const avatar=node('span','窗','cockpit-feed-avatar');avatar.setAttribute('aria-hidden','true');
      const speakerStrong=node('strong','');
      const badge=node('span','','cockpit-feed-state-badge');
      const activeTag=node('span','当前','cockpit-live-active-tag');activeTag.hidden=true;
      const name=node('span',undefined,'cockpit-feed-sender-label');name.append(speakerStrong,badge,activeTag);
      const timeNode=node('time','');
      const readMark=node('span','✓','cockpit-feed-read');
      const meta=node('span',undefined,'cockpit-feed-meta');meta.append(timeNode,readMark);
      const authorLine=node('div',undefined,'cockpit-feed-author');authorLine.append(avatar,name,meta);
      const bodyNode=node('span','','cockpit-feed-text');
      const jump=button('',()=>{
        if(card.cKey)liveSeenHash.set(sid,card.cKey);
        const ok=openLiveWindow(sid);
        status.textContent=ok?'':'暂时无法切换到该窗口。';
        if(ok){liveFingerprint='';renderLivePanel();}
      });
      jump.className='cockpit-feed-message';
      jump.append(bodyNode);
      const rawSummary=node('summary','查看终端最近画面');
      const rawText=node('p','','cockpit-feed-text');
      const rawBox=node('details',undefined,'cockpit-feed-raw');
      rawBox.append(rawSummary,rawText);
      rawBox.addEventListener('toggle',()=>{
        if(rawBox.open)liveOpenRawDetails.add(sid);
        else liveOpenRawDetails.delete(sid);
      });
      const retryBtn=button('刷新总结',()=>retryLiveSummary(sid,card.cKey));
      retryBtn.className='cockpit-live-retry';
      const suggestBtn=button('智能建议',()=>void openDesktopAdviceModal(sid));
      suggestBtn.className='cockpit-live-suggest';
      suggestBtn.hidden=true;
      const toolsRow=node('div',undefined,'cockpit-live-card-tools');
      toolsRow.append(rawBox,suggestBtn,retryBtn);
      const adviceHead=node('div',undefined,'cockpit-live-advice-head');
      const adviceTitle=node('strong','下一步目标优化建议');
      const adviceStatus=node('span','');
      const adviceCloseBtn=button('×',()=>{
        liveAdviceCache.delete(sid);
        liveAdviceErrors.delete(sid);
        liveFingerprint='';
        renderLivePanel();
      });
      adviceCloseBtn.className='cockpit-live-advice-close';
      adviceCloseBtn.setAttribute('aria-label','关闭建议');
      adviceCloseBtn.title='关闭建议';
      const adviceHeadRight=node('span',undefined,'cockpit-live-advice-head-right');
      adviceHeadRight.append(adviceStatus,adviceCloseBtn);
      adviceHead.append(adviceTitle,adviceHeadRight);
      const adviceText=node('p','','cockpit-live-advice-text');
      const adviceOpenModalBtn=button('查看讨论弹窗',()=>void openDesktopAdviceModal(sid,{preferCached:true}));
      const adviceRenameBtn=button('应用建议名',()=>{
        const suggested=String(card.suggestedTitle||'').trim();
        if(!suggested)return;
        const ok=typeof renameLiveWindow==='function'&&renameLiveWindow(sid,suggested);
        adviceStatus.textContent=ok?('已应用窗口名：'+suggested):'修改窗口名失败，请检查连接';
      });
      adviceRenameBtn.hidden=true;
      const adviceCopyBtn=button('复制建议',async()=>{
        const text=String(card.adviceContent||'').trim();
        if(!text)return;
        if(card.cKey)liveSeenHash.set(sid,card.cKey);
        const switched=openLiveWindow(sid);
        let copied=false;
        try{
          if(typeof copy==='function')copied=Boolean(await copy(text));
          else if(typeof root.navigator?.clipboard?.writeText==='function'){await root.navigator.clipboard.writeText(text);copied=true;}
        }catch{}
        let expanded=false;
        try{
          const composerApi=root.SuperMonoTerminalComposer;
          if(typeof composerApi?.fillPromptAndExpand==='function'){
            expanded=Boolean(composerApi.fillPromptAndExpand(text));
          }else{
            const inputBox=doc.getElementById('terminal-composer-text');
            const expandBtn=doc.getElementById('terminal-composer-expand');
            if(inputBox){
              inputBox.value=text;
              inputBox.dispatchEvent?.(new Event('input',{bubbles:true}));
              if(expandBtn&&typeof expandBtn.click==='function'){expandBtn.click();expanded=true;}
            }
          }
        }catch{}
        adviceStatus.textContent=expanded
          ?(copied?'已复制提示词并展开确认框':'已填入并展开确认框（剪贴板复制失败）')
          :(copied?(switched?'已复制提示词文本，请粘贴到输入框':'已复制提示词文本（窗口未切换）'):'复制失败，请手动选中复制');
      });
      const adviceActions=node('div',undefined,'cockpit-live-advice-actions');
      adviceActions.append(adviceOpenModalBtn,adviceCopyBtn,adviceRenameBtn);
      const adviceBox=node('div',undefined,'cockpit-live-advice');
      adviceBox.hidden=true;
      adviceBox.append(adviceHead,adviceText,adviceActions);
      article.append(authorLine,jump,toolsRow,adviceBox);
      card={sid,cKey:'',adviceContent:'',suggestedTitle:'',article,avatar,speakerStrong,activeTag,badge,timeNode,readMark,bodyNode,jump,rawBox,rawText,retryBtn,suggestBtn,toolsRow,adviceBox,adviceStatus,adviceText,adviceOpenModalBtn,adviceCopyBtn,adviceRenameBtn,adviceActions};
      liveCardNodes.set(sid,card);
      return card;
    }

    function sanitizePromptText(raw,budget){
      let text=String(raw||'').replace(/[\x00-\x08\x0b-\x1f\x7f\r]/g,'\n').trim();
      if(budget>0&&text.length>budget)text=text.slice(-budget);
      // Remove any lone UTF-16 surrogates (e.g. from slicing mid-emoji) rejected by coordinator_contract.
      text=text.replace(/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/g,'').trim();
      return text;
    }

    function adviceErrorText(code){
      const map={
        provider_unavailable:'当前模型通道未就绪，请检查本机模型配置。',
        provider_closed:'模型服务已关闭，请重新打开桌面端后再试。',
        invalid_input:'窗口画面包含异常字符或超长内容，已拦截；请刷新后再试。',
        invalid_response:'模型返回格式异常，请稍后重试。',
        timeout:'模型响应超时，请稍后重试。',
        queue_full:'模型请求队列较忙，请稍等几秒再试。',
        analysis_limit:'历史分析记录已达上限，请稍后重试。',
        preview_stale:'请求已过期，请重新点击智能建议。',
        permission_denied:'当前窗口权限已变更，请重新切换窗口后再试。',
      };
      return map[code]||(code?'生成智能建议失败（'+code+'），请稍后重试。':'生成智能建议失败，请稍后重试。');
    }

    function resolveRelayAdviceEndpoint(item){
      const ws=root.smaWorkspace;
      let relayOrigin='', token='', room=String(item?.room||'').trim();
      const baseOrigin=/^https?:\/\//i.test(String(root.location?.origin||''))?root.location.origin:'https://127.0.0.1';
      const readStore=(getter,k)=>{try{return getter()?.getItem?.(k)||'';}catch{return '';}};
      if(ws?.connections){
        const preferredHost=ws.connections.get?.(item?.hostId);
        const ordered=preferredHost?[preferredHost,...ws.connections.values()]:[...ws.connections.values()];
        for(const host of ordered){
          if(!host?.config?.relay||!host?.config?.token)continue;
          try{
            const u=new URL(host.config.relay,baseOrigin);
            if(!['localhost','127.0.0.1','[::1]','::1'].includes(u.hostname)){
              relayOrigin=(u.protocol==='ws:'?'http:':'https:')+'//'+u.host;
              token=host.config.token;
              if(!room)room=String(host.config.code||host.identity?.room||'').trim();
              break;
            }
          }catch{}
        }
      }
      if(!relayOrigin){
        const def=doc.getElementById('default-relay')?.value||'';
        if(def){
          try{
            const u=new URL(def,baseOrigin);
            relayOrigin=(u.protocol==='ws:'?'http:':'https:')+'//'+u.host;
          }catch{}
        }
      }
      if(!token){
        token=readStore(()=>root.sessionStorage,'sma.workspace.token')||readStore(()=>root.localStorage,'sma.workspace.token');
      }
      if(!token){
        try{
          const profiles=JSON.parse(readStore(()=>root.localStorage,'sma.workspace.relay-profiles')||'[]');
          for(const p of profiles){
            const t=readStore(()=>root.sessionStorage,'sma.workspace.profile-token.'+p.id)||readStore(()=>root.localStorage,'sma.workspace.profile-token.'+p.id);
            if(t){token=t;break;}
          }
        }catch{}
      }
      if(!relayOrigin||!token)return null;
      return {url:relayOrigin+'/advice/api/v1/suggest',token,room:room||'desktop-local'};
    }

    const DESKTOP_ADVICE_PROVIDER_KEY='sma.desktop.advice.provider.v1';
    let adviceModal=null, adviceModalSid='', adviceModalTimer=null, adviceModalStartedAt=0;

    function stopAdviceModalProgress(){
      clearInterval(adviceModalTimer);adviceModalTimer=null;
    }
    function ensureDesktopAdviceModal(){
      if(adviceModal)return adviceModal;
      if(!doc?.body?.append)return null;
      const backdrop=node('div',undefined,'cockpit-advice-backdrop');
      backdrop.id='cockpit-advice-modal';
      backdrop.hidden=true;
      const dialog=node('div',undefined,'cockpit-advice-dialog');
      dialog.setAttribute('role','dialog');
      dialog.setAttribute('aria-modal','true');
      dialog.setAttribute('aria-label','三智能体讨论与目标优化建议');

      const head=node('div',undefined,'cockpit-advice-head');
      const headTitle=node('div',undefined,'cockpit-advice-head-title');
      const h3=node('h3','三智能体讨论与目标优化建议');
      const targetSub=node('p','');
      headTitle.append(h3,targetSub);

      const headTools=node('div',undefined,'cockpit-advice-head-tools');
      const provSelect=doc.createElement('select');
      provSelect.setAttribute('aria-label','选择协调模型');
      for(const [val,lbl] of [['auto','自动（DeepSeek 优先）'],['deepseek','DeepSeek'],['qwen','千问'],['gpt','GPT'],['glm','GLM']]){
        const opt=doc.createElement('option');opt.value=val;opt.textContent=lbl;provSelect.append(opt);
      }
      try{
        const saved=root.localStorage?.getItem(DESKTOP_ADVICE_PROVIDER_KEY);
        if(saved&&[...provSelect.options].some(o=>o.value===saved))provSelect.value=saved;
      }catch{}
      const refreshBtn=button('重新生成',()=>{
        if(adviceModalSid)void requestLiveSmartAdvice(adviceModalSid,{provider:provSelect.value,force:true,openModal:true});
      });
      const closeBtn=button('×',()=>closeDesktopAdviceModal());
      closeBtn.className='cockpit-advice-close';
      closeBtn.setAttribute('aria-label','关闭弹窗');
      headTools.append(provSelect,refreshBtn,closeBtn);
      head.append(headTitle,headTools);

      const statusWrap=node('div',undefined,'cockpit-advice-status-wrap');
      const statusBox=node('div',undefined,'cockpit-advice-status-box');
      statusBox.setAttribute('role','status');
      statusBox.setAttribute('aria-live','polite');
      statusBox.dataset.state='idle';
      const statusLog=node('div',undefined,'cockpit-advice-status-log');
      statusBox.append(statusLog);
      statusWrap.append(statusBox);

      const body=node('div',undefined,'cockpit-advice-body');

      const titleCard=node('div',undefined,'cockpit-advice-card');
      const titleLbl=node('label','建议窗口名称');
      const titleRow=node('div',undefined,'cockpit-advice-title-row');
      const titleInput=doc.createElement('input');
      titleInput.type='text';titleInput.maxLength=40;titleInput.placeholder='由 3 智能体根据对话自动生成窗口名';
      const applyTitleBtn=button('应用改名',()=>{
        const newTitle=String(titleInput.value||'').trim();
        if(!newTitle||Array.from(newTitle).length>40||/[\x00-\x1f\x7f]/.test(newTitle)){
          appendDesktopAdviceLine('请输入 1–40 个字符的有效窗口名称。','is-err','err');return;
        }
        const ok=typeof renameLiveWindow==='function'&&renameLiveWindow(adviceModalSid,newTitle);
        if(ok){
          appendDesktopAdviceLine('✓ 已提交窗口改名：'+newTitle,'is-ok','ok');
          const cached=liveAdviceCache.get(adviceModalSid);
          if(cached)cached.suggestedTitle=newTitle;
        }else{
          appendDesktopAdviceLine('修改窗口名称失败，请检查窗口连接。','is-err','err');
        }
      });
      titleRow.append(titleInput,applyTitleBtn);
      titleCard.append(titleLbl,titleRow);

      const grid=node('div',undefined,'cockpit-advice-grid');
      grid.hidden=true;
      const mkKv=(label,cls='')=>{
        const box=node('div',undefined,'cockpit-advice-kv'+(cls?' '+cls:''));
        const st=node('strong',label);
        const p=node('p','');
        box.append(st,p);
        return {box,p};
      };
      const kvGoal=mkKv('当前目标');
      const kvProgress=mkKv('当前进展');
      const kvDirection=mkKv('优化方向','is-wide');
      const kvDiscussion=mkKv('三智能体讨论收敛','is-wide is-discussion');
      grid.append(kvGoal.box,kvProgress.box,kvDirection.box,kvDiscussion.box);

      const researchBox=doc.createElement('details');
      researchBox.className='cockpit-advice-card cockpit-advice-research';
      researchBox.hidden=true;
      const researchSummary=node('summary','新 Idea 与论文参考');
      const ideasList=doc.createElement('ul');ideasList.className='cockpit-advice-list';
      const papersList=doc.createElement('ul');papersList.className='cockpit-advice-list';
      researchBox.append(researchSummary,ideasList,papersList);

      const promptBox=node('div',undefined,'cockpit-advice-prompt-box');
      const promptLbl=node('label','下一步可执行指令（可自由编辑确认后填入或直接发送）');
      const promptArea=doc.createElement('textarea');
      promptArea.rows=6;promptArea.placeholder='三智能体协作完成后将在此填入最优可执行指令…';
      promptBox.append(promptLbl,promptArea);

      body.append(titleCard,grid,researchBox,promptBox);

      const foot=node('div',undefined,'cockpit-advice-foot');
      const copyBtn=button('复制指令',async()=>{
        const clean=sanitizePromptText(promptArea.value,16000);
        if(!clean){appendDesktopAdviceLine('建议指令为空，无法复制。','is-err','err');return;}
        let ok=false;
        try{
          if(typeof copy==='function')ok=Boolean(await copy(clean));
          else if(typeof root.navigator?.clipboard?.writeText==='function'){await root.navigator.clipboard.writeText(clean);ok=true;}
        }catch{}
        appendDesktopAdviceLine(ok?'✓ 已复制编辑后的指令到剪贴板。':'复制失败，请手动全选复制。',ok?'is-ok':'is-err',ok?'ok':'err');
      });
      const fillBtn=button('填入对应窗口输入框',()=>applyDesktopModalAdvice(false));
      const sendBtn=button('填入并直接发送',()=>applyDesktopModalAdvice(true));
      sendBtn.className='cockpit-advice-send';
      foot.append(copyBtn,fillBtn,sendBtn);

      dialog.append(head,statusWrap,body,foot);
      backdrop.append(dialog);
      doc.body.append(backdrop);

      backdrop.addEventListener('click',ev=>{if(ev.target===backdrop)closeDesktopAdviceModal();});
      doc.addEventListener('keydown',ev=>{if(ev.key==='Escape'&&!backdrop.hidden)closeDesktopAdviceModal();});
      provSelect.addEventListener('change',()=>{
        try{root.localStorage?.setItem(DESKTOP_ADVICE_PROVIDER_KEY,provSelect.value);}catch{}
        if(adviceModalSid&&!backdrop.hidden)void requestLiveSmartAdvice(adviceModalSid,{provider:provSelect.value,force:true,openModal:true});
      });

      adviceModal={backdrop,dialog,targetSub,provSelect,refreshBtn,closeBtn,statusBox,statusLog,
        titleInput,applyTitleBtn,grid,kvGoal,kvProgress,kvDirection,kvDiscussion,
        researchBox,researchSummary,ideasList,papersList,promptArea,copyBtn,fillBtn,sendBtn};
      return adviceModal;
    }

    function closeDesktopAdviceModal(){
      stopAdviceModalProgress();
      if(adviceModal)adviceModal.backdrop.hidden=true;
      adviceModalSid='';
    }

    function setDesktopAdviceLines(lines,state='idle'){
      const m=adviceModal;if(!m)return;
      m.statusBox.dataset.state=state;
      m.statusLog.replaceChildren();
      for(const item of lines){
        const text=typeof item==='string'?item:item.text;
        const cls=typeof item==='string'?'':(item.cls||'');
        const row=node('div',undefined,'cockpit-advice-status-line'+(cls?' '+cls:''));
        const dot=doc.createElement('i');dot.className='cockpit-advice-dot';dot.setAttribute('aria-hidden','true');
        const span=node('span',text);
        row.append(dot,span);m.statusLog.append(row);
      }
      m.statusBox.scrollTop=m.statusBox.scrollHeight;
    }

    function appendDesktopAdviceLine(text,cls='',state=null){
      const m=adviceModal;if(!m)return;
      if(state)m.statusBox.dataset.state=state;
      const row=node('div',undefined,'cockpit-advice-status-line'+(cls?' '+cls:''));
      const dot=doc.createElement('i');dot.className='cockpit-advice-dot';dot.setAttribute('aria-hidden','true');
      const span=node('span',text);
      row.append(dot,span);m.statusLog.append(row);
      m.statusBox.scrollTop=m.statusBox.scrollHeight;
    }

    function startDesktopAdviceProgress(windowLabel,providerLabel){
      stopAdviceModalProgress();
      adviceModalStartedAt=Date.now();
      const stages=[
        {at:0,text:'[准备] 正在采集「'+windowLabel+'」最近对话记录与终端输出…'},
        {at:2,text:'[中继] 已发往中继协调器（'+providerLabel+'），启动 3 智能体协作…'},
        {at:4,text:'[1号·对话梳理] 正在提炼核心目标、已完成进展与卡点…'},
        {at:7,text:'[2号·Idea与论文] 正在提取检索词并实时查询 arXiv 论文…'},
        {at:12,text:'[2号·Idea与论文] 正在筛选高相关论文并构思可落地新 Idea…'},
        {at:18,text:'[3号·讨论决策] 正在组织三方讨论，权衡并收敛最优方案…'},
        {at:25,text:'[3号·讨论决策] 正在生成最优窗口名与可执行下一步指令…'},
        {at:34,text:'[协作中] 正在完成最终结构化校验（异常时自动切换备用模型）…'},
      ];
      let idx=1;
      setDesktopAdviceLines([{text:stages[0].text,cls:'is-active'}],'loading');
      adviceModalTimer=setInterval(()=>{
        if(!adviceModal||adviceModal.backdrop.hidden){stopAdviceModalProgress();return;}
        const sec=Math.max(1,Math.floor((Date.now()-adviceModalStartedAt)/1000));
        while(idx<stages.length&&sec>=stages[idx].at){
          const prev=adviceModal.statusLog.lastElementChild;
          if(prev)prev.classList.remove('is-active');
          appendDesktopAdviceLine(stages[idx].text,'is-active','loading');
          idx++;
        }
        const last=adviceModal.statusLog.lastElementChild?.querySelector('span');
        if(last){
          const base=stages[Math.max(0,idx-1)].text;
          const dots='.'.repeat((sec%3)+1);
          last.textContent=base+'（已耗时 '+sec+'s'+dots+'）';
          adviceModal.statusBox.scrollTop=adviceModal.statusBox.scrollHeight;
        }
      },1000);
    }

    function renderDesktopAdviceModal(sid){
      const m=ensureDesktopAdviceModal();if(!m)return;
      const item=(liveWindows()||[]).find(r=>r.sid===sid);
      const speaker=item?liveSpeakerTitle(item):sid;
      m.targetSub.textContent=item?`${speaker} · ${item.agent||'终端'}${item.room?' · 房间 '+item.room:''}`:sid;
      const busy=liveAdviceBusySids.has(sid);
      const entry=liveAdviceCache.get(sid);
      const err=liveAdviceErrors.get(sid);
      m.refreshBtn.disabled=busy;
      m.applyTitleBtn.disabled=busy;
      m.copyBtn.disabled=busy;
      m.fillBtn.disabled=busy;
      m.sendBtn.disabled=busy;
      if(busy){
        const pLbl=m.provSelect.options[m.provSelect.selectedIndex]?.textContent||'自动';
        if(!adviceModalTimer)startDesktopAdviceProgress(item?.window||speaker,pLbl);
        return;
      }
      stopAdviceModalProgress();
      if(err){
        setDesktopAdviceLines([{text:'生成失败：'+err,cls:'is-err'}],'err');
        return;
      }
      if(!entry){
        setDesktopAdviceLines([{text:'点击“重新生成”启动 3 智能体协作讨论并生成建议。'}],'idle');
        m.grid.hidden=true;m.researchBox.hidden=true;
        return;
      }
      const raw=entry.raw||{};
      const elapsedSec=adviceModalStartedAt?((Date.now()-adviceModalStartedAt)/1000).toFixed(1):'';
      const turnsInfo=typeof raw.turns_used==='number'&&raw.turns_used>0?('基于最近 '+raw.turns_used+' 条对话'):'基于最新终端输出';
      const doneLines=[];
      if(Array.isArray(raw.agents)&&raw.agents.length>=3){
        const [a1,a2,a3]=raw.agents;
        doneLines.push({text:'✓ [1号·对话梳理] '+(a1.model||a1.provider||'完成')+' 已梳理核心目标与进展',cls:'is-ok'});
        doneLines.push({text:'✓ [2号·Idea与论文] 实时检索 '+Number(a2.papers_fetched||0)+' 篇 arXiv，提出 '+Number(a2.ideas_count||0)+' 条 Idea',cls:'is-ok'});
        doneLines.push({text:'✓ [3号·讨论决策] '+(a3.model||entry.provider)+' 已收敛最优方案（'+turnsInfo+(raw.cached?' · 缓存':(elapsedSec?' · '+elapsedSec+'s':''))+'）',cls:'is-ok'});
      }else{
        doneLines.push({text:'✓ '+(entry.provider||'中继协调器')+' 已完成 · '+turnsInfo,cls:'is-ok'});
      }
      setDesktopAdviceLines(doneLines,'ok');

      m.titleInput.value=entry.suggestedTitle||raw.suggested_title||'';
      m.kvGoal.p.textContent=raw.goal||'';m.kvGoal.box.hidden=!raw.goal;
      m.kvProgress.p.textContent=raw.progress||'';m.kvProgress.box.hidden=!raw.progress;
      m.kvDirection.p.textContent=raw.direction||'';m.kvDirection.box.hidden=!raw.direction;
      m.kvDiscussion.p.textContent=raw.discussion||'';m.kvDiscussion.box.hidden=!raw.discussion;
      m.grid.hidden=!(raw.goal||raw.progress||raw.direction||raw.discussion);

      const ideas=Array.isArray(raw.ideas)?raw.ideas:[];
      const papers=Array.isArray(raw.papers)?raw.papers:[];
      m.ideasList.replaceChildren();m.papersList.replaceChildren();
      for(const idea of ideas){
        const li=doc.createElement('li');
        const st=node('strong',(idea.title||'新思路')+'：');
        li.append(st,doc.createTextNode(idea.detail||''));
        if(idea.reference)li.append(doc.createTextNode('（参考：'+idea.reference+'）'));
        m.ideasList.append(li);
      }
      for(const paper of papers){
        const li=doc.createElement('li');
        const prefix=paper.year?('['+paper.year+'] '):'';
        if(paper.url&&/^https?:\/\/arxiv\.org\//i.test(paper.url)){
          const a=doc.createElement('a');a.href=paper.url;a.target='_blank';a.rel='noopener noreferrer';
          a.textContent=prefix+(paper.title||paper.url);
          li.append(a);
        }else{
          li.append(node('strong',prefix+(paper.title||'论文参考')));
        }
        if(paper.relevance)li.append(doc.createTextNode(' — '+paper.relevance));
        m.papersList.append(li);
      }
      const researchCount=ideas.length+papers.length;
      m.researchSummary.textContent='新 Idea（'+ideas.length+'）与论文参考（'+papers.length+'）';
      m.researchBox.hidden=researchCount===0;
      m.researchBox.open=researchCount>0;
      m.promptArea.value=entry.text||'';
    }

    function applyDesktopModalAdvice(autoSend){
      const m=adviceModal;if(!m||!adviceModalSid)return;
      const clean=sanitizePromptText(m.promptArea.value,16000);
      if(!clean){appendDesktopAdviceLine('下一步指令为空，请先编辑或重新生成。','is-err','err');return;}
      const targetSid=adviceModalSid;
      const switched=openLiveWindow(targetSid);
      closeDesktopAdviceModal();
      const composerApi=root.SuperMonoTerminalComposer;
      let filled=false;
      try{
        if(typeof composerApi?.fillPromptAndExpand==='function'){
          filled=Boolean(composerApi.fillPromptAndExpand(clean));
        }else{
          const inputBox=doc.getElementById('terminal-composer-text');
          const expandBtn=doc.getElementById('terminal-composer-expand');
          if(inputBox){
            inputBox.value=clean;
            inputBox.dispatchEvent?.(new Event('input',{bubbles:true}));
            if(expandBtn&&typeof expandBtn.click==='function')expandBtn.click();
            filled=true;
          }
        }
      }catch{}
      if(autoSend&&filled&&typeof composerApi?.submit==='function'){
        setTimeout(()=>{try{composerApi.submit();}catch{}},80);
      }
      status.textContent=filled
        ?(autoSend?'已切换到对应窗口并提交指令。':'已切换到对应窗口并将建议填入输入框。')
        :(switched?'已切换窗口，但未能自动填入输入框，请手动粘贴。':'未能切换到目标窗口。');
    }

    async function openDesktopAdviceModal(sid,{preferCached=false,force=false}={}){
      const m=ensureDesktopAdviceModal();
      if(!m){await requestLiveSmartAdvice(sid,{force});return;}
      adviceModalSid=sid;
      m.backdrop.hidden=false;
      const item=(liveWindows()||[]).find(r=>r.sid===sid);
      const norm=item?normalizeLiveScreen(item.screenText):'';
      const cKey=norm?sid+':'+hashLiveText(norm):'';
      const cached=liveAdviceCache.get(sid);
      if(!force&&cached&&cached.text&&(preferCached||cached.cKey===cKey)){
        adviceModalStartedAt=0;
        renderDesktopAdviceModal(sid);
        return;
      }
      m.titleInput.value=cached?.suggestedTitle||'';
      m.promptArea.value='';
      m.grid.hidden=true;m.researchBox.hidden=true;
      await requestLiveSmartAdvice(sid,{provider:m.provSelect.value,force:true,openModal:true});
    }

    async function requestLiveSmartAdvice(sid,{provider='',force=false,openModal=false}={}){
      if(!hasLiveMode||!sid)return;
      const item=(liveWindows()||[]).find(r=>r.sid===sid);
      if(!item)return;
      const norm=normalizeLiveScreen(item.screenText);
      const cKey=norm?item.sid+':'+hashLiveText(norm):'';
      if(cKey)liveSeenHash.set(sid,cKey);
      const ok=openLiveWindow(sid);
      status.textContent=ok?'':'暂时无法切换到该窗口。';
      if(!norm||liveAdviceBusySids.has(sid)){
        liveFingerprint='';renderLivePanel();
        if(openModal&&adviceModalSid===sid)renderDesktopAdviceModal(sid);
        return;
      }
      liveAdviceBusySids.add(sid);
      liveAdviceErrors.delete(sid);
      liveFingerprint='';renderLivePanel();
      if(openModal&&adviceModalSid===sid)renderDesktopAdviceModal(sid);
      const chosenProvider=provider||adviceModal?.provSelect?.value||'auto';
      try{
        let saved=false;
        const relayCfg=resolveRelayAdviceEndpoint(item);
        if(relayCfg&&typeof root.fetch==='function'){
          try{
            const turns=typeof collectLiveDialogue==='function'?await collectLiveDialogue(sid,10):[];
            const resp=await root.fetch(relayCfg.url,{
              method:'POST',
              headers:{'Authorization':'Bearer '+relayCfg.token,'Content-Type':'application/json','Accept':'application/json'},
              body:JSON.stringify({
                room:relayCfg.room,
                window_id:item.windowId||item.sessionId||sid,
                session_id:item.sessionId||'',
                window_title:item.window||'',
                agent:item.agent||'',
                provider:chosenProvider,
                mode:'multi_agent',
                max_turns:10,
                turns,
                last_output:sanitizePromptText(item.screenText,3600),
                force:!!force,
              }),
            });
            const data=await resp.json().catch(()=>({}));
            if(resp.ok&&data?.ok&&data.next_prompt){
              const parts=[];
              if(data.suggested_title)parts.push('建议窗口名：'+data.suggested_title);
              if(data.goal)parts.push('当前目标：'+data.goal);
              if(data.progress)parts.push('当前进展：'+data.progress);
              if(data.direction)parts.push('优化方向：'+data.direction);
              if(Array.isArray(data.ideas)&&data.ideas.length){
                parts.push('新 Idea：\n'+data.ideas.map((i,idx)=>`${idx+1}. ${i.title||''}：${i.detail||''}${i.reference?'（'+i.reference+'）':''}`).join('\n'));
              }
              if(Array.isArray(data.papers)&&data.papers.length){
                parts.push('论文参考：\n'+data.papers.map((p,idx)=>`${idx+1}. ${p.year?'['+p.year+'] ':''}${p.title||''}${p.url?' '+p.url:''}${p.relevance?' — '+p.relevance:''}`).join('\n'));
              }
              if(data.discussion)parts.push('三智能体讨论结论：'+data.discussion);
              parts.push('下一步指令：\n'+data.next_prompt);
              const label='中继3智能体 · '+(data.provider_label||data.provider||'DeepSeek')+(data.model?' / '+data.model:'');
              liveAdviceCache.set(sid,{
                cKey,
                text:data.next_prompt,
                displayText:parts.join('\n'),
                suggestedTitle:data.suggested_title||'',
                provider:label,
                raw:data,
                updatedAt:Date.now(),
              });
              saved=true;
            }
          }catch{}
        }
        if(!saved){
          const api=bridge();
          if(typeof api?.cockpit_feed_ask!=='function'){
            throw Error('provider_unavailable');
          }
          const candidates=preferredProviders(true);
          if(!candidates.length)candidates.push('deepseek_api');
          const speaker=liveSpeakerTitle(item);
          const header=
            '你是窗口目标优化协调器。请仅根据下面窗口的人机对话内容与最新结果（忽略内部推理过程，严禁使用 metaRSI 套话），提炼当前目标与进展偏差，直接输出一段面向目标逐步优化、可直接发给该窗口执行的简体中文下一步指令（只写入 summary，items 和 limitations 留空，不用 markdown 代码块，180字以内）：\n'+
            `窗口：${speaker}\n最新内容：\n`;
          const budget=Math.max(120,1160-header.length);
          const prompt=sanitizePromptText(header+sanitizePromptText(item.screenText,budget),1180);
          let lastErr='';
          for(const providerKey of candidates.slice(0,2)){
            const prev=await api.cockpit_feed_ask({question:prompt,provider:providerKey,approve:false});
            if(prev?.ok!==true||!Number.isSafeInteger(prev.revision)){lastErr=String(prev?.error||'preview_failed');continue;}
            const nonce='advice-'+hashLiveText(cKey+':'+providerKey+':'+Date.now());
            const ans=await api.cockpit_feed_ask({question:prompt,provider:providerKey,approve:true,revision:prev.revision,nonce});
            const text=ans?.ok===true&&typeof ans.answer==='string'?ans.answer.trim():'';
            if(!text){lastErr=String(ans?.error||'answer_failed');continue;}
            liveAdviceCache.set(sid,{cKey,text,displayText:text,suggestedTitle:'',raw:{next_prompt:text},provider:ans.provider?profileLabel(ans.provider):providerNames[providerKey]||providerKey,updatedAt:Date.now()});
            saved=true;break;
          }
          if(!saved)throw Error(lastErr||'answer_failed');
        }
      }catch(err){
        liveAdviceErrors.set(sid,adviceErrorText(String(err?.message||'')));
      }finally{
        liveAdviceBusySids.delete(sid);
        liveFingerprint='';
        if(!dock.hidden&&currentView==='live')renderLivePanel();
        if(adviceModal&&!adviceModal.backdrop.hidden&&adviceModalSid===sid)renderDesktopAdviceModal(sid);
      }
    }

    function renderLivePanel(){
      if(!hasLiveMode||currentView!=='live')return;
      const rows=(liveWindows()||[]).slice();
      const enriched=rows.map(item=>{
        const norm=normalizeLiveScreen(item.screenText);
        const cKey=norm?item.sid+':'+hashLiveText(norm):'';
        return {item,norm,cKey,meta:classifyLiveItem(item,cKey)};
      });
      const activeSids=new Set(rows.map(r=>r.sid));
      for(const sid of [...liveCardNodes.keys()])if(!activeSids.has(sid)){liveCardNodes.delete(sid);liveOpenRawDetails.delete(sid);}
      const totalWithText=enriched.filter(e=>e.norm).length;
      const doneCount=enriched.filter(e=>e.norm&&(liveSummaryCache.has(e.cKey)||failedLiveKeys.has(e.cKey))).length;
      const machines=new Map();
      for(const e of enriched){
        const k=liveMachineKey(e.item);
        let group=machines.get(k);
        if(!group){group={key:k,name:liveMachineName(e.item),isLocal:false,hasActive:false,items:[],attention:0,unread:0};machines.set(k,group);}
        group.items.push(e);
        if(e.item.isLocal)group.isLocal=true;
        if(e.item.active)group.hasActive=true;
        if(e.meta.needsAttention)group.attention++;
        if(e.meta.isUnread)group.unread++;
      }
      const machineList=[...machines.values()].sort((a,b)=>(b.isLocal-a.isLocal)||a.name.localeCompare(b.name,'zh-CN'));
      if(!machines.has(liveMachine))liveMachinePicked=false;
      if(!liveMachinePicked){
        const preferred=machineList.find(g=>g.hasActive)||machineList.find(g=>g.isLocal)||machineList[0];
        liveMachine=preferred?preferred.key:'';
      }
      const filtered=machines.get(liveMachine)?.items||[];
      const sig=JSON.stringify([liveSummarizerBusy,liveSummarizingSid,liveMachine,doneCount,totalWithText,
        machineList.map(g=>[g.key,g.name,g.isLocal,g.items.length,g.attention,g.unread,g.hasActive]),liveAdviceBusySids.size,
        filtered.map(({item:r,cKey,meta:m})=>[r.sid,r.window,r.agent,r.hostName||'',r.connected,Boolean(r.active),
          Boolean(r.replaying),r.streaming,Boolean(r.streaming||m.isRunning),Math.floor((r.timestamp||0)/1000),cKey,
          m.badgeText,m.badgeTone,m.isUnread,
          m.exactCached?.summary||'',m.fallbackCached?.summary||'',failedLiveKeys.has(cKey),
          liveAdviceBusySids.has(r.sid),liveAdviceCache.get(r.sid)?.text||'',liveAdviceErrors.get(r.sid)||''])]);
      if(sig===liveFingerprint)return;
      const prevScrollTop=liveList.scrollTop;
      liveFingerprint=sig;
      const statusText=liveSummarizerBusy&&totalWithText?`正在总结 (${Math.min(doneCount+1,totalWithText)}/${totalWithText})…`:
        liveSummarizerBusy?'正在生成中文总结…':
        liveAdviceBusySids.size?'正在生成智能建议…':'';
      liveBarText.textContent=statusText;
      liveRefreshBtn.disabled=liveSummarizerBusy||!rows.length;
      const nextTabs=new Map();
      for(const g of machineList){
        const tab=liveMachineTabs.get(g.key)||button('',()=>setLiveMachine(g.key));
        tab.setAttribute('role','tab');
        const label=g.isLocal&&g.name!=='本机'?`${g.name} (本机)`:g.name;
        tab.textContent=`${label} (${g.items.length})${g.unread?' •':''}`;
        const notes=[`${g.items.length} 个对话`];
        if(g.attention)notes.push(`${g.attention} 个需关注`);
        if(g.unread)notes.push(`${g.unread} 个未读`);
        tab.title=`${label}：${notes.join('，')}`;
        tab.setAttribute('aria-selected',String(g.key===liveMachine));
        tab.setAttribute('aria-pressed',String(g.key===liveMachine));
        tab.toggleAttribute('data-alert',g.attention>0);
        nextTabs.set(g.key,tab);
      }
      liveMachineTabs=nextTabs;
      liveFilterBar.replaceChildren(...nextTabs.values());
      liveFilterBar.hidden=!rows.length;
      if(railDot){
        const totalAttention=machineList.reduce((n,g)=>n+g.attention,0);
        const totalUnread=machineList.reduce((n,g)=>n+g.unread,0);
        railDot.hidden=!(totalAttention||totalUnread);
        railDot.toggleAttribute?.('data-alert',totalAttention>0);
      }
      const shownTab=nextTabs.get(liveMachine);
      if(shownTab&&Number.isFinite(shownTab.offsetLeft)&&liveFilterBar.clientWidth>0){
        const left=shownTab.offsetLeft,right=left+shownTab.offsetWidth;
        if(left<liveFilterBar.scrollLeft)liveFilterBar.scrollLeft=Math.max(0,left-8);
        else if(right>liveFilterBar.scrollLeft+liveFilterBar.clientWidth)liveFilterBar.scrollLeft=right-liveFilterBar.clientWidth+8;
      }
      if(!rows.length){
        liveList.replaceChildren(node('p','当前左栏暂无活动窗口。','cockpit-feed-empty'));
        return;
      }
      if(!filtered.length){
        liveList.replaceChildren(node('p','这台电脑当前没有对话。','cockpit-feed-empty'));
        return;
      }
      const nodes=[];
      for(const {item,norm,cKey,meta:m} of filtered){
        const date=dateOf(item.timestamp);
        const card=ensureLiveCard(item.sid);
        card.cKey=cKey;
        card.article.toggleAttribute('data-live-active',Boolean(item.active));
        card.article.toggleAttribute('data-live-streaming',Boolean(item.streaming||m.isRunning));
        card.article.setAttribute('data-live-tone',m.badgeTone||'info');
        const speaker=liveSpeakerTitle(item);
        const hostText=liveHostLabel(item);
        let hue=0;
        for(const ch of item.sid)hue=(hue*31+ch.codePointAt(0))%360;
        applyToolAvatar(card.avatar,item.agent);
        card.avatar.setAttribute('style','--chat-sender-hue:'+hue);
        card.speakerStrong.textContent=speaker;
        card.activeTag.hidden=!item.active;
        card.badge.textContent=m.badgeText;
        card.badge.setAttribute('data-tone',m.badgeTone);
        if(date){
          card.timeNode.hidden=false;
          card.timeNode.textContent=date.toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
          card.timeNode.dateTime=date.toISOString();card.timeNode.title=date.toLocaleString();
        }else{
          card.timeNode.hidden=true;
        }
        card.readMark.hidden=!norm;
        card.readMark.toggleAttribute('data-read',!m.isUnread);
        card.readMark.title=m.isUnread?'有新进展，点击查看':'已查看';

        let bodyText='', summarySettled=false;
        if(!norm){
          bodyText=!item.connected?'该电脑当前未连接，连接恢复后将自动同步画面并生成总结。':
            item.replaying?'正在同步该窗口的终端画面…':'该窗口刚启动或当前屏幕为空，正在等待输入指令。';
        }else if(m.exactCached){
          bodyText=m.exactCached.summary;
          summarySettled=!item.streaming&&liveSummarizingSid!==item.sid;
        }else if(m.fallbackCached){
          bodyText=m.fallbackCached.summary+(item.streaming?'\n（窗口正在产生新输出，稳定后自动刷新总结…）':
            liveSummarizingSid===item.sid?'\n（正在刷新中文总结…）':'\n（等待刷新最新总结…）');
        }else{
          const snippet=fallbackLivePreview(item.screenText);
          bodyText=(failedLiveKeys.has(cKey)?'暂未生成模型摘要，最近画面摘录：\n':'正在生成中文情况总结…\n')+snippet;
        }
        card.bodyNode.textContent=bodyText;
        card.bodyNode.setAttribute('data-summary-state',summarySettled?'settled':'updating');
        card.jump.setAttribute('aria-label',[speaker,m.badgeText,bodyText].filter(Boolean).join('，'));
        card.toolsRow.hidden=!norm;
        const adviceBusy=liveAdviceBusySids.has(item.sid);
        const adviceEntry=liveAdviceCache.get(item.sid);
        const adviceErr=liveAdviceErrors.get(item.sid)||'';
        const showSuggest=Boolean(norm&&item.connected&&!item.streaming&&!m.isRunning);
        if(norm){
          card.rawText.textContent=item.screenText;
          card.rawBox.open=liveOpenRawDetails.has(item.sid);
          const isFailed=failedLiveKeys.has(cKey);
          card.retryBtn.textContent=liveSummarizingSid===item.sid?'总结中…':(isFailed?'重试总结':'刷新');
          card.retryBtn.disabled=liveSummarizingSid===item.sid;
          card.suggestBtn.hidden=!showSuggest;
          card.suggestBtn.textContent=adviceBusy?'建议中…':'智能建议';
          card.suggestBtn.disabled=adviceBusy;
        }else{
          card.suggestBtn.hidden=true;
        }
        if(adviceBusy){
          card.adviceBox.hidden=false;
          card.adviceContent='';
          card.suggestedTitle='';
          card.adviceStatus.textContent='3智能体协作中…';
          card.adviceText.textContent='正在启动 3 智能体协作（对话梳理 + Idea/论文检索 + 讨论决策）…';
          card.adviceRenameBtn.hidden=true;
          card.adviceActions.hidden=true;
        }else if(adviceEntry&&adviceEntry.text){
          card.adviceBox.hidden=false;
          card.adviceContent=adviceEntry.text;
          card.suggestedTitle=adviceEntry.suggestedTitle||'';
          card.adviceStatus.textContent=adviceEntry.cKey===cKey?adviceEntry.provider:'画面已更新，可重新点击智能建议';
          card.adviceText.textContent=adviceEntry.displayText||adviceEntry.text;
          card.adviceRenameBtn.hidden=!(card.suggestedTitle&&card.suggestedTitle!==item.window);
          card.adviceRenameBtn.textContent=card.suggestedTitle?('改名为：'+card.suggestedTitle):'应用建议名';
          card.adviceActions.hidden=false;
        }else if(adviceErr){
          card.adviceBox.hidden=false;
          card.adviceContent='';
          card.suggestedTitle='';
          card.adviceStatus.textContent='提示';
          card.adviceText.textContent=adviceErr;
          card.adviceRenameBtn.hidden=true;
          card.adviceActions.hidden=true;
        }else{
          card.adviceBox.hidden=true;
          card.adviceContent='';
          card.suggestedTitle='';
          card.adviceRenameBtn.hidden=true;
        }
        nodes.push(card.article);
      }
      liveDayNodes.clear();
      const sameOrder=liveList.children.length===nodes.length&&nodes.every((n,i)=>liveList.children[i]===n);
      if(!sameOrder){liveList.replaceChildren(...nodes);liveList.scrollTop=prevScrollTop;}
    }

    function setOpen(open){
      if(open&&!enabled)return;
      openVersion++;
      clearTimeout(timer);
      clearTimeout(liveSettleTimer);
      if(!layout.parentNode&&open){stage.before(layout);layout.append(stage,dock);}
      dock.hidden=!open;
      layout.toggleAttribute('data-open',open);
      toggle.setAttribute('aria-expanded',String(open));
      if(railToggle){
        railToggle.setAttribute('aria-expanded',String(open));
        railToggle.setAttribute('aria-pressed',String(open));
      }
      if(open){
        if(hasLiveMode){
          setView('live',false);
        }else{
          setLiveMonitoring?.(currentView==='live',onLiveWorkspaceChanged);
        }
        showLatestOnRender=true;updateInspection();
        if(currentView!=='live')status.textContent='正在读取窗口消息…';
        void refresh();
        if(currentView==='live'){renderLivePanel();void pumpLiveSummaries();}
      }
      else {
        setLiveMonitoring?.(false,onLiveWorkspaceChanged);
        cancelPendingNavigation();
        unreadOnly=false;
        setSettings(false);confirmation=null;automaticReview=null;automaticConfirm.hidden=true;
        const hadHistory=earlier.size>0;
        resetHistory();
        if(hadHistory)render();
        fingerprint='';liveFingerprint='';
      }
      fit();
    }

    function setView(view,focusControl=true){
      if(view==='live'&&!hasLiveMode)view='feed';
      currentView=view;
      assistantOpen=view==='assistant';
      if(liveMode)liveMode.setAttribute('aria-pressed',String(view==='live'));
      activityMode.setAttribute('aria-pressed',String(view==='feed'));
      assistantMode.setAttribute('aria-pressed',String(view==='assistant'));
      liveSection.hidden=view!=='live';
      toolbar.hidden=view==='live';
      transcript.hidden=view!=='feed';
      assistant.hidden=view!=='assistant';
      unreadBadge.hidden=view!=='feed'||((supportsUnread()?!snapshot?.unread_count:true)&&!unreadOnly);
      if(!dock.hidden)setLiveMonitoring?.(view==='live',onLiveWorkspaceChanged);
      if(view==='assistant'){
        assistantHistoryScope=null;
        renderTurns();void readAssistantHistory();updateQuestion();void checkAgy();
        if(focusControl)question.focus?.();
      }else if(view==='live'){
        clearReview=false;status.textContent='';
        renderLivePanel();void pumpLiveSummaries();
        if(focusControl)liveMode?.focus?.();
      }else{
        clearReview=false;
        render();
        if(focusControl)activityMode.focus?.();
      }
    }

    function setMode(open){
      setView(open?'assistant':'feed',true);
    }

    async function checkAgy(){
      const api=bridge(), sequence=++agyCheck;
      agyButton.hidden=typeof openLocalAgy!=='function'||typeof api?.coordinator_agy_status!=='function'||
        typeof api?.open_coordinator_agy!=='function';
      agyButton.disabled=true;
      if(agyButton.hidden)return;
      let available=false;
      try{available=(await api.coordinator_agy_status())?.available===true;}catch{}
      if(sequence!==agyCheck||bridge()!==api)return;
      agyButton.disabled=!available||agyBusy;
      agyButton.title=available?'打开本机 Antigravity CLI':'本机 Antigravity CLI 不可用';
    }

    async function launchAgy(){
      if(agyBusy||agyButton.hidden||agyButton.disabled)return;
      agyBusy=true;agyButton.disabled=true;agyStatus.textContent='';
      try{
        const result=await openLocalAgy();
        agyStatus.textContent=result?.ok===true?'已打开本机 Antigravity CLI。':'无法打开本机 Antigravity CLI。';
      }catch{agyStatus.textContent='无法打开本机 Antigravity CLI。';}
      finally{agyBusy=false;void checkAgy();}
    }

    function renderTurns(pending=questionPending?.draft||''){
      const entries=[];
      function bubble(text,provider){
        const el=node('div',undefined,'cockpit-assistant-bubble '+(provider?'cockpit-assistant-reply':'cockpit-assistant-user'));
        if(provider)el.append(node('strong',provider));
        el.append(node('p',text));entries.push(el);
      }
      for(const turn of turns){bubble(turn.question);bubble(turn.answer,turn.provider);}
      if(pending){bubble(pending);bubble('等待回复','助手');}
      if(!entries.length)entries.push(node('p','想问什么？','cockpit-feed-empty'));
      exchange.replaceChildren(...entries);exchange.scrollTop=exchange.scrollHeight;
    }

    function updateQuestion(){
      const api=bridge(),profile=questionProfiles.get(questionModels.value);
      modes.hidden=hasLiveMode||typeof api?.cockpit_feed_ask!=='function';
      if(typeof api?.cockpit_feed_ask!=='function'&&assistantOpen)setView('feed',false);
      questionModels.disabled=!questionProfiles.size;
      question.disabled=questionBusy||!!questionPending;
      askButton.disabled=questionBusy||!!questionPending||!!assistantHistoryRead||clearReview||clearBusy||
        !profile||!question.value?.trim();
      clearHistory.hidden=!assistantHistoryApi();
      clearHistory.disabled=!turns.length||questionBusy||!!questionPending||clearBusy;
      clearBox.hidden=clearHistory.hidden||!clearReview;
      clearConfirm.disabled=clearHistory.disabled;clearCancel.disabled=clearBusy;
      askRecover.hidden=!questionPending;
      askRecover.disabled=questionBusy||questionRecovering;
      askConfirm.disabled=questionBusy||questionRecovering;
      const review=questionPending?questionPending.retryable&&questionPending:questionReview;
      askConfirm.textContent=questionPending?'重发原问题':'确认发送问题';
      askCancel.hidden=!!questionPending;
      questionReviewBox.hidden=!review;
      if(review){
        questionReviewTitle.textContent='发送至 '+profileLabel(review.provider);
        questionPreview.textContent=review.text;
      }
      const frozen=questionBusy||!!questionPending;
      const nextEvidence=JSON.stringify([frozen,[...evidence]]);
      if(nextEvidence!==evidenceFingerprint){
        evidenceFingerprint=nextEvidence;
        evidenceList.hidden=!evidence.size;
        evidenceList.replaceChildren(...Array.from(evidence,([id,title])=>{
          const item=node('li');
          const remove=button('移除',()=>changeEvidence(id,title));
          remove.disabled=frozen;remove.setAttribute('aria-label','移除引用 '+title);
          item.append(node('span',title),remove);
          return item;
        }));
      }
    }

    const evidenceId=id=>typeof id==='string'&&/^feed-[a-f0-9]{64}$/.test(id);

    function clearEvidence(){
      evidence.clear();
      if(questionReview?.messageIds)questionReview=null;
      if(questionPending?.messageIds){
        questionPending.text=undefined;
        questionPending.retryable=false;
      }
    }

    function changeEvidence(id,title,open=false){
      if(snapshot?.assistant_evidence!==1||questionBusy||questionPending)return;
      if(evidence.has(id))evidence.delete(id);
      else{
        if(!open||evidence.size>=3)return;
        evidence.set(id,title);
        setMode(true);
      }
      questionReview=null;assistantStatus.textContent='';
      render();
    }

    function assistantHistoryApi(){
      const api=bridge();
      return assistantScope&&snapshot?.assistant_history===1&&typeof api?.cockpit_feed_ask_history==='function'&&
        typeof api?.cockpit_feed_ask_clear==='function'?api:null;
    }

    async function readAssistantHistory(){
      const api=assistantHistoryApi(),scope=assistantScope;
      if(!assistantOpen||!api||assistantHistoryRead||clearBusy||assistantHistoryScope===scope)return;
      const version=assistantHistoryVersion;
      const operation={};assistantHistoryRead=operation;updateQuestion();
      try{
        const result=await api.cockpit_feed_ask_history();
        if(version!==assistantHistoryVersion||scope!==assistantScope||api!==assistantHistoryApi()||!assistantOpen)return;
        if(result?.ok!==true||result.scope!==scope||!Array.isArray(result.turns)||result.turns.length>32)throw Error();
        const rows=result.turns.filter(row=>typeof row?.request_id==='string'&&typeof row.question==='string'&&
          typeof row.answer==='string'&&typeof row.provider==='string'&&typeof row.model==='string')
          .map(row=>({id:row.request_id,question:row.question,answer:row.answer,provider:profileLabel(row)}));
        turns.splice(0,turns.length,...rows);renderTurns();
      }catch{
        if(version===assistantHistoryVersion&&scope===assistantScope&&assistantOpen&&!questionPending)
          assistantStatus.textContent='暂时无法读取本机问答记录。';
      }finally{
        if(assistantHistoryRead===operation){
          assistantHistoryRead=null;
          if(version===assistantHistoryVersion&&assistantOpen)assistantHistoryScope=scope;
          updateQuestion();
        }
      }
    }

    async function clearAssistantHistory(){
      const api=assistantHistoryApi(),scope=assistantScope;
      if(!api||!clearReview||clearHistory.disabled)return;
      clearBusy=true;assistantHistoryVersion++;updateQuestion();
      try{
        const result=await api.cockpit_feed_ask_clear();
        if(api!==assistantHistoryApi()||scope!==assistantScope)return;
        if(result?.ok!==true)throw Error();
        turns.length=0;clearReview=false;questionReview=null;
        assistantHistoryScope=scope;assistantStatus.textContent='本机问答记录已清空。';renderTurns();
      }catch{if(scope===assistantScope)assistantStatus.textContent='清空未确认，请重试。';}
      finally{clearBusy=false;updateQuestion();}
    }

    function saveQuestion(){
      try{
        if(questionPending){
          const {scope,draft,text,messageIds,revision,nonce,provider,storeQuestion}=questionPending;
          const context=messageIds?{messageIds}:{text};
          root.sessionStorage.setItem(pendingQuestionKey,JSON.stringify({scope,draft,...context,revision,nonce,storeQuestion,
            provider:{provider:provider.provider,model:provider.model}}));
        }else root.sessionStorage.removeItem(pendingQuestionKey);
      }catch{} // The same-window receipt can still be checked if storage is unavailable.
    }

    function adoptAssistantScope(){
      const value=snapshot?.assistant_scope;
      if(typeof value!=='string'||!/^[a-f0-9]{64}$/.test(value)||value===assistantScope)return;
      if(assistantScope!==null){
        turns.length=0;question.value='';questionReview=null;assistantStatus.textContent='';clearEvidence();
      }
      assistantHistoryVersion++;assistantHistoryScope=null;assistantHistoryRead=null;clearReview=false;
      assistantScope=value;questionPending=null;
      try{
        const raw=root.sessionStorage.getItem(pendingQuestionKey)||'';
        const stored=raw.length<=8192?JSON.parse(raw||'null'):null;
        const ids=stored?.messageIds;
        const context=ids===undefined?typeof stored?.text==='string'&&stored.text.length<=1200&&stored.text.trim():
          Array.isArray(ids)&&ids.length>=1&&ids.length<=3&&ids.every(evidenceId)&&new Set(ids).size===ids.length;
        if(stored?.scope===value&&typeof stored.draft==='string'&&stored.draft.length<=1000&&stored.draft.trim()&&
           context&&
           typeof stored.nonce==='string'&&/^[A-Za-z0-9_-]{1,64}$/.test(stored.nonce)&&
           Number.isSafeInteger(stored.revision)&&typeof stored.provider?.provider==='string'&&typeof stored.provider?.model==='string'){
          questionPending={...stored,storeQuestion:stored.storeQuestion===true,retryable:false};question.value=stored.draft;
        }else if(raw)root.sessionStorage.removeItem(pendingQuestionKey);
      }catch{}
      renderTurns();
    }

    function acceptQuestion(review,result){
      if(typeof result.answer!=='string'||!result.answer||result.provider?.provider!==review.provider.provider||
         result.provider.model!==review.provider.model)throw Error();
      const id=result.request_id||review.nonce;
      if(!turns.some(turn=>turn.id===id))turns.push({id,question:review.draft,answer:result.answer,provider:profileLabel(result.provider)});
      if(turns.length>32)turns.shift();
      question.value='';questionReview=null;questionPending=null;clearEvidence();
      assistantHistoryVersion++;
      assistantStatus.textContent='';saveQuestion();renderTurns();render();
    }

    async function recoverQuestion(){
      const api=bridge(),pending=questionPending;
      if(!pending||questionBusy||questionRecovering||typeof api?.cockpit_feed_ask_status!=='function')return;
      questionRecovering=true;updateQuestion();
      try{
        const result=await api.cockpit_feed_ask_status({nonce:pending.nonce});
        if(questionPending!==pending||bridge()!==api)return;
        if(result?.ok!==true)throw Error();
        if(result.status==='ready')acceptQuestion(pending,result);
        else if(result.status==='not_received'){
          if(pending.messageIds&&!pending.text){
            questionPending=null;saveQuestion();renderTurns();
            assistantStatus.textContent='服务端暂无此请求回执。请重新引用消息并预览。';
          }else{
            pending.retryable=true;assistantStatus.textContent='服务端暂无此请求回执，可以重发原问题。';
          }
        }else if(['queued','running'].includes(result.status)){
          pending.retryable=false;assistantStatus.textContent='请求已收到，正在等待回复。';
        }else if(['failed','stale','cancelled','unverifiable'].includes(result.status)){
          questionPending=null;questionReview=null;saveQuestion();renderTurns();
          assistantStatus.textContent='无法恢复上一条回复，草稿已保留。';
        }
      }catch{if(questionPending===pending)assistantStatus.textContent='暂时无法查到回复，可以稍后检查。';}
      finally{questionRecovering=false;updateQuestion();}
    }

    function conversationQuestion(text){
      if(!turns.length)return text;
      const label='本轮问题：'+text;
      const prefix='本窗口的前文：\n';
      const context=turns.slice(-4).map(turn=>`用户：${turn.question}\n助手：${turn.answer}`).join('\n');
      const remaining=1200-prefix.length-label.length-2;
      return prefix+context.slice(-remaining).replace(/^[\uDC00-\uDFFF]/,'')+'\n\n'+label;
    }

    async function prepareQuestion(){
      const api=bridge(),profile=questionProfiles.get(questionModels.value),draft=question.value?.trim();
      if(questionBusy||questionPending||assistantHistoryRead||clearReview||clearBusy||!draft||!profile||
        typeof api?.cockpit_feed_ask!=='function')return;
      const selection=modelRevision;
      const messageIds=evidence.size?[...evidence.keys()]:null;
      questionReview=null;questionBusy=true;assistantStatus.textContent='正在准备预览…';updateQuestion();
      try{
        const text=messageIds?draft:conversationQuestion(draft);
        const preview=await api.cockpit_feed_ask({question:text,provider:profile.provider,approve:false,
          ...(messageIds?{message_ids:messageIds}:{})});
        if(bridge()!==api||selection!==modelRevision||profile.provider!==questionModels.value)return;
        if(messageIds&&(snapshot?.assistant_evidence!==1||messageIds.length!==evidence.size||
          messageIds.some(id=>!evidence.has(id))))return;
        if(preview?.ok!==true||typeof preview.preview!=='string'||!preview.preview||
           (!messageIds&&preview.preview!==text)||preview.provider?.provider!==profile.provider||
           !Number.isSafeInteger(preview.revision))throw Error();
        questionReview={draft,text:preview.preview,...(messageIds?{messageIds}:{}),provider:preview.provider,revision:preview.revision,
          nonce:root.crypto.randomUUID(),storeQuestion:!!assistantHistoryApi()};
        assistantStatus.textContent='';
      }catch{if(selection===modelRevision)assistantStatus.textContent='无法预览问题，请重试。';}
      finally{questionBusy=false;updateQuestion();}
    }

    async function sendQuestion(){
      const api=bridge(),review=questionPending||questionReview,scope=assistantScope;
      if(!review||questionBusy||questionRecovering||review.draft!==question.value?.trim()||
         (questionPending?!questionPending.retryable:review.provider.provider!==questionModels.value))return;
      if(scope&&typeof api?.cockpit_feed_ask_status==='function'){
        questionPending={...review,scope,retryable:false};saveQuestion();
      }
      questionBusy=true;assistantStatus.textContent='';updateQuestion();renderTurns(review.draft);
      try{
        const approval={question:review.messageIds?review.draft:review.text,provider:review.provider.provider,approve:true,
          revision:review.revision,nonce:review.nonce};
        if(review.messageIds)approval.message_ids=review.messageIds;
        if(review.storeQuestion)approval.history_question=review.draft;
        const result=await api.cockpit_feed_ask(approval);
        if(bridge()!==api||assistantScope!==scope)return;
        if(result?.ok!==true){
          if(review.messageIds&&['not_found','permission_denied','source_unavailable','preview_stale','invalid_input'].includes(result?.error)){
            questionPending=null;questionReview=null;saveQuestion();
            assistantStatus.textContent='引用消息已变化，请检查引用并重新预览。';
            return;
          }
          throw Error();
        }
        acceptQuestion(review,result);
      }catch{assistantStatus.textContent=questionPending?'发送结果未确认，正在检查原请求。':'发送结果未确认，可以用同一确认记录重试。';}
      finally{questionBusy=false;updateQuestion();renderTurns();void recoverQuestion();if(assistantOpen&&!questionPending)question.focus?.();}
    }

    function setSettings(open){
      settings.hidden=!open;
      settingsButton.setAttribute('aria-expanded',String(open));
      liveSettingsBtn.setAttribute('aria-expanded',String(open));
      if(!open){closeInspection();automaticReview=null;renderAutomatic();}
    }

    function schedule(){
      clearTimeout(timer);
      if(!dock.hidden&&!doc.hidden)timer=setTimeout(()=>void refresh(),2500);
    }

    async function refresh(){
      if(dock.hidden||doc.hidden)return;
      if(refreshing){dirty=true;return;}
      const api=bridge();
      if(!api){status.textContent='暂时无法读取群聊。';renderAutomatic();updateInspection();schedule();return;}
      updateInspection();
      const version=openVersion;
      const settingVersion=automaticVersion;
      const sourceVersion=enrollmentVersion;
      refreshing=true;
      refreshButton.disabled=true;
      try{
        const next=await api.cockpit_feed_snapshot();
        if(version!==openVersion||dock.hidden||bridge()!==api)return;
        setEnrollment(api,next,sourceVersion);
        if(next?.enabled===false){enabled=false;updateMenu();return;}
        if(next?.enabled!==true){
          if(next?.error==='permission_denied'){
            snapshot=null;unreadOnly=false;clearEvidence();
            closeInspection();
            resetHistory();assistantHistoryVersion++;assistantHistoryRead=null;assistantHistoryScope=null;
            assistantScope=null;questionPending=null;questionReview=null;clearReview=false;turns.length=0;question.value='';
            saveQuestion();renderTurns();render();
          }
          status.textContent='暂时无法读取群聊。';return;
        }
        if(['正在读取窗口消息…','暂时无法读取群聊。',automaticUnconfirmed].includes(status.textContent))status.textContent='';
        reconcileHistory(next);
        snapshot=automaticBusy||settingVersion!==automaticVersion?
          {...next,automatic:snapshot?.automatic}:next;
        if(unreadOnly&&!supportsUnread())unreadOnly=false;
        adoptAssistantScope();
        render();
        if(unreadOnly&&!unreadLoaded&&snapshot.unread_count>0)void loadHistory();
        void syncHistory(api,version);
        void readAssistantHistory();
        void recoverQuestion();
      }catch{
        if(version===openVersion)status.textContent='暂时无法读取群聊。';
      }finally{
        refreshing=false;refreshButton.disabled=false;
        if(dirty){dirty=false;void refresh();}
        else schedule();
      }
    }

    function resetHistory(){
      historyVersion++;
      earlier.clear();historyEpoch=null;historyBefore=null;historyLoaded=false;historyBusy=false;prependHistory=false;
      historySync=null;historySyncOffset=0;
      unreadEntries.clear();unreadLoaded=false;unreadBefore=null;
    }

    function rememberHistory(messages,entries=earlier){
      for(const item of orderedMessages(messages))entries.set(item.id,item);
      if(entries.size>messageLimit){
        const retained=orderedMessages([...entries.values()]);
        entries.clear();
        for(const item of retained)entries.set(item.id,item);
      }
    }

    function reconcileHistory(next){
      const epoch=typeof next.history_epoch==='string'&&next.history_epoch?next.history_epoch:null;
      if(epoch!==historyEpoch){
        if(!inspectionBody.hidden)closeInspection();
        resetHistory();historyEpoch=epoch;clearEvidence();
      }
      if(next.assistant_evidence!==1&&evidence.size)clearEvidence();
      if(historyLoaded)rememberHistory(snapshot?.messages);
      else historyBefore=epoch&&typeof next.history_before==='string'?next.history_before:null;
    }

    function historySyncIds(){
      const recent=new Set((Array.isArray(snapshot?.messages)?snapshot.messages:[]).map(message=>message.id));
      const candidates=[...new Set([...earlier.keys(),...unreadEntries.keys()])].filter(id=>!recent.has(id));
      if(candidates.length<=32)return candidates;
      const top=items.scrollTop,bottom=top+items.clientHeight;
      const inView=candidates.filter(id=>{
        const row=renderedRows.get(id);
        return !!row&&row.offsetTop<bottom&&row.offsetTop+row.offsetHeight>top;
      }).slice(0,16);
      const visible=new Set(inView);
      const background=candidates.filter(id=>!visible.has(id));
      const start=historySyncOffset%background.length;
      const rotated=background.slice(start).concat(background.slice(0,start));
      const batch=rotated.slice(0,32-inView.length);
      historySyncOffset=(start+batch.length)%background.length;
      return inView.concat(batch);
    }

    async function syncHistory(api,version){
      if(historySync||!historyEpoch||snapshot?.history_sync!==true||typeof api.cockpit_feed_history_updates!=='function')return;
      const ids=historySyncIds();
      if(!ids.length)return;
      const job={},epoch=historyEpoch;
      historySync=job;
      const current=()=>historySync===job&&version===openVersion&&bridge()===api&&historyEpoch===epoch;
      try{
        const result=await api.cockpit_feed_history_updates({ids,epoch});
        if(!current())return;
        if(result?.error==='stale_cursor'||result?.error==='permission_denied'){
          resetHistory();render();return;
        }
        if(result?.ok!==true||result.history_epoch!==epoch||!Array.isArray(result.messages)||
           result.messages.length>ids.length||!result.messages.every(update=>typeof update?.id==='string'&&
           typeof update.read==='boolean'&&typeof update.source_id==='string'&&
           typeof update.endpoint==='string'&&typeof update.room==='string'))return;
        const updates=new Map(result.messages.map(update=>[update.id,update]));
        for(const entries of [earlier,unreadEntries]){
          for(const id of ids){
            const previous=entries.get(id),update=updates.get(id);
            if(!previous)continue;
            if(!update){entries.delete(id);continue;}
            entries.set(id,{...previous,read:update.read,source_id:update.source_id,
              endpoint:update.endpoint,room:update.room,suggestion:update.suggestion,
              auto_suggestion:update.auto_suggestion,routes:update.routes});
          }
        }
        render();
      }catch{}finally{if(historySync===job)historySync=null;}
    }

    function supportsUnread(){
      return Number.isSafeInteger(snapshot?.unread_count)&&snapshot.unread_count>=0&&!!historyEpoch&&
        typeof bridge()?.cockpit_feed_history==='function';
    }

    function toggleUnread(){
      if(!supportsUnread())return;
      unreadOnly=!unreadOnly;
      unreadEntries.clear();unreadLoaded=false;unreadBefore=null;
      historyVersion++;historyBusy=false;historySync=null;historySyncOffset=0;prependHistory=false;
      if(assistantOpen)setMode(false);
      showLatestOnRender=true;
      render();
      if(unreadOnly&&snapshot.unread_count>0)void loadHistory();
    }

    function updateHistoryControl(){
      const more=unreadOnly?unreadBefore||!unreadLoaded&&snapshot?.unread_count>0:historyBefore;
      loadEarlier.hidden=!more||typeof bridge()?.cockpit_feed_history!=='function';
      loadEarlier.disabled=historyBusy;
      loadEarlier.textContent=historyBusy?'正在读取历史…':unreadOnly?'查看较早未读':'查看更早消息';
    }

    async function loadHistory(){
      const unread=unreadOnly,before=unread?unreadBefore:historyBefore;
      const api=bridge(),epoch=historyEpoch,version=openVersion,revision=historyVersion;
      if((!before&&(!unread||unreadLoaded))||!epoch||historyBusy||typeof api?.cockpit_feed_history!=='function')return;
      historyBusy=true;updateHistoryControl();
      const current=()=>version===openVersion&&bridge()===api&&historyVersion===revision&&historyEpoch===epoch;
      try{
        const result=await api.cockpit_feed_history({before,epoch,...(unread?{unread:true}:{})});
        if(!current())return;
        if(result?.error==='stale_cursor'||result?.error==='permission_denied'){
          resetHistory();render();status.textContent='历史消息已更新，请重新查看。';void refresh();return;
        }
        const next=result?.history_before;
        if(result?.ok!==true||result.history_epoch!==epoch||!Array.isArray(result.messages)||
           next!==null&&(typeof next!=='string'||!next||next===before)){
          status.textContent='暂时无法读取更早消息。';return;
        }
        if(unread){
          rememberHistory(result.messages,unreadEntries);
          unreadBefore=next;unreadLoaded=true;
        }else{
          rememberHistory(result.messages);
          historyBefore=next;historyLoaded=true;
        }
        prependHistory=result.messages.length>0&&before!==null;
        status.textContent='';render();
      }catch{if(current())status.textContent='暂时无法读取更早消息。';}
      finally{if(current()){historyBusy=false;updateHistoryControl();}}
    }

    function updateInspection(){
      const api=bridge();
      inspection.hidden=typeof api?.cockpit_feed_inspect!=='function';
      if(!inspectionBody.hidden&&(inspection.hidden||api!==inspectionBridge))closeInspection();
    }

    function closeInspection(){
      if(pendingNavigation&&pendingNavigation===inspectionNavigation)cancelPendingNavigation();
      inspectionVersion++;
      inspectionBridge=null;
      inspectionBody.hidden=true;
      inspectAction.setAttribute('aria-expanded','false');
      inspectionResults.replaceChildren();
    }

    async function openInspectedTarget(entry,version,chooseSource=false){
      const api=bridge();
      const sameInspection=()=>!!api&&api===inspectionBridge&&bridge()===api&&
        version===inspectionVersion&&!inspectionBody.hidden&&!dock.hidden;
      if(!sameInspection())return;
      cancelPendingNavigation();
      const navigation=new AbortController();
      pendingNavigation=inspectionNavigation=navigation;
      const current=()=>!navigation.signal.aborted&&sameInspection();
      const unavailable='对应窗口暂时不可用。',needsNew=entry.state==='capture_gap';
      const sourceResult=opened=>needsNew?
        (opened?'已打开新建对话记录模式。':'无法打开新建对话记录模式。'):
        (opened?'已打开记录源选择。':'无法打开记录源选择。');
      try{
        if(!target(entry)&&typeof waitForTarget==='function'){
          const result=waitForTarget(entry,navigation.signal);
          if(result){
            inspectionStatus.textContent='正在等待目标窗口连接…';
            const ready=await result;
            if(!current())return;
            if(!ready){inspectionStatus.textContent=unavailable;return;}
          }
        }
        if(!target(entry)){inspectionStatus.textContent=unavailable;return;}
        if(!chooseSource){
          inspectionStatus.textContent=openTarget(entry)?'已打开对应窗口。':unavailable;
          return;
        }
        inspectionStatus.textContent=needsNew?'正在打开新建记录窗口…':'正在读取可选记录源…';
        let opened=false;
        try{opened=await bindTarget(entry,current);}catch{}
        if(current())inspectionStatus.textContent=sourceResult(opened);
      }catch{
        if(current())inspectionStatus.textContent=unavailable;
      }finally{
        if(pendingNavigation===navigation)pendingNavigation=null;
        if(inspectionNavigation===navigation)inspectionNavigation=null;
      }
    }

    function knownFeedMessages(){
      const recent=Array.isArray(snapshot?.messages)?snapshot.messages:[];
      return [...recent,...earlier.values(),...unreadEntries.values()];
    }

    function friendlySourceLabel(sourceId,sourceObj){
      const allSources=[...sourceRows(snapshot?.sources),...sourceRows(snapshot?.enrolled_sources)];
      const src=sourceObj||allSources.find(item=>item?.source_id===sourceId);
      const id=typeof sourceId==='string'?sourceId:src?.source_id||'';
      const room=typeof src?.room==='string'?src.room.trim():'';
      const msgMachine=knownFeedMessages().find(m=>m?.source_id===id&&typeof m.machine==='string'&&m.machine.trim())?.machine?.trim()||'';
      const machine=(typeof src?.machine==='string'&&src.machine.trim())||msgMachine;
      if(typeof src?.machine==='string'&&src.machine.trim()){
        return room&&room.toLowerCase()!==machine.toLowerCase()?`${machine} (${room})`:machine;
      }
      if(/^room-[0-9a-f]{16,}$/i.test(id)){
        if(machine&&room)return machine.toLowerCase()===room.toLowerCase()?machine:`${machine} (${room})`;
        if(room)return room;
        return machine?`${machine} (本机主工作区)`:'本机主工作区';
      }
      if(localSourceNames[id])return `${localSourceNames[id]} (${id})`;
      return room||id;
    }

    function renderInspection(sources){
      const version=inspectionVersion;
      const groups=[];
      for(const source of sources.slice(0,16)){
        if(typeof source?.source_id!=='string')continue;
        const group=node('section');
        const state=inspectionStates[source.status]||'来源状态待核实';
        const count=Number.isSafeInteger(source.live_count)&&source.live_count>0?source.live_count+' 个运行中会话':'';
        const sourceHeading=/^room-[0-9a-f]{16,}$/i.test(source.source_id)?friendlySourceLabel(source.source_id,source):source.source_id;
        group.append(node('h3',[sourceHeading,state,count].filter(Boolean).join(' · ')));
        const windows=node('ul');
        const records=Array.isArray(source.windows)?source.windows:[];
        for(const entry of records.slice(0,100)){
          if(!entry||typeof entry!=='object')continue;
          const label=[entry.machine,entry.window,recordingStates[entry.state]||'记录待核实',entry.provider]
            .filter(Boolean).join(' · ');
          const destination={...entry,endpoint:source.endpoint,room:source.room};
          const item=node('li');
          const locate=button(label,()=>openInspectedTarget(destination,version));
          locate.className='cockpit-feed-inspection-window';
          item.append(locate);
          if(['unbound','capture_gap'].includes(entry.state)&&typeof entry.journal_id==='string'&&typeof bindTarget==='function'){
            const action=entry.state==='capture_gap'?'新建可采集会话':'选择记录源';
            const bind=button(action,async()=>{
              bind.disabled=true;
              try{await openInspectedTarget(destination,version,true);}finally{bind.disabled=false;}
            });
            bind.setAttribute('aria-label','为 '+(entry.window||'此窗口')+' '+action);
            item.append(bind);
          }
          windows.append(item);
        }
        group.append(windows);groups.push(group);
      }
      inspectionResults.replaceChildren(...groups);
      inspectionStatus.textContent=groups.length?'':'暂无已配置来源的检查结果。';
    }

    async function inspectSources(){
      const api=bridge();
      if(dock.hidden||inspecting||typeof api?.cockpit_feed_inspect!=='function')return;
      if(pendingNavigation&&pendingNavigation===inspectionNavigation)cancelPendingNavigation();
      inspectionBridge=api;
      inspecting=true;inspectAction.disabled=true;
      const version=++inspectionVersion;
      inspectionBody.hidden=false;
      inspectAction.setAttribute('aria-expanded','true');
      inspectionResults.replaceChildren();
      inspectionStatus.textContent='正在检查记录源…';
      try{
        const result=await api.cockpit_feed_inspect();
        if(version!==inspectionVersion||bridge()!==api)return;
        if(result?.ok===true&&Array.isArray(result.sources))renderInspection(result.sources);
        else inspectionStatus.textContent=result?.error==='timeout'?'检查记录源超时，请重试。':'暂时无法检查记录源。';
      }catch{
        if(version===inspectionVersion)inspectionStatus.textContent='暂时无法检查记录源。';
      }finally{
        inspecting=false;inspectAction.disabled=false;
      }
    }

    function configuredAutomaticSources(){
      const rows=[...sourceRows(snapshot?.sources),...sourceRows(snapshot?.enrolled_sources)];
      return automaticSourceIds(rows.map(item=>item?.source_id))||[];
    }

    function reviewAutomatic(){
      const state=automaticState(snapshot?.automatic),profile=profiles.get(models.value);
      const scoped=snapshot?.automatic_scoping===1;
      if(dock.hidden||automaticBusy||!state||!profile||(!scoped&&sameAutomaticProfile(state,profile))||
        typeof bridge()?.cockpit_feed_set_automatic!=='function')return;
      const catalog=scoped?configuredAutomaticSources():null;
      if(scoped&&!catalog.length)return;
      const review={provider:profile.provider,model:profile.model,previous:state,catalog};
      if(scoped){
        const baseline=sourceRows(snapshot?.sources);
        review.sources=state.enabled?(state.sources||baseline.map(item=>item?.source_id)).filter(id=>catalog.includes(id)):[];
        automaticScopeOptions.replaceChildren(...catalog.map(id=>{
          const checkbox=node('input');
          checkbox.type='checkbox';checkbox.value=id;checkbox.checked=review.sources.includes(id);
          checkbox.addEventListener('change',()=>{
            if(automaticReview!==review)return;
            const selected=new Set(review.sources);
            if(checkbox.checked)selected.add(id);else selected.delete(id);
            review.sources=[...selected].sort();
            renderAutomatic();
          });
          const label=node('label');
          label.append(checkbox,node('span',friendlySourceLabel(id)));
          return label;
        }));
      }
      automaticReview=review;
      renderAutomatic();
    }

    function currentAutomaticReview(state,profile){
      const review=automaticReview;
      return !!review&&state?.enabled===review.previous.enabled&&state.provider===review.previous.provider&&
        state.model===review.previous.model&&sameAutomaticSources(state.sources,review.previous.sources)&&
        sameAutomaticSources(review.catalog,snapshot?.automatic_scoping===1?configuredAutomaticSources():null)&&
        profile?.provider===review.provider&&profile.model===review.model;
    }

    function automaticReviewChanged(state,profile){
      return !automaticReview?.catalog||automaticReview.sources.length>0&&
        (!sameAutomaticProfile(state,profile)||!sameAutomaticSources(state.sources,automaticReview.sources));
    }

    function renderAutomatic(){
      const state=automaticState(snapshot?.automatic),selection=profiles.get(models.value);
      automaticPanel.hidden=!state||typeof bridge()?.cockpit_feed_set_automatic!=='function';
      if(automaticPanel.hidden){automaticReview=null;return;}
      const current=profiles.get(state.provider);
      const pinned={provider:state.provider,model:state.model||current?.model};
      const mode=sameAutomaticProfile(state,current)?'自动建议已开启':'自动建议待恢复';
      const scoped=snapshot?.automatic_scoping===1;
      const scope=state.sources?.map(id=>friendlySourceLabel(id)).join('、');
      automaticLabel.textContent=state.enabled?[mode,profileLabel(pinned),scope].filter(Boolean).join(' · '):'自动建议已关闭';
      automaticAction.textContent=state.enabled?(scoped&&sameAutomaticProfile(state,selection)?'调整自动建议范围':'更换自动建议模型'):'启用自动建议';
      automaticAction.hidden=!selection||(scoped?!configuredAutomaticSources().length:sameAutomaticProfile(state,selection));
      automaticAction.disabled=automaticBusy;
      automaticOff.hidden=!state.enabled;
      automaticOff.disabled=automaticBusy;
      if(!currentAutomaticReview(state,selection))automaticReview=null;
      automaticConfirm.hidden=!automaticReview;
      if(automaticReview){
        automaticScope.hidden=!automaticReview.catalog;
        automaticDisclosure.textContent=(scoped?'仅在选中的来源中，':'已配置且已授权来源中，')+'新收的确认回复节选将发送至 '+
          profileLabel(selection)+'，可能产生 API 调用费用。收起群聊后仍会生成建议。';
        automaticApprove.textContent=state.enabled?(scoped&&sameAutomaticProfile(state,selection)?
          '确认调整自动建议范围':'确认更换自动建议模型'):'确认启用自动建议';
        automaticApprove.disabled=automaticBusy||!automaticReviewChanged(state,selection);
      }
    }

    async function saveAutomatic(enable){
      const api=bridge(),state=automaticState(snapshot?.automatic),selection=profiles.get(models.value);
      if(dock.hidden||automaticBusy||!state||typeof api?.cockpit_feed_set_automatic!=='function'||
        (enable?(!currentAutomaticReview(state,selection)||!automaticReviewChanged(state,selection)):!state.enabled))return;
      const params=enable?{enabled:true,provider:selection.provider,model:selection.model,confirmed:true}:{enabled:false};
      if(enable&&automaticReview.catalog)params.sources=automaticReview.sources;
      automaticReview=null;
      automaticBusy=true;
      automaticVersion++;
      renderAutomatic();
      let confirmed=false;
      try{
        const result=await api.cockpit_feed_set_automatic(params);
        if(bridge()!==api)return;
        const next=automaticState(result?.automatic);
        if(result?.ok!==true||next?.enabled!==enable||
           enable&&(next.provider!==params.provider||next.model&&next.model!==params.model||
             params.sources&&!sameAutomaticSources(next.sources,params.sources)))return;
        snapshot={...snapshot,automatic:next};
        confirmed=true;
      }catch{}finally{
        automaticVersion++;
        automaticBusy=false;
        if(bridge()===api){
          if(!confirmed)status.textContent=automaticUnconfirmed;
          renderAutomatic();
          void refresh();
        }
      }
    }

    function readStatus(message){
      return read.has(message.id)||message.read===true;
    }

    function textOf(entry){
      return typeof entry==='string'?entry:typeof entry?.text==='string'?entry.text:'';
    }

    function dateOf(value){
      const date=new Date(messageTime(value)||NaN);
      return Number.isFinite(date.getTime())?date:null;
    }

    function cancelPendingNavigation(){
      if(!pendingNavigation)return;
      if(pendingNavigation===inspectionNavigation){
        inspectionNavigation=null;
        if(['正在等待目标窗口连接…','正在打开新建记录窗口…','正在读取可选记录源…'].includes(inspectionStatus.textContent))
          inspectionStatus.textContent='';
      }
      pendingNavigation.abort();pendingNavigation=null;
      if(['正在等待目标窗口连接…','正在查找窗口记录…'].includes(status.textContent))status.textContent='';
    }

    async function go(message,suggestion=''){
      const api=bridge();
      if(!api||active.has(message.id))return;
      cancelPendingNavigation();
      const version=openVersion;
      const navigation=new AbortController();
      pendingNavigation=navigation;
      const current=()=>!navigation.signal.aborted&&version===openVersion&&bridge()===api;
      async function copyAdvice(){
        try{return (await copy(suggestion))!==false;}
        catch{return false;}
      }
      active.add(message.id);
      try{
        if(!target(message)&&typeof waitForTarget==='function'){
          const result=waitForTarget(message,navigation.signal);
          if(result){
            status.textContent='正在等待目标窗口连接…';
            await result;
            if(!current())return;
          }
        }
        let archived=false,copied=false;
        if(target(message)){
          if(suggestion)copied=await copyAdvice();
          if(!current())return;
          if(!openTarget(message)){
            status.textContent=copied?'建议已复制，目标窗口暂时不可用。':'目标窗口暂时不可用。';
            return;
          }
        }else{
          if(typeof openArchive==='function'){
            status.textContent='正在查找窗口记录…';
            archived=await openArchive(message,navigation.signal);
            if(!current())return;
          }
          if(!archived){status.textContent='目标窗口暂时不可用。';return;}
          if(suggestion)copied=await copyAdvice();
          if(!current())return;
        }
        if(!readStatus(message)){
          const result=await api.cockpit_feed_read({id:message.id});
          if(result?.ok!==true)throw new Error('read_unconfirmed');
          read.add(message.id);
          if(supportsUnread())void refresh();
        }
        if(current()){
          if(suggestion&&!copied){
            status.textContent=(archived?'已打开只读记录。':'已打开目标窗口。')+'复制未成功，可以选中建议手动复制。';
          }else{
            status.textContent=archived?(copied?'建议已复制，已打开只读记录。':'已打开只读记录。'):
              copied?'建议已复制。请在目标窗口粘贴并检查。':'';
          }
          render();
        }
      }catch{
        if(current())status.textContent='操作未确认，请刷新后重试。';
      }finally{
        if(pendingNavigation===navigation)pendingNavigation=null;
        active.delete(message.id);
      }
    }

    async function prepareSuggestion(message,profile){
      const api=bridge();
      if(!api||typeof api.cockpit_feed_suggest!=='function'||active.has(message.id))return;
      const version=openVersion;
      active.add(message.id);
      try{
        const result=await api.cockpit_feed_suggest({id:message.id,provider:profile.provider,approve:false});
        if(version!==openVersion||bridge()!==api||models.value!==profile.provider)return;
        if(result?.ok!==true||typeof result.preview!=='string'||!result.preview||
          !Number.isSafeInteger(result.revision)||result.provider?.provider!==profile.provider){
          throw new Error('suggestion_preview_unavailable');
        }
        confirmation={id:message.id,provider:profile.provider,label:profileLabel(result.provider),
          text:result.preview,revision:result.revision,attempt:result.attempt};
        status.textContent='';
        render();
      }catch{
        if(version===openVersion)status.textContent='暂时无法预览建议请求。';
      }finally{active.delete(message.id);}
    }

    async function suggest(message,review){
      const api=bridge();
      if(!api||typeof api.cockpit_feed_suggest!=='function'||active.has(message.id)||
         confirmation!==review||models.value!==review.provider)return;
      const version=openVersion;
      active.add(message.id);
      confirmation=null;
      render();
      status.textContent='正在生成建议…';
      try{
        const approval={id:message.id,provider:review.provider,approve:true,revision:review.revision};
        if(typeof review.attempt==='string')approval.attempt=review.attempt;
        const result=await api.cockpit_feed_suggest(approval);
        if(version!==openVersion||bridge()!==api)return;
        const text=textOf(result?.suggestion);
        if(result?.ok!==true||!text)throw new Error('suggestion_unavailable');
        suggestions.set(message.id,{text,provider:review.label});
        status.textContent='';
        render();
      }catch{
        if(version===openVersion)status.textContent='暂时无法生成建议。';
      }finally{active.delete(message.id);}
    }

    const senderKey=message=>JSON.stringify([message.host_installation_id,message.window_id,message.session_id]);

    function machineLabel(message){
      const machine=typeof message.machine==='string'?message.machine.trim():'';
      const room=typeof message.room==='string'?message.room.trim():'';
      const local=!room&&typeof message.endpoint==='string'&&/^ws:\/\/(?:127\.0\.0\.1|localhost|\[::1\])(?::|\/|$)/i.test(message.endpoint);
      if(machine&&room)return machine.toLowerCase()===room.toLowerCase()?machine:`${machine} (${room})`;
      if(machine)return local?`${machine} (本机)`:machine;
      if(room)return room;
      return local?'本机':'未知电脑';
    }

    function speakerTitle(message){
      const hostText=machineLabel(message);
      const windowText=(typeof message.window==='string'&&message.window.trim())||'未命名窗口';
      return `${hostText} · ${windowText}`;
    }

    function parseChineseDigest(text){
      if(typeof text!=='string')return null;
      const match=text.trim().match(/^最新结果[：:]\s*([\s\S]+?)(?:\r?\n+\s*下一步建议[：:]\s*([\s\S]+))?$/u);
      if(!match)return null;
      const result=match[1].trim();
      const advice=(match[2]||'').trim();
      return result?{result,advice}:null;
    }

    function badgeToneFor(stateKey,final){
      if(['failed','error','turn_failed','turn_blocked','turn_interrupted','interrupted'].includes(stateKey))return 'err';
      if(['waiting_user','waiting_permission','ended','running','busy','starting'].includes(stateKey))return 'warn';
      if(final||['completed','confirmed','ready','idle'].includes(stateKey))return 'ok';
      return 'info';
    }

    function author(message){
      const hostText=machineLabel(message);
      const fullTitle=speakerTitle(message);
      const identity=senderKey(message);
      let hue=0;
      for(const character of identity)hue=(hue*31+character.codePointAt(0))%360;
      const avatarChar=Array.from(hostText.replace(/^\(/,''))[0]||'窗';
      const avatar=node('span',avatarChar,'cockpit-feed-avatar');
      avatar.setAttribute('aria-hidden','true');avatar.setAttribute('style','--chat-sender-hue:'+hue);
      const name=node('span',undefined,'cockpit-feed-sender-label');
      name.append(node('strong',fullTitle));
      const line=node('div',undefined,'cockpit-feed-author');line.append(avatar,name);
      return line;
    }

    function card(message,profiles,grouped){
      const article=node('article');article.setAttribute('role','listitem');
      const final=message.kind==='final';
      article.toggleAttribute('data-state',!final);
      article.toggleAttribute('data-continuation',grouped);
      const stateKey=final?(labels[message.state]?message.state:'completed'):message.state;
      const state=labels[stateKey]||(final?'已完成':'结果待确认');
      const title=speakerTitle(message);
      const meta=node('span',undefined,'cockpit-feed-meta');
      const date=dateOf(message.timestamp);
      if(date){
        const time=node('time',date.toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',hourCycle:'h23'}));
        time.dateTime=date.toISOString();time.title=date.toLocaleString();meta.append(time);
      }
      const check=node('span','✓','cockpit-feed-read');
      const seen=readStatus(message);
      check.toggleAttribute('data-read',seen);
      check.title=seen?'已读':'未读';check.setAttribute('aria-label',check.title);
      meta.append(check);
      const badge=node('span',state,'cockpit-feed-state-badge');
      badge.setAttribute('data-tone',badgeToneFor(stateKey,final));
      const head=node('span',undefined,'cockpit-feed-head');
      head.append(badge,meta);
      const stored=final?(message.suggestion||suggestions.get(message.id)):null;
      const suggestion=textOf(stored);
      const digest=final?parseChineseDigest(suggestion):null;
      const primaryText=final?(digest?digest.result:(message.text||state)):(stateDescriptions[message.state]||`当前状态：${state}`);
      const jump=button('',()=>void go(message));jump.className='cockpit-feed-message';
      jump.setAttribute('aria-label',[title,state,primaryText,check.title].filter(Boolean).join('，'));
      if(!grouped)article.append(author(message));
      jump.append(head,node('span',primaryText,'cockpit-feed-text'));
      article.append(jump);
      if(!final)return article;
      if(digest&&message.text&&message.text.trim()!==digest.result){
        const rawBox=node('details',undefined,'cockpit-feed-raw');
        rawBox.append(node('summary','查看终端原文'),node('p',message.text,'cockpit-feed-text'));
        article.append(rawBox);
      }
      if(snapshot?.assistant_evidence===1&&questionProfiles.size&&evidenceId(message.id)){
        const selected=evidence.has(message.id);
        const cite=button(selected?'取消引用':'引用到助手',()=>changeEvidence(message.id,title,true));
        cite.className='cockpit-feed-message-action';cite.setAttribute('aria-pressed',String(selected));
        cite.disabled=!selected&&evidence.size>=3;
        article.append(cite);
      }
      if(suggestion){
        const [key,...details]=typeof stored?.provider==='string'?stored.provider.split(' · '):[];
        const provider=stored?.profile?profileLabel(stored.profile):[providerNames[key]||key,...details].filter(Boolean).join(' · ');
        const adviceBody=digest?(digest.advice||digest.result):suggestion;
        const adviceTitle=digest&&digest.advice?['下一步建议',provider]:['建议',provider];
        const advice=node('div',undefined,'cockpit-feed-advice');
        advice.append(node('strong',adviceTitle.filter(Boolean).join(' · ')),
          node('p',adviceBody,'cockpit-feed-text'),button('复制建议并打开窗口',()=>void go(message,adviceBody)));
        article.append(advice);
      }else{
        const feedback={running:'正在生成自动建议与中文摘要…',failed:'自动建议失败',interrupted:'自动建议已中断'}[message.auto_suggestion];
        if(feedback)article.append(node('span',feedback,'cockpit-feed-message-action'));
        if(profiles.size&&message.auto_suggestion!=='running'){
          const generate=button(feedback?'重新生成建议':'生成建议',()=>{
            const profile=profiles.get(models.value);
            if(profile)void prepareSuggestion(message,profile);
          });
          generate.className='cockpit-feed-message-action';article.append(generate);
        }
      }
      if(confirmation?.id===message.id){
        const approved=confirmation;
        const review=node('div',undefined,'cockpit-feed-review');
        const actions=node('div',undefined,'cockpit-feed-actions');
        actions.append(button('确认发送给模型',()=>void suggest(message,approved)),
          button('取消',()=>{confirmation=null;render();}));
        review.append(node('p','发送至 '+approved.label+' 的窗口回复'),node('p',approved.text),actions);
        article.append(review);
      }
      return article;
    }

    function atLatest(){return items.scrollHeight-items.scrollTop-items.clientHeight<48;}

    function updateLatest(){
      const current=atLatest();
      if(current)arrivalCount=0;
      latest.hidden=current;
      latest.textContent=arrivalCount?`${arrivalCount} 条新消息`:'回到最新';
      latest.setAttribute('aria-label',arrivalCount?`${arrivalCount} 条新消息，回到最新`:'回到最新');
    }

    function renderMessages(messages,allowedProfiles){
      const follow=showLatestOnRender||!prependHistory&&atLatest();
      const top=items.scrollTop;
      const rows=follow?[]:[...renderedRows];
      const anchor=rows.find(([,row])=>row.offsetTop>=top&&row.offsetTop<top+items.clientHeight)||
        rows.find(([,row])=>row.offsetTop+row.offsetHeight>top);
      const offset=anchor?anchor[1].offsetTop-top:0;
      updateHistoryControl();
      const nextRows=new Map(),list=[loadEarlier];
      let prior=null,priorDay='';
      for(const message of messages){
        const date=dateOf(message.timestamp);
        const day=date?.toLocaleDateString('zh-CN',{month:'long',day:'numeric',weekday:'short',year:'numeric'})||'';
        if(day&&day!==priorDay){
          const separator=node('div',day,'cockpit-feed-date');separator.setAttribute('role','presentation');list.push(separator);
        }
        const grouped=Boolean(prior)&&day===priorDay&&senderKey(message)===senderKey(prior)&&
          messageTime(message.timestamp)-messageTime(prior.timestamp)<120000;
        const row=card(message,allowedProfiles,grouped);
        nextRows.set(message.id,row);list.push(row);
        if(!follow&&!prependHistory&&!renderedRows.has(message.id))arrivalCount++;
        prior=message;priorDay=day;
      }
      if(!messages.length)list.push(node('p',unreadOnly?
        (snapshot?.unread_count>0?'正在查找未读消息。':'没有未读消息。'):'等待窗口消息','cockpit-feed-empty'));
      items.replaceChildren(...list);
      const currentAnchor=anchor&&nextRows.get(anchor[0]);
      items.scrollTop=follow?items.scrollHeight:currentAnchor?currentAnchor.offsetTop-offset:top;
      renderedRows=nextRows;
      showLatestOnRender=false;
      prependHistory=false;
      updateLatest();
    }

    function render(){
      const recent=Array.isArray(snapshot?.messages)?snapshot.messages:[];
      const messages=orderedMessages([...recent,...earlier.values()]);
      const listed=unreadOnly?orderedMessages([...recent,...earlier.values(),...unreadEntries.values()])
        .filter(message=>!readStatus(message)):messages;
      const sourceCounts=new Map();
      const sourceDetails=[];
      for(const source of [...sourceRows(snapshot?.sources),...sourceRows(snapshot?.enrolled_sources)]){
        const label=sourceStates[source.status];
        if(!label)continue;
        sourceCounts.set(label,(sourceCounts.get(label)||0)+1);
        const name=friendlySourceLabel(source.source_id,source);
        if(typeof name==='string'&&name)sourceDetails.push([name,label,source.status]);
      }
      const nextSourceFingerprint=JSON.stringify([[...sourceCounts],sourceDetails]);
      if(nextSourceFingerprint!==sourceFingerprint){
        sourceFingerprint=nextSourceFingerprint;
        sourceSummary.textContent=Array.from(sourceCounts,([label,count])=>label+' '+count).join(' · ');
        sourceList.replaceChildren(...sourceDetails.map(([name,label,state])=>node('li',
          name+' · '+label+(state==='unsupported'?'，需升级这台电脑的后台才能收取最终回复。':''))));
      }
      sources.hidden=sourceCounts.size===0;
      const current=new Set([...messages.map(message=>message.id),...unreadEntries.keys()]);
      for(const id of suggestions.keys())if(!current.has(id))suggestions.delete(id);
      for(const id of read)if(!current.has(id))read.delete(id);
      const api=bridge(),manual=typeof api?.cockpit_feed_suggest==='function';
      const configured=Array.isArray(snapshot?.providers)&&(manual||typeof api?.cockpit_feed_set_automatic==='function'||
        typeof api?.cockpit_feed_ask==='function');
      const modelProfiles=items=>new Map(items.filter(item=>typeof item?.provider==='string'&&item.provider)
        .map(item=>[item.provider,item]));
      profiles=modelProfiles(configured?snapshot.providers:[]);
      questionProfiles=Array.isArray(snapshot?.question_providers)?modelProfiles(snapshot.question_providers):profiles;
      if(confirmation&&!profiles.has(confirmation.provider))confirmation=null;
      const unread=supportsUnread()?snapshot.unread_count:messages.filter(message=>!readStatus(message)).length;
      unreadBadge.hidden=currentView!=='feed'||(!unread&&!unreadOnly);
      unreadBadge.disabled=!supportsUnread();
      unreadBadge.textContent=unreadOnly?'显示全部':unread?unread+' 未读':'';
      unreadBadge.setAttribute('aria-pressed',String(unreadOnly));
      const signature=JSON.stringify([listed,unreadOnly,historyBefore,unreadBefore,unread,
        [...profiles.values()],[...questionProfiles.values()],Array.from(read),[...suggestions],confirmation,
        snapshot?.assistant_evidence,[...evidence.keys()]]);
      if(signature===fingerprint){updateHistoryControl();renderAutomatic();updateQuestion();return;}
      fingerprint=signature;
      const prior=models.value,priorQuestion=questionModels.value;
      const profileOptions=available=>Array.from(available.values(),profile=>{
        const option=node('option',profileLabel(profile));option.value=profile.provider;return option;
      });
      models.replaceChildren(...profileOptions(profiles));
      questionModels.replaceChildren(...(questionProfiles.size?profileOptions(questionProfiles):[node('option','暂无可用模型')]));
      if(profiles.has(prior))models.value=prior;
      else if(savedDecisionProvider&&profiles.has(savedDecisionProvider))models.value=savedDecisionProvider;
      else if(profiles.has(snapshot?.automatic?.provider))models.value=snapshot.automatic.provider;
      else{const preferred=preferredProviders(false,false).find(key=>profiles.has(key));if(preferred)models.value=preferred;}
      if(questionProfiles.has(priorQuestion))questionModels.value=priorQuestion;
      else if(questionProfiles.has(models.value))questionModels.value=models.value;
      controls.hidden=!profiles.size||(!manual&&typeof api?.cockpit_feed_set_automatic!=='function'&&typeof api?.cockpit_feed_ask!=='function');
      renderAutomatic();
      updateQuestion();
      renderMessages(listed,manual?profiles:new Map());
      if(currentView==='live'){renderLivePanel();void pumpLiveSummaries();}
    }

    items.addEventListener('scroll',updateLatest);
    doc.addEventListener('pointerdown',cancelPendingNavigation,true);
    doc.addEventListener('keydown',cancelPendingNavigation,true);
    question.addEventListener('input',()=>{questionReview=null;assistantStatus.textContent='';updateQuestion();});
    question.addEventListener('keydown',event=>{
      if(event.key==='Enter'&&!event.shiftKey&&!event.isComposing){event.preventDefault();void prepareQuestion();}
    });
    function modelChanged(){
      modelRevision++;confirmation=null;automaticReview=null;questionReview=null;
      if(!questionPending)assistantStatus.textContent='';
      render();
    }
    models.addEventListener('change',()=>{
      savedDecisionProvider=models.value||'';
      try{if(savedDecisionProvider)root.localStorage?.setItem(decisionProviderStorageKey,savedDecisionProvider);}catch{}
      if(!questionProfiles.get(questionModels.value)?.question_only&&questionProfiles.has(models.value))questionModels.value=models.value;
      modelChanged();
    });
    questionModels.addEventListener('change',()=>{
      if(profiles.has(questionModels.value))models.value=questionModels.value;
      modelChanged();
    });
    doc.addEventListener('visibilitychange',()=>{if(doc.hidden)clearTimeout(timer);else void refresh();});
    root.addEventListener('pywebviewready',()=>{void configure();if(assistantOpen)void checkAgy();});
    void configure();
    return {refresh,configure,sourceEnrollment,enrollSource,removeSource};
  }

  const api={orderedMessages,selectTarget,install};
  if(typeof module==='object'&&module.exports)module.exports=api;
  else{
    const workspace=root.smaWorkspace?.cockpitFeed;
    if(workspace)root.SmaCockpitFeed={selectTarget,
      ...install({...workspace,stage:doc.getElementById('stage'),menu:doc.getElementById('app-menu')})};
  }
})(globalThis);

