# 钉钉 dws（本人身份）接入说明

> 对应版本：dws v1.0.73（npm 包 `dingtalk-workspace-cli`，安装在本机 `D:\dws`）
> 相关代码：`后端/app/dws_connector.py`、`后端/app/main.py`、`后端/app/send_router.py`、`后端/app/config.py`

## 1. 为什么需要 dws

| 通道 | 身份 | 能收到的群消息 | 能回复 | 备注 |
|---|---|---|---|---|
| 企业内部应用机器人（Stream） | 机器人 | 只有 **@机器人** 的群消息 + 单聊 | 群/单聊均可 | 官方不提供“读群内全部消息”的权限开关 |
| **dws CLI（本人 OAuth 身份）** | 本人 | 本人所在群的**全部消息**（含不 @ 任何人的普通发言） | 引用回复 + 真 @ 发言人、私聊群成员 | 需要组织管理员开启 CLI 访问，并经本人扫码授权 |

所以“群里不 @ 机器人也要在网页看到消息、回复其他人、私聊群里其他成员”走的是 dws 通道；机器人 Stream 继续保留负责 `@机器人` 的实时回调与机器人能力，两者写入同一个统一消息库。

## 2. 管理员开启步骤（一次性）

用**主管理员**账号登录钉钉：

- 开发者后台：<https://open-dev.dingtalk.com/fe/old#/developerSettings> → 更多 → 基本信息 → 左侧 **CLI 设置**
- 或钉钉 OA 后台 → **AI 安全** → **DWS CLI 管理**

需要确认 4 项：

1. **DWS CLI 管理（组织总开关）**：开启
2. **Agent 管理 → 其他渠道**：开启 → 点「设置/编辑」→ 生效范围选「全员可用」（或包含使用者）→ 权限范围保留「会话与群聊」相关项 → **保存**
3. **CLI 管控配置 → 会话与群聊**：搜索会话列表 / 查看群成员列表 / 拉取会话消息内容 / 发送消息等权限项可用范围包含使用者
4. 保存后约 **5 分钟**生效

> 「允许组织成员主动申请使用 DWS CLI」只在「部分成员可用/不可用」时才需要打开；「全员可用」时不需要。
> 本机直接运行命令行属于「其他渠道」，该项默认关闭，不开一定会提示“暂无 CLI 数据访问权限”。

## 3. 本机安装与登录授权

```powershell
# 安装（已装可跳过）
npm install --prefix D:\dws dingtalk-workspace-cli

# 登录授权（浏览器扫码，授权信息保存在本机）
node D:\dws\node_modules\dingtalk-workspace-cli\bin\dws.js auth login --recommend

# 查询登录态
node D:\dws\node_modules\dingtalk-workspace-cli\bin\dws.js auth status
```

登录成功后后端启动时会自动拉起 dws 轮询，无需其他操作。

## 4. 后端实现

### 4.1 轮询同步（`DwsPoller`）

- 每 `DWS_POLL_SECONDS`（默认 6 秒）轮询一次本人所在群的增量消息
- 群列表缓存 `DWS_GROUP_REFRESH_SECONDS`（默认 300 秒）；群成员缓存 `DWS_MEMBER_REFRESH_SECONDS`（默认 1800 秒）
- 首次启动（含每次重启后的第一轮）回看 `DWS_BOOT_HOURS`（默认 48 小时）；已入库消息按 `msg_key`（钉钉 messageId）去重
- 每轮按游标回看 90 秒防漏；游标只在内存中，重启后靠 `msg_key` 去重兜底
- **跳过**本人发出的消息（避免与网页发出的气泡重复）与机器人消息（`senderType=robot`，由机器人通道负责）
- **跳过** `UNKNOWN_TYPE` 的“工作通知:xxx”系统会话（其成员是钉钉内置服务号，不是真人）
- 群成员（users）沉淀为钉钉联系人（`source=dws`，`ext_id` 即 openDingTalkId），供网页「群成员私聊」
- 入站会话 ID 约定：`dws:g:<openConversationId>`（群聊）；前端聚合会话时去掉 `dws:g:` 前缀，与机器人通道的同一个群合并为一条会话
- 图片 / 文件：从 `resourceRefs` 或正文 `mediaId=` 取资源 ID，调用 `chat message download-media` 下载后挂到气泡的 `file_id`

### 4.2 发送与撤回

| 场景 | 命令 | 说明 |
|---|---|---|
| dws 群消息回复 | `chat message reply --group <cid> --ref-msg-id <msgId> --ref-sender <openDingTalkId> --at-open-dingtalk-ids <openDingTalkId>` | 引用原消息并真 @ 发言人；引用失败自动退回普通群消息 |
| dws 群发文本 | `chat message send --conversation-id <cid>` | 以本人身份发送 |
| 私聊（dws 联系人 / 群成员） | `chat message send --open-dingtalk-id <odid>` 或 `--user <userId>` | `to_id` 以 `DZ` 开头（openDingTalkId）直接走本人身份单聊 |
| 撤回本人消息 | `chat message recall --conversation-id <cid> --message-id <msgId>` | 只能撤回本人发出的消息；回执 `openMessageId` 存入 `platform_msg_id` |

dws 的发送/回复是异步任务：命令先返回 `openTaskId`，后端通过 `chat message query-send-status --open-task-id ...` 轮询换取 `openMessageId` 作为发送回执（用于撤回）。

### 4.3 配置项（`后端/app/config.py`）

| 变量 | 默认 | 说明 |
|---|---|---|
| `DWS_ENABLED` | `1` | 总开关；`0` 关闭 dws 通道 |
| `DWS_CLI_JS` | `D:\dws\node_modules\dingtalk-workspace-cli\bin\dws.js` | dws CLI 入口 |
| `DWS_NODE` | 空（自动查找 node） | 指定 node 可执行文件 |
| `DWS_POLL_SECONDS` | `6` | 轮询间隔（秒） |
| `DWS_BOOT_HOURS` | `48` | 首次启动回看小时数 |
| `DWS_GROUP_REFRESH_SECONDS` | `300` | 群列表刷新周期 |
| `DWS_MEMBER_REFRESH_SECONDS` | `1800` | 群成员同步周期 |

### 4.4 接口

- `GET /api/apps/dingtalk/dws/status?force=1`：登录态、本人身份、轮询是否运行、群数、已同步条数、最后错误
- `POST /api/apps/dingtalk/dws/sync`：手动触发一轮同步
- `GET /api/apps/dingtalk/runtime`：`dws` 字段包含上述运行态

## 5. 权限与隐私说明

- dws 以**本人钉钉身份**读取本人可见的会话数据，不能读取本人不在的群/不在权限范围内的数据
- 授权由组织管理员在钉钉开发者后台控制，修改可用范围约 5 分钟生效；管理员可在「DWS CLI 管理 → 操作日志」审计每次调用（成员、指令、是否成功）
- 凭证由 dws 保存在本机加密凭据后端，后端只在本机子进程调用 dws，不上传任何第三方服务
- 群消息回复会带 `--ai-tag=false`，不显示 AI 角标；引用回复会显示为本人所发，不冒充他人
- 撤回只支持本人发出的消息；对方发的消息无法通过 dws 撤回

## 5.1 本人账号发出的消息（2026-12-19 修复）

用户直接在钉钉客户端（手机/电脑）用本人账号发出的群消息，也会同步到网页，显示为右侧「我」的气泡：

- **与网页发出的去重**：网页以本人身份发出后，`dws` 回执的 `openMessageId` 会存入 `thread.platform_msg_id`；轮询读到同一 `messageId` 直接跳过。另有 2 分钟内「同会话 + 同文本 + from_side='me'」兜底判重，防止回执暂缺时重复。
- **实时消息（2 分钟内）**：新建会话载体（`sender='我'`、不计未读、不触发 AI），会话列表的时间、预览与排序随钉钉客户端同步更新。
- **历史回放（更早，如后端重启回看的 48 小时）**：只挂到已有会话的 `thread`，不新建载体、不置顶，不是新消息提醒。
- 反向：网页以本人身份发出的消息，在钉钉里显示为本人所发；同上。

## 6. 已知边界

- 需要本机保持 dws 登录态（登录过期需重新执行 `dws auth login`；access token 约 2 小时自动刷新）
- 只同步本人所在的群与本人能看到的消息；`@机器人` 的消息由机器人通道实时回调负责，两者靠 `msg_key` 去重互不重复
- “工作通知:xxx” 系统会话不同步（非真人对话）
- 钉钉机器人通道与 dws 通道可以同时启用；停用钉钉连接会同时停掉两者
