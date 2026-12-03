# Terminal workspace design

## Desktop assistant conversation and footer — 2026-12-03

The right pane switches between window activity and an assistant conversation. Show questions and answers in reading order and keep the question editor at the bottom of the pane. A model request previews the exact question and the bounded preceding conversation in the same window. Only the confirmed request is sent. Terminal input stays in the workspace footer.

Place the question model selector above the assistant conversation and synchronize it with the model selected in group chat settings. Switching models clears an open request preview. Keep the independently launched local Antigravity CLI beside the selector when the native desktop bridge is available. Opening the CLI does not forward the question, conversation, or terminal context.

When the local collector offers Antigravity in the question selector, keep it exclusive to explicit questions. Selecting it leaves the group chat suggestion model as selected. Its reply carries the local CLI identity and uses the same preview and confirmation as API models.

An approved question keeps one pending receipt in the current browser session. Reload and reconnect check that receipt for the same owner. If the service has no receipt, the repeated request requires an explicit click and uses the original confirmation and nonce.

Completed assistant questions can be recovered for 24 hours from the private local runtime store. The timeline restores bounded recent question and answer pairs for the same cockpit owner. Retain the approved question as displayed in the editor and the validated reply. Keep assembled preview context transient. A clear-history confirmation removes the owner’s retained conversation without changing the terminal group feed, and approvals in flight before clearing cannot restore the cleared question.

Verified final replies offer an explicit reference action. Show up to three selected window labels beside the assistant editor with a remove button for each. Preview the exact bounded excerpts with the user's question before model submission. Selecting references keeps terminal input and read markers untouched. Clear the active selection when source authorization changes or the request completes.

Use the existing gray-blue workspace palette. Keep attachment, history and conversation actions visible in the footer. At narrower workspace widths, the visible Terminal Tools control opens the remaining original terminal controls beside the editor. Keep one footer row and verify controls by their bounds and click targets at 1440, 1024 and 850 pixels.

## Desktop terminal group chat — 2026-12-03

The right pane is a chat timeline for people monitoring several terminals while they work. Readable reply bubbles, a short sender line with window and computer, day separators, and a short time make the conversation easy to scan. Use compact gray-blue terminal bubbles, indigo suggestion bubbles, and restrained sender initials in the workspace's own palette.

Keep chronological order. Follow the bottom when it is already in view. Keep the visible message anchored when readers scroll back, and show a return-to-latest button with a count for new arrivals. Gray and green checks carry an explicit unread or read accessible label. Terminal state updates use a small timeline row. A suggestion shows its model and uses the existing copy-and-open action.

If copying a suggestion fails, continue opening the exact terminal or authorized read-only record and show the copy outcome. The suggestion text remains selectable. A completion from an older click must leave the user's later window selection in place.

The top of the timeline offers an explicit earlier-messages action while retained pages remain. Prepending a page preserves the first visible message and its offset. Changing source authorization clears the previously loaded history and invalidates pending page responses.

The unread total covers the owner's authorized retained messages, including older pages. Clicking the total opens unread messages with their own history cursor. The reader can return to the complete timeline, and filtering or loading a page leaves read markers unchanged.

An authenticated local workspace that supports recorded sessions offers 「新建可采集会话」 in its room menu, including when another workspace has open tabs. Keep the target workspace and launch directory visible through confirmation. A separately configured local workspace can take new recorded conversations while the existing backends continue serving their active terminals.

Loaded history keeps the same per-owner read checks and suggestions across desktop views. Synchronize the visible history first and use bounded batches for the remaining loaded entries. When advice changes the height of an older bubble, keep the first readable message in place.

The chat header exposes settings, including model selection, authorized sources and automatic suggestions. Keep those controls one click away from the timeline, and keep the terminal composer and footer outside the chat layout. Clicking a message opens the matching terminal and marks it read after navigation. Model requests retain preview and confirmation.

The computer menu can add an already connected, manually authorized relay room to the local terminal group chat. Ask for confirmation before saving its local connection authorization. Keep a stop action in group chat settings while that computer is offline. Existing automatic-suggestion approval stays scoped to the previously selected sources until the user changes it.

A click made while an already configured connection is starting waits briefly for the verified window catalog. Another user interaction cancels that pending navigation. Match the endpoint, room, window, session and generation before opening the terminal.

Offer the recorded-session action in the source picker for a live native terminal when its host supports managed conversations. Keep the action available during catalog lookup, after an error, and alongside candidates. The separate confirmation shows the project and provider. Creation preserves the original terminal and its existing binding.

For eligible owner workspaces, read the binding catalog through one disposable connection that rechecks the original host, journal and terminal generation. Record-mode readiness and explicit binding stay on the existing terminal connection. Closing the picker revokes its catalog view. Older authorization modes keep the existing request path.

The workspace menu keeps Direct Settings visible for every connection. Show the current transport and whether the current computer offers a direct route. Keep the local Windows host preference separate from the active viewer route. Saving it applies on the next host start. A live switch still requires an explicit probe and confirmation.

If the verified window has ended, the same message can open its conversation record from the configured host. Match the archive identity before displaying its text or marking the message read. Keep the current terminal in place and select the archive's computer in the sidebar. The archive viewer offers copying and conversation pagination, with terminal input and draft quoting unavailable.

Use the workspace fonts, existing provider bridge, keyboard focus and existing low-motion behavior. Verify final replies, status items, settings, both receipt states, long lines, history scroll, action buttons and the terminal footer in the desktop view at 1440 and 1024 pixels. Terminal input stays in the workspace footer. Evidence comes from `src/supermonoagent/static/cockpit-feed.js` and `tests/test_cockpit_feed_browser.py`.

## Desktop directory/status correction — 2026-11-16

Explicitly saved computers and relay profile definitions belong to the native desktop state directory. Restore them before connecting after a desktop restart, including when the local frontend uses a different port. Keep one-time credentials in the current window. Save remembered credentials with their exact route and transfer only previously remembered credentials during first-use migration.

Live desktop0.2.77 still mounted optional projectsettings before the composer, reproducing leftoffset. Keep directorysettings in top titlebar, and move the separate legacycwd/status node into the tabtoolbar above terminal as well. Bottomfooter contains input/actions only; no directory/status element can consume its leftspace after late nativefeature initialization. Catalogcwd is labeled启动目录, not claimed as live shellcwd; fullstatus text remains in title andlive region. Projectlabels distinguish unset/missing/unavailable fromready savedpaths, retain explicitselection andneverautobind the userhome. Testlateboot, longpaths, two-window switching andboth renderers, withzeroPTYwrites. Currentdesktopactivation mustpreserve itsRAMdrafts; Android0.2.78 installation remains unchanged.

## Raw default and toolbar placement — 2026-11-13

Latest user direction supersedes the earlier default: native CLI windows start in Raw/native input; deliberate field focus or editing selects local draft, preserving per-window choice. Managed observation stays readonly. Bottom input begins at the content area's left edge and receives72% of the desktop footer before overflow controls, with no added height. Existing project/exchange directory settings move to the top toolbar, using the same target-bound dialog and full-path titles; no footer path widget or wrapping. Desktop and mobile keep explicit draft/editor access and do not send input or claim resize ownership merely because defaults/layout change.

## Compact bottom bar — 2026-11-13

User correction: bottom input and buttons share one row height. Desktop mounts the same editor inside the existing footer, with32px input/buttons inside a44px bar; legacy excess controls scroll horizontally within the footer. Android groups quick input, expanded-editor entry, send/raw/tools and journal actions in one40px control row; auxiliary keys expand explicitly and respect saved preferences. Fixed-height drafts scroll internally; the existing larger editor retains multiline and attachment workflows. Target details remain accessible; sending/error status is retained without a permanent explanatory row. This overrides the earlier multirow dock presentation only, not submission, permission, identity or history semantics.

## Active design contract — 2026-11-12

Source of truth: user-approved common Codex-style terminal direction; detailed interfaces and acceptance are in `.omx/plans/codex-unified-terminal-contract.json` and `test-spec-codex-unified-terminal.md`. This specifies development, not deployment. Earlier workspace contracts below remain except where updated here.

Brand and visual language: quiet neutral Codex palette, one semantic code grammar, shared category colors, block cursor and monospace stack. CLI identity and provider-specific tool token recognition remain accurate. Preserve user font size, meaningful native ANSI colors and active input/ghost styling; never change source bytes.

Product goals and personas: users moving between coding CLIs on desktop and Android should type locally without WAN echo delay, recognize the same code/status categories and read history without jumps. Remote model/network latency is a separate measurement, not a promise of this design.

Information architecture and components: retain host/session/sidebar/split navigation. Reuse ONE desktop composer as a dock plus its expanded editor and Android quick-draft/expanded editor. Share pure send/presentation/history policy rather than independent per-agent implementations. Existing attachments, quotes and managed controller remain authoritative.

Interaction and focus: default focus goes to the local draft, with explicit Raw input escape. Keep Insert without Enter distinct from Send. Dock Enter sends, ShiftEnter adds a newline; preserve expanded-editor and IME semantics. Dock/style/focus changes send no PTY input or resize takeover. Managed submit keeps durable receipt/nonce behavior; native echo is only input receipt, not task success.

History: local scroll pauses follow, explicit bottom resumes, and output does not move paused readers. Wheel/touch cannot impersonate CLI history keys. Verified actual Codex internal paging remains a separately gated explicit button action.

Accessibility and responsive behavior: visible focus, descriptive labels, default safe permissions, legible contrast and touch controls near44px. Validate desktop1100x760, phone390x844/844x390, tablet768x1200/1200x768, DOM/WebGL. Dock stays bounded and expands into the existing scrollable editor. Existing lease/ACK-controlled canonical grid remains.

States and content voice: Chinese loading/ready/sending/uncertain/offline outcomes are distinct. Failures preserve drafts and do not resubmit automatically. Keep target identification and per-session state; permission and upload rules do not weaken.

Implementation constraints and verification: no new dependency or asset names, no CLI identity/protocol substitution or existing-session restart. Retain native/managed regressions, exact input/source bytes and bounded render work. Synthetic500ms transport/layout fixtures support development; EWAN“专利量化” remains the live acceptance target when desktop interaction is available.

The additive `/workspace` client frames shared daemon-owned terminals. `/legacy` remains the browser baseline. The desktop workspace and dedicated Android document share the terminal protocol and session identities. Unified relay account controls described below are currently implemented in the Windows/browser workspace.

Visual reference: existing Codex presentation, with chrome informed by `study/orca/docs/STYLEGUIDE.md` and `study/orca/src/renderer/src/assets/main.css`. Quiet neutral surfaces, thin borders, restrained selection, compact chrome. Shared semantic decorations may add the Codex palette without modifying PTY data. System Segoe UI avoids introducing a font dependency; Cascadia/Consolas serve terminal text.

Layout: project/host/session sidebar, compact tabs, a binary resizable split tree, one active pane, and a status footer. On phones, only the active terminal renders; switching open tabs preserves terminal parser state. Closing a view releases its parser, observer and GPU resources; reopening requests bounded history. A drawer exposes projects. Esc, Tab, Ctrl and arrow keys are reachable above the footer.

Closing a tab detaches its view. Ending a shell is a separate explicit destructive action. Terminal size follows an explicit server lease; viewers can request control. Saved relay URL/code are local; access tokens default to tab session storage, with explicit opt-in device persistence.

Rendering is independently selectable as auto, DOM or WebGL. Unicode11 is enabled in either mode when supported. WebGL context loss falls back to DOM with visible diagnostics. Reconnect requests bounded output history; it does not claim exact arbitrary VT screen restoration.

Window identity: right-click a tab, pane title or sidebar window label to rename it or select one of seven text/background swatches. Both frontends share the palette and menu. Themes apply to window labels only; terminal output retains its original colors. The active tab keeps a contrasting top marker. The daemon owns the theme alongside the window title and broadcasts changes to all connected views; browser refresh retains it while the window exists. Restoring the default palette is an explicit menu action.

Sidebar window activity: each desktop session row reserves an 8px red/yellow/green status lamp before its label, indented 12px farther than the earlier layout beneath the owning group. Red means the host is disconnected; yellow means no recent live output; green pulses while live output has arrived within 1.8 seconds. Snapshot replay does not count as live activity. Lamps have a dark outline for themed labels, status tooltips/accessibility names, and no animation under reduced motion. Activity is scoped to the owning host/session and observed existing subscriptions; adding lamps does not subscribe unopened terminals or infer an agent's execution/completion state.

Local attachment: new clients reuse the default daemon on 6769 and initially open every existing session as a tab. A separate loopback frontend supplies current assets while forwarding byte streams to that same daemon; it never recreates PTYs. It advertises its backend and UI revision so launchers can reuse it. Older daemons retain titles/PTY ownership, with a local frontend overlay for unsupported label colors; newer daemons advertise `window_themes` and remain authoritative for colors as well. Closing a frontend view only detaches it.

Computer workspaces: the sidebar's top plus opens a named computer connection with relay address, room code and authentication mode. Each computer maintains an independent transport and catalog; choosing a computer does not disconnect the other computers. JSON tuple keys isolate colliding session IDs, and asynchronous callbacks capture host generations. Manual tokens are scoped to each saved computer and remain in session storage unless persistence is explicitly selected. A home entry returns to the original local connection. Removing a saved computer removes the connection record, not its terminals.

Unified relay account: both connection dialogs offer a centrally configured relay suggestion and free entry. A separate account panel logs into an HTTPS/WSS relay; account-scoped directory subscription fills authorized computer address/port, room, name and masked session credential. Session secrets are endpoint-bound and stored only in sessionStorage, while saved host metadata stores only account/manual mode. Account sessions never travel to daemon HELLO. A different account ID clears previous views/catalog/credentials before new authorization responses arrive; refreshing the same account may preserve terminal parsers. Global host administration remains local-owner-only, while delegated account access requires explicit host-local owner binding. Public plaintext login fails before credentials are sent. See docs/relay-account-setup.md for deployment prerequisites.

Android mobile document: the selector separates saved computers, current machine/project, grouped windows and sessions, and search. Mobile viewing and navigation never claim the shared PTY grid. The default phone viewer keeps the selected font readable and pans the canonical grid inside a bounded terminal viewport; overview mode scales the whole grid locally. Until explicit takeover, only the current owner may automatically fit its viewport, and local parser dimensions change only after server confirmation. Shared-original-size mode scales the canonical server grid and never automatically resizes it. Snapshot bytes wait for their session's first size metadata. Cold replay and output batches retain grid boundaries. Native connection home exposes APK/build/UI revisions, connection testing and recent changes. USB UI updates use complete hashed snapshots; relay-hosted remote UI updates verify signed snapshots. Native upgrades remain APK operations. Evidence and maintenance commands: `docs/android-live-updates.md`.

Mobile input: Edit opens a floating modal over the terminal, with the target computer/window, an editable draft and Send. Closing preserves the per-session draft. The GitHub shortcut pre-fills “提交全部文件到 GitHub” only when the draft is empty; the user sends it explicitly. F2 sends SS3 Q. Send preserves text while waiting for newly rendered matching input echo, then transmits exactly one Enter and closes the editor. Timeout keeps the text and blocks an identical repeat paste until the user checks/edits it. Echo confirmation means received input, not successful command execution. Two compact rows keep auxiliary keys usable on narrow phones; landscape uses one row. Rotation and reconnection do not automatically reopen the modal or send drafts.

Windows same-token discovery: subscribe to configured relay directories with endpoint-bound in-memory tokens; automatically connect matching terminal rooms for catalogs only. Do not change active pane, resize ownership or persist discovered secrets. Remove stale discovered views on room loss/revocation. Keep manual and account modes independent. Local daemon relay targets can seed discovery without re-entering a room; frozen hosts use token-only discovery and authenticated full-inventory deduplication. Notifications announce a separate service type and never appear as computers.
