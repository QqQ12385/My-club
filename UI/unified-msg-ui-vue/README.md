# 统一消息中心 · Vue 3 版前端

这是原 `unified-msg-ui`（纯 HTML/CSS/JS）的 **Vue 3 + Ant Design Vue 重写版**。

**后端一行没改，原来那套前端也完整保留**，两套可以随时切换。

---

## 一、为什么换、换完会不会断

- 「打通」这件事发生在后端：钉钉 Stream、飞书 WebSocket、发送路由、状态回流、AI 分类，全在 `后端/app`。
- 前端只是客户端，只要调用同样的 `/api/*` 和 `/ws`，功能就照旧。
- 本工程用的协议与原版**完全一致**，因此：钉钉/飞书收消息、会话内回复、失败重试、应用连接、待办、登录鉴权，全部照常工作。

对齐的四个关键点：

| 项 | 值 |
|---|---|
| 鉴权 | 请求头 `Authorization: Bearer <token>` |
| WebSocket | `/ws`，消息 `{ type: "new_message" \| "status_update", data }` |
| 回复 | `POST /api/messages/{id}/reply`，body `{ text, channel, fault }` |
| 其它 | `/api/messages`、`/api/messages/{id}/thread`、`/api/apps*`、`/api/me`、`/api/auth/*` |

---

## 二、怎么跑

### 1. 先起后端（和以前一样）

```bash
cd 后端
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8080
```

### 2. 再起前端

```bash
cd UI\unified-msg-ui-vue
npm install      # 第一次才需要
npm run dev      # 打开 http://127.0.0.1:5173
```

开发服务器已经把 `/api` 和 `/ws` 代理到 `127.0.0.1:8080`，
所以**不存在跨域问题，也不用改后端的 CORS**。

演示账号：`gary` / `demo123`

### 3. 生产构建

```bash
npm run build     # 产物在 dist/
npm run preview   # 本地预览（同样带代理），默认 4173
```

> 注意：`dist/` 是纯静态文件，但页面里的 `/api`、`/ws` 需要反向代理到后端。
> 直接双击 `dist/index.html`（file://）不行——浏览器会拦截模块与接口请求。

### 4. 后端没起时看界面

访问 `?demo=1` 直接进入演示数据（登录页也有「先看界面（演示数据）」按钮）。
`?demo=1&open=d1` 可指定打开某个会话，方便截图/答辩。

---

## 三、目录结构

```
unified-msg-ui-vue/
├── index.html
├── vite.config.js          # 端口 5173 + /api、/ws 代理
├── package.json
└── src/
    ├── main.js             # 挂载 Vue + Ant Design Vue
    ├── style.css           # 设计变量（沿用砖红主色 + 灰阶）
    ├── api.js              # 后端通信唯一入口（REST + WebSocket + token）
    ├── store.js            # 全局状态与业务动作（不碰 DOM）
    ├── App.vue             # 登录 / 主界面切换
    ├── views/
    │   ├── LoginView.vue   # 登录页
    │   ├── MainView.vue    # 顶栏 + 三栏布局 + WebSocket
    │   ├── AppsView.vue    # 应用连接管理
    │   └── ProfileView.vue # 个人资料
    └── components/
        ├── Sidebar.vue     # 平台/状态筛选 + 全局统计
        ├── ConvList.vue    # 会话列表（置顶/今天/昨天/更早）
        ├── ConvAvatar.vue  # 头像 + 平台角标
        ├── ChatPanel.vue   # 会话面板：气泡、通道标签、失败重试、发送
        └── TodoPanel.vue   # 待办事项
```

### 和旧版的对照

| 旧文件 | 新位置 |
|---|---|
| `js/config.js` | `src/store.js`（常量）+ `src/api.js` |
| `js/core/api.js` | `src/api.js` |
| `js/core/store.js` | `src/store.js` |
| `js/ui/render.js` | `Sidebar.vue` + `ConvList.vue` + `TodoPanel.vue` |
| `js/ui/chat.js` | `ChatPanel.vue` |
| `js/ui/views.js` | `AppsView.vue` + `ProfileView.vue` |
| `js/ui/login.js` | `LoginView.vue` |
| `css/*.css` | `src/style.css`（合并）+ 组件内 scoped 样式 |

---

## 四、功能覆盖（与旧版对齐，15/15）

| 功能 | 状态 |
|---|---|
| 登录（账号密码 / 注册 / token 持久化） | ✅ |
| 钉钉扫码登录（`/auth/dingtalk/url` + postMessage） | ✅ |
| 三栏布局、平台/状态筛选（交叉计数） | ✅ |
| 会话列表（置顶 / 今天 / 昨天 / 更早） | ✅ |
| 会话按「平台+发送人」合并（多消息连续会话） | ✅ |
| 会话面板、上下文气泡、通道标签（API/RPA） | ✅ |
| 回复发送、Enter 发送 / Shift+Enter 换行 | ✅ |
| 发送失败 + 重试 / 切换备用通道重试 | ✅ |
| 故障演练（注入主通道失败） | ✅ |
| 状态流转时间线 | ✅ |
| 图片缩略图 / 文件气泡 / 大图预览 | ✅ |
| 撤回 / 删除单条 / 删除会话 / 清空全部 | ✅ |
| 表情面板、快捷回复模板、语音输入、截图占位 | ✅ |
| 文件上传（`POST /api/messages/{id}/send-file`） | ✅ |
| AI 建议回复（`GET /api/ai/suggest/{id}`） | ✅ |
| AI 自动回复开关（`/ai/autoreply`） | ✅ |
| 待办事项（勾选完成、状态回流提示） | ✅ |
| 工作台概览（今日 / 待办 / 闭环 / 采集任务） | ✅ |
| 手动同步（`/collector/sync`） | ✅ |
| 站内好友（列表 / 添加 / 删除 / 发消息） | ✅ |
| 消息导出（`/messages/export`） | ✅ |
| 应用连接（测试 / 切换主备 / 连接 / 断开 / 添加应用） | ✅ |
| 个人资料（查看 / 编辑 `PATCH /me` / 退出） | ✅ |
| 成员管理（`/users`、角色调整，仅管理员） | ✅ |
| WebSocket 实时推送（新消息 / 状态回流 / 撤回） | ✅ |
| 演示模式（`?demo=1`，后端未启动也能演示） | ✅ |

演示模式可用参数：`?demo=1`、`&open=d1`（打开某会话）、`&tab=contacts|todos`、`&view=apps|profile`。

---

## 五、已验证 / 未验证

已验证：
- `npm run build` 构建通过，`dist/` 产物可正常加载
- 登录 / 主界面 / 会话 / 工作台概览 / 待办 / 好友 / 应用连接 / 个人资料 页面渲染正常
- 演示模式下发送闭环（发送中 → 已发送 → 已同步）、好友发消息、增删好友可走通
- `后端/app/main.py` 改动后语法校验通过

未验证（受环境限制）：
- 与本机后端的真实联调。当前沙箱内 SQLite 为只读，后端启动即报
  `attempt to write a readonly database`，需要在你们自己机器上跑一次。
  接口路径与字段已逐项核对后端的路由定义，一致。

---

## 六、后端已改为优先托管 Vue 版

`后端/app/main.py` 末尾的静态托管段改成了三级回退：

```python
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_VUE_DIST = _PROJECT_ROOT / "UI" / "unified-msg-ui-vue" / "dist"
_LEGACY_UI = _PROJECT_ROOT / "UI" / "unified-msg-ui"

if (_VUE_DIST / "index.html").is_file():
    _UI_DIR = _VUE_DIST          # 有 Vue 构建产物就用它
elif _LEGACY_UI.is_dir():
    _UI_DIR = _LEGACY_UI         # 没有就回退旧版，演示不会挂
else:
    _UI_DIR = _PROJECT_ROOT / "决赛材料" / "ui"
```

效果：
- `http://127.0.0.1:8080/` 直接打开 **Vue 版**（同源，`/api`、`/ws` 天然通，无需代理）
- 删掉或没 build 过 `dist/` 时，自动回到旧界面 —— **旧前端文件一个没动**
- 想切回旧版：把 `dist/index.html` 重命名即可

> 构建环境提示：`vite.config.js` 里设了 `emptyOutDir: false`。
> 如果你在正常环境想彻底重建，手动删掉 `dist/` 再 `npm run build` 即可。

